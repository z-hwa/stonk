"""Unit tests for the Taiwan stock 3-month recommendation & database subsystem."""

import json
import os
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from tw_stock.cli import main as tw_cli_main
from tw_stock.db import TwStockDB
from tw_stock.fetcher import TwDataFetcher, _normalize_industry, _roc_date_to_iso, _roc_ym_to_iso
from tw_stock.llm_analyst import TwLLMAnalyst, load_standard_prompt
from tw_stock.metrics import (
    calc_52w_percentile,
    calc_current_ratio_pct,
    calc_dio,
    calc_dso,
    calc_ocf_quality_pct,
    calc_ttm_eps,
    compute_stage2_quality_metrics,
    evaluate_stage1_candidate,
)
from tw_stock.screener import TwThreeMonthScreener, format_stage1_markdown
from tw_stock.supply_chain import build_supply_chain_report, seed_curated_universe


class TestTwMetrics(unittest.TestCase):
    def test_basic_ratios(self):
        self.assertEqual(calc_52w_percentile(130.0, 100.0, 200.0), 30.0)
        self.assertEqual(calc_current_ratio_pct(300.0, 150.0), 200.0)
        self.assertEqual(calc_ocf_quality_pct(120.0, 100.0), 120.0)
        self.assertEqual(calc_dso(90.0, 180.0, days=90), 45.0)
        self.assertEqual(calc_dio(60.0, 120.0, days=90), 45.0)
        self.assertIsNone(calc_ocf_quality_pct(50.0, -10.0))

    def test_stage1_pass_and_eliminations(self):
        annual_good = [
            {"year": y, "ocf": 1000.0, "fcf": 700.0} for y in range(2025, 2020, -1)
        ]
        qtrs_good = [
            {
                "period": "2026Q3", "fiscal_year": 2026, "fiscal_quarter": 3,
                "eps": 2.5, "current_ratio": 195.0, "revenue": 1000.0, "cogs": 600.0,
                "net_income": 200.0, "ocf": 250.0, "receivables": 300.0, "inventory": 200.0,
            },
            {"period": "2026Q2", "fiscal_year": 2026, "fiscal_quarter": 2, "eps": 2.3, "current_ratio": 190.0},
            {"period": "2026Q1", "fiscal_year": 2026, "fiscal_quarter": 1, "eps": 2.1, "current_ratio": 185.0},
            {"period": "2025Q4", "fiscal_year": 2025, "fiscal_quarter": 4, "eps": 2.2, "current_ratio": 180.0},
            {"period": "2025Q3", "fiscal_year": 2025, "fiscal_quarter": 3, "eps": 2.0, "current_ratio": 180.0},
        ]
        comp = {"code": "2383", "name": "台光電", "market": "TWSE", "industry": "電子零組件業", "is_financial": 0}
        val_low = {
            "trade_date": "2026-12-01", "close": 125.0, "pe": 12.0, "pe_5y_avg": 18.0,
            "dividend_yield": 4.5, "high_52w": 200.0, "low_52w": 100.0, "percentile_52w": 25.0,
        }

        res_pass = evaluate_stage1_candidate(comp, val_low, annual_good, qtrs_good)
        self.assertEqual(res_pass["status"], "晉級候選")
        self.assertEqual(res_pass["ttm_eps"], 9.1)
        self.assertEqual(res_pass["eps_yoy_pct"], 25.0)
        self.assertGreater(res_pass["score"], 60.0)

        # Low current ratio -> eliminated
        qtrs_bad_cr = [dict(qtrs_good[0], current_ratio=120.0)] + qtrs_good[1:]
        res_cr = evaluate_stage1_candidate(comp, val_low, annual_good, qtrs_bad_cr)
        self.assertEqual(res_cr["status"], "淘汰")
        self.assertTrue(any("流動比率" in r for r in res_cr["elimination_reasons"]))

        # Financial stock exempted from current ratio > 150%
        fin_comp = dict(comp, code="2886", name="兆豐金", is_financial=1)
        res_fin = evaluate_stage1_candidate(fin_comp, val_low, annual_good, qtrs_bad_cr)
        self.assertEqual(res_fin["status"], "晉級候選")

        # EPS collapse > 30% YoY -> eliminated
        qtrs_bad_eps = [dict(qtrs_good[0], eps=1.0)] + qtrs_good[1:]
        res_eps = evaluate_stage1_candidate(comp, val_low, annual_good, qtrs_bad_eps)
        self.assertEqual(res_eps["status"], "淘汰")
        self.assertTrue(any("衰退" in r for r in res_eps["elimination_reasons"]))

        # High valuation & high 52w position -> eliminated
        val_high = dict(val_low, close=190.0, pe=25.0, percentile_52w=90.0)
        res_high = evaluate_stage1_candidate(comp, val_high, annual_good, qtrs_good)
        self.assertEqual(res_high["status"], "淘汰")
        self.assertTrue(any("高檔" in r for r in res_high["elimination_reasons"]))


class TestTwDatabaseAndPipeline(unittest.TestCase):
    def test_roc_date_and_ym_parsing(self):
        self.assertEqual(_roc_ym_to_iso("11511"), "2026-11")
        self.assertEqual(_roc_ym_to_iso("115/09"), "2026-09")
        self.assertEqual(_roc_date_to_iso("1151130"), "2026-11-30")
        self.assertEqual(_roc_date_to_iso("2026-12-01"), "2026-12-01")
        self.assertEqual(_normalize_industry("24"), "半導體業")

    def test_valuation_coalesces_52w_fields_across_dates(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = TwStockDB(os.path.join(tmp, "tw_val.db"))
            db.upsert_daily_valuation([
                {
                    "code": "2330", "trade_date": "2026-11-30", "close": 2280.0,
                    "pe": 23.2, "high_52w": 2400.0, "low_52w": 1800.0,
                    "percentile_52w": 80.0, "pe_5y_avg": 16.5, "source": "yfinance",
                },
                {
                    "code": "2330", "trade_date": "2026-12-02", "close": 2290.0,
                    "pe": 23.3, "source": "TWSE_OPENAPI",
                },
            ])
            val = db.get_latest_valuation("2330")
            self.assertEqual(val["close"], 2290.0)
            self.assertEqual(val["percentile_52w"], 80.0)
            self.assertEqual(val["pe_5y_avg"], 16.5)

    def test_db_screener_supply_chain_and_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "tw_test.db")
            db = TwStockDB(db_path)
            seeded = seed_curated_universe(db)
            self.assertGreater(seeded, 20)

            # Populate synthetic data for 2330 (promote) and 3131 (upstream/peer)
            db.upsert_daily_valuation(
                [
                    {
                        "code": "2330", "trade_date": "2026-12-01", "close": 820.0,
                        "pe": 14.5, "pe_5y_avg": 20.0, "pb": 4.2, "dividend_yield": 2.4,
                        "high_52w": 1100.0, "low_52w": 750.0, "percentile_52w": 20.0,
                        "source": "test",
                    },
                    {
                        "code": "3131", "trade_date": "2026-12-01", "close": 1200.0,
                        "pe": 32.0, "pe_5y_avg": 28.0, "dividend_yield": 1.5,
                        "high_52w": 1300.0, "low_52w": 700.0, "percentile_52w": 83.3,
                        "source": "test",
                    },
                ]
            )
            db.upsert_annual_cashflow(
                [
                    {"code": "2330", "year": y, "ocf": 1.5e12, "fcf": 6e11, "net_income": 1.0e12}
                    for y in range(2025, 2020, -1)
                ]
            )
            db.upsert_quarterly_financials(
                [
                    {
                        "code": "2330", "period": "2026Q3", "fiscal_year": 2026, "fiscal_quarter": 3,
                        "revenue": 8e11, "cogs": 3.5e11, "gross_profit": 4.5e11, "op_income": 3.8e11,
                        "net_income": 3.2e11, "eps": 12.5, "ocf": 4.1e11, "fcf": 1.8e11,
                        "current_assets": 2.5e12, "current_liabilities": 1.0e12, "current_ratio": 250.0,
                        "receivables": 2.4e11, "inventory": 2.8e11, "dso": 27.0, "dio": 72.0,
                        "ocf_to_ni": 128.1, "source": "test",
                    },
                    {
                        "code": "2330", "period": "2026Q2", "fiscal_year": 2026, "fiscal_quarter": 2,
                        "revenue": 7.5e11, "cogs": 3.4e11, "gross_profit": 4.1e11, "op_income": 3.4e11,
                        "net_income": 2.9e11, "eps": 11.2, "ocf": 3.6e11, "fcf": 1.5e11,
                        "current_assets": 2.4e12, "current_liabilities": 1.0e12, "current_ratio": 240.0,
                        "receivables": 2.3e11, "inventory": 2.7e11, "dso": 27.6, "dio": 71.5,
                        "ocf_to_ni": 124.1, "source": "test",
                    },
                    {"code": "2330", "period": "2026Q1", "fiscal_year": 2026, "fiscal_quarter": 1, "eps": 10.5, "ocf": 3.2e11, "net_income": 2.7e11},
                    {"code": "2330", "period": "2025Q4", "fiscal_year": 2025, "fiscal_quarter": 4, "eps": 10.0, "ocf": 3.1e11, "net_income": 2.6e11},
                    {"code": "2330", "period": "2025Q3", "fiscal_year": 2025, "fiscal_quarter": 3, "eps": 9.5},
                ]
            )
            db.upsert_monthly_revenue(
                [
                    {"code": "2330", "ym": "2026-11", "revenue": 2.9e11, "mom_pct": 5.2, "yoy_pct": 28.4, "cum_yoy_pct": 31.0},
                    {"code": "3131", "ym": "2026-11", "revenue": 4.5e8, "mom_pct": 3.1, "yoy_pct": 19.5, "cum_yoy_pct": 22.0},
                ]
            )
            db.insert_announcements(
                [{"code": "2330", "announce_date": "2026-11-15", "title": "受邀參加法說會", "source": "test"}]
            )

            screener = TwThreeMonthScreener(db=db)
            pipeline = screener.run_full_pipeline(
                codes=["2330", "3131"], fetch_news=False, save_snapshot=True
            )
            self.assertIsNotNone(pipeline["snapshot_id"])
            promoted_codes = [c["code"] for c in pipeline["stage1"]["promoted"]]
            self.assertEqual(promoted_codes, ["2330"])

            md = format_stage1_markdown(pipeline["stage1"])
            self.assertIn("2330", md)
            self.assertIn("晉級首選標的", md)
            self.assertIn("淘汰", md)

            target_2330 = pipeline["stage2"]["targets"][0]
            self.assertEqual(target_2330["quality_metrics"]["latest_ocf_to_ni_pct"], 128.1)
            self.assertEqual(target_2330["supply_chain"]["upstream"][0]["code"], "3131")
            self.assertEqual(target_2330["supply_chain"]["upstream"][0]["month_yoy_pct"], 19.5)

            # Verify Stage 2 helper directly
            q_metrics = compute_stage2_quality_metrics(
                db.get_quarterly_financials("2330"), db.get_monthly_revenues("2330")
            )
            self.assertIsNotNone(q_metrics["ttm_ocf_to_ni_pct"])

            # Verify supply chain report helper
            sc = build_supply_chain_report(db, "2330")
            self.assertTrue(any(u["code"] == "3131" for u in sc["upstream"]))

            # Verify CLI prompt command runs cleanly
            rc = tw_cli_main(["--db", db_path, "prompt", "--industry", "半導體", "--with-data", "--no-news"])
            self.assertEqual(rc, 0)

    def test_fetcher_openapi_and_mis_mocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = TwStockDB(os.path.join(tmp, "tw_mock.db"))
            fetcher = TwDataFetcher(db)

            def fake_get_json(url, timeout=20):
                if "STOCK_DAY_ALL" in url:
                    return [{"Code": "2330", "ClosingPrice": "850.0", "TradeVolume": "25000000"}]
                if "BWIBBU_ALL" in url:
                    return [{"Code": "2330", "PEratio": "16.2", "PBratio": "4.5", "DividendYield": "2.1"}]
                if "t187ap05_L" in url:
                    return [{
                        "公司代號": "2330", "資料年月": "11511",
                        "營業收入-當月營收": "300000000", "營業收入-上月比較增減(%)": "4.5",
                        "營業收入-去年同月增減(%)": "25.0", "累計營業收入-前期比較增減(%)": "29.0",
                    }]
                if "mis.twse.com.tw" in url:
                    return {
                        "msgArray": [
                            {"c": "2330", "n": "台積電", "z": "855.0", "y": "850.0", "v": "12345"},
                            {
                                "c": "2308", "n": "台達電", "z": "-", "y": "1125.0",
                                "a": "-", "b": "0.0000_1235.0000_1230.0000_", "v": "19324",
                            },
                        ]
                    }
                return []

            with patch("tw_stock.fetcher._http_get_json", side_effect=fake_get_json):
                n_val = fetcher.sync_daily_valuations(["2330"])
                n_rev = fetcher.sync_monthly_revenues(["2330"])
                quotes = fetcher.fetch_realtime_quotes(["2330", "2308"])

            self.assertEqual(n_val, 1)
            self.assertEqual(n_rev, 1)
            self.assertEqual(quotes["2330"]["price"], 855.0)
            self.assertEqual(quotes["2308"]["price"], 1235.0)
            self.assertEqual(db.get_latest_valuation("2330")["pe"], 16.2)
            self.assertEqual(db.get_monthly_revenues("2330")[0]["ym"], "2026-11")


class TestTwLLMAnalystProtection(unittest.TestCase):
    def test_standard_prompt_and_rate_limit_protections(self):
        prompt = load_standard_prompt(industry="半導體")
        self.assertIn("一階篩選", prompt)
        self.assertIn("二階篩選", prompt)
        self.assertIn("半導體", prompt)

        sample_pipeline = {
            "stage1": {"industry_filter": "半導體", "candidates": [], "promoted": [{"code": "2308"}]},
            "stage2": {"targets": [{"code": "2308", "name": "台達電", "quality_metrics": {}, "supply_chain": {}}]},
        }

        with tempfile.TemporaryDirectory() as tmp:
            state_path = os.path.join(tmp, "_llm_state.json")

            # 1. Missing API key returns cleanly without network
            no_key = TwLLMAnalyst(api_key="", state_path=state_path)
            res_empty = no_key.analyze(sample_pipeline, industry="半導體")
            self.assertFalse(res_empty["ok"])
            self.assertIn("GEMINI_API_KEY", res_empty["error"])

            # 2. Successful call -> cached hit -> cooldown block -> daily limit block
            analyst = TwLLMAnalyst(api_key="dummy-key", state_path=state_path)
            analyst.daily_limit = 2
            analyst.min_interval_sec = 300

            mock_resp = MagicMock(
                ok=True,
                json=lambda: {"candidates": [{"content": {"parts": [{"text": "完整分析報告"}]}}]},
            )
            with patch("tw_stock.llm_analyst.requests.post", return_value=mock_resp) as post_mock:
                res1 = analyst.analyze(sample_pipeline, industry="半導體", use_cache=True)
                self.assertTrue(res1["ok"])
                self.assertFalse(res1["cached"])
                self.assertEqual(post_mock.call_count, 1)

                # Volatile news/valuation timestamp changes still hit 12h cache
                volatile_pipeline = {
                    "stage1": {"industry_filter": "半導體", "candidates": [], "promoted": [{"code": "2308"}]},
                    "stage2": {"targets": [{"code": "2308", "name": "台達電", "quality_metrics": {}, "news": [{"title": "new"}], "supply_chain": {}}]},
                }
                res_cached = analyst.analyze(volatile_pipeline, industry="半導體", use_cache=True)
                self.assertTrue(res_cached["ok"])
                self.assertTrue(res_cached["cached"])
                self.assertEqual(post_mock.call_count, 1)

                # Forced uncached call inside cooldown returns fallback cache cleanly without calling API
                res_cd = analyst.analyze(sample_pipeline, industry="半導體", use_cache=False)
                self.assertTrue(res_cd["ok"])
                self.assertTrue(res_cd["cached"])
                self.assertIn("冷卻保護中", res_cd.get("fallback_note", ""))
                self.assertEqual(post_mock.call_count, 1)

                # When no cache exists for another industry during cooldown, blocks cleanly
                res_cd_other = analyst.analyze(sample_pipeline, industry="重電", use_cache=False)
                self.assertFalse(res_cd_other["ok"])
                self.assertIn("冷卻", res_cd_other["error"])

                # Simulate cooldown elapsed & reach daily limit (count=2)
                st = analyst._load_state()
                st["last_call_ts"] = 1.0
                analyst._save_state(st)
                res2 = analyst.analyze(sample_pipeline, industry="半導體", use_cache=False)
                self.assertTrue(res2["ok"])
                self.assertEqual(post_mock.call_count, 2)

                st = analyst._load_state()
                st["last_call_ts"] = 1.0
                analyst._save_state(st)
                res_limit = analyst.analyze(sample_pipeline, industry="重電", use_cache=False)
                self.assertFalse(res_limit["ok"])
                self.assertIn("上限", res_limit["error"])
                self.assertEqual(post_mock.call_count, 2)

            # 3. 503 overload automatically falls back once to fallback model without losing quota
            state_fb = os.path.join(tmp, "_llm_state_fb.json")
            fb_analyst = TwLLMAnalyst(
                api_key="dummy-key",
                model="gemini-3.5-flash",
                fallback_models="gemini-3.5-flash-lite,gemini-3.6-flash",
                state_path=state_fb,
            )
            resp_503 = MagicMock(
                ok=False,
                status_code=503,
                json=lambda: {"error": {"message": "high demand"}},
                text="high demand",
            )
            resp_ok = MagicMock(
                ok=True,
                json=lambda: {"candidates": [{"content": {"parts": [{"text": "備援報告"}]}}]},
            )
            with patch("tw_stock.llm_analyst.requests.post", side_effect=[resp_503, resp_ok]) as fb_mock:
                res_fb = fb_analyst.analyze(sample_pipeline, industry="半導體", use_cache=False)
                self.assertTrue(res_fb["ok"])
                self.assertEqual(res_fb["model"], "gemini-3.5-flash-lite")
                self.assertEqual(fb_mock.call_count, 2)


if __name__ == "__main__":
    unittest.main()
