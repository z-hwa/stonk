"""Two-stage 3-month swing screening & deep-dive orchestrator for Taiwan stocks."""

from typing import Any, Dict, List, Optional

from tw_stock.db import TwStockDB
from tw_stock.fetcher import TwDataFetcher
from tw_stock.metrics import compute_stage2_quality_metrics, evaluate_stage1_candidate
from tw_stock.supply_chain import (
    CURATED_TW_UNIVERSE,
    build_supply_chain_report,
    seed_curated_universe,
)


class TwThreeMonthScreener:
    """Coordinates data sync, Stage 1 quantitative filtering, and Stage 2 supply-chain deep dive."""

    def __init__(
        self,
        db: Optional[TwStockDB] = None,
        fetcher: Optional[TwDataFetcher] = None,
    ):
        self.db = db or TwStockDB()
        self.fetcher = fetcher or TwDataFetcher(self.db)

    def ensure_universe_seeded(self) -> None:
        seed_curated_universe(self.db)

    def select_candidate_codes(
        self,
        codes: Optional[List[str]] = None,
        industry: Optional[str] = None,
        pool_limit: int = 30,
    ) -> List[str]:
        """Select candidate codes either explicitly, by industry keyword, or from curated universe."""
        self.ensure_universe_seeded()
        if codes:
            return [str(c).strip() for c in codes if str(c).strip()]

        matched = self.db.list_companies(industry_keyword=industry, exclude_financial=False)
        if industry:
            curated_codes = {item["code"] for item in CURATED_TW_UNIVERSE}
            kw = industry.strip()
            sector_exact = [
                c["code"]
                for c in matched
                if kw in (c.get("sector_tag") or "") or kw in (c.get("industry") or "")
            ]
            prioritized = [c for c in sector_exact if c in curated_codes]
            secondary = [c for c in sector_exact if c not in curated_codes]
            name_only = [
                c["code"] for c in matched if c["code"] not in sector_exact
            ]
            return (prioritized + secondary + name_only)[:pool_limit]

        # Default diversified pool from curated universe (excluding financials unless requested)
        return [
            item["code"]
            for item in CURATED_TW_UNIVERSE
            if not item.get("is_financial")
        ][:pool_limit]

    def sync_data(
        self,
        codes: Optional[List[str]] = None,
        industry: Optional[str] = None,
        sync_market_wide: bool = True,
        sync_yfinance: bool = True,
        include_supply_chain: bool = True,
    ) -> Dict[str, Any]:
        """Sync TWSE/TPEx open data and yfinance 5Y history/financials into SQLite."""
        self.ensure_universe_seeded()
        target_codes = self.select_candidate_codes(codes=codes, industry=industry)

        # Include upstream/downstream peers so Stage 2 cross-checks have real numbers
        all_sync_codes = list(dict.fromkeys(target_codes))
        if include_supply_chain:
            for c in target_codes:
                sc = self.db.get_supply_chain(c)
                if sc:
                    for rel in (
                        sc.get("upstream_codes", [])
                        + sc.get("downstream_codes", [])
                        + sc.get("peer_codes", [])
                    ):
                        if rel not in all_sync_codes:
                            all_sync_codes.append(rel)

        summary: Dict[str, Any] = {
            "target_codes": target_codes,
            "all_sync_codes": all_sync_codes,
        }

        if sync_market_wide:
            summary["directory"] = self.fetcher.sync_market_directory()
            summary["daily_valuations"] = self.fetcher.sync_daily_valuations()
            summary["monthly_revenues"] = self.fetcher.sync_monthly_revenues()
            summary["announcements"] = self.fetcher.sync_twse_announcements(all_sync_codes)

        yf_results = []
        if sync_yfinance:
            for c in all_sync_codes:
                try:
                    yf_results.append(self.fetcher.sync_stock_yfinance(c))
                except Exception as exc:
                    yf_results.append({"code": c, "ok": False, "error": str(exc)})
        summary["yfinance"] = yf_results
        return summary

    def run_stage1(
        self,
        codes: Optional[List[str]] = None,
        industry: Optional[str] = None,
        candidate_pool_size: int = 10,
        promote_top_k: int = 3,
    ) -> Dict[str, Any]:
        """
        Execute Stage 1 screening over candidate pool, returning:
        - ``candidates``: up to ``candidate_pool_size`` evaluated stocks (sorted by score)
        - ``promoted``: top 2-3 passing stocks
        - ``eliminated``: eliminated stocks with explicit reasons
        """
        eval_codes = self.select_candidate_codes(
            codes=codes, industry=industry, pool_limit=max(candidate_pool_size * 3, 20)
        )

        evaluated: List[Dict[str, Any]] = []
        for code in eval_codes:
            comp = self.db.get_company(code)
            if not comp:
                continue
            val = self.db.get_latest_valuation(code)
            annual = self.db.get_annual_cashflows(code, limit=5)
            qtrs = self.db.get_quarterly_financials(code, limit=8)
            revs = self.db.get_monthly_revenues(code, limit=3)
            evaluated.append(evaluate_stage1_candidate(comp, val, annual, qtrs, revs))

        # Prioritize candidates that have data and rank passing candidates first
        evaluated.sort(
            key=lambda x: (
                1 if x["status"] == "晉級候選" else 0,
                1 if x["price"] is not None else 0,
                x["score"],
            ),
            reverse=True,
        )

        pool = evaluated[:candidate_pool_size]
        passing = [c for c in pool if c["status"] == "晉級候選"]
        promoted = passing[:promote_top_k]
        promoted_codes = {c["code"] for c in promoted}

        # Mark remaining candidates clearly if passing count exceeds top_k
        for item in pool:
            if item["code"] in promoted_codes:
                item["stage1_decision"] = "晉級首選標的"
            elif item["status"] == "晉級候選":
                item["stage1_decision"] = "備選觀察 (未入前三)"
            else:
                item["stage1_decision"] = "淘汰"

        eliminated = [c for c in pool if c["status"] == "淘汰"]

        return {
            "industry_filter": industry or "全市場自動配置",
            "evaluated_total": len(evaluated),
            "candidates": pool,
            "promoted": promoted,
            "eliminated": eliminated,
        }

    def run_stage2(
        self, codes: List[str], fetch_news: bool = True
    ) -> Dict[str, Any]:
        """Execute Stage 2 deep-dive (quality, supply chain cross-check, guidance/news)."""
        details: List[Dict[str, Any]] = []
        for code in codes:
            code = str(code).strip()
            comp = self.db.get_company(code) or {"code": code, "name": code}
            val = self.db.get_latest_valuation(code) or {}
            qtrs = self.db.get_quarterly_financials(code, limit=8)
            revs = self.db.get_monthly_revenues(code, limit=12)
            annual = self.db.get_annual_cashflows(code, limit=5)

            quality = compute_stage2_quality_metrics(qtrs, revs)
            supply_chain = build_supply_chain_report(self.db, code)
            announcements = self.db.get_announcements(code, limit=8)
            news = self.fetcher.fetch_stock_news(code, limit=6) if fetch_news else []

            details.append(
                {
                    "code": code,
                    "name": comp.get("name", code),
                    "market": comp.get("market"),
                    "industry": comp.get("industry") or comp.get("sector_tag") or "",
                    "valuation": val,
                    "annual_cashflow": annual,
                    "quality_metrics": quality,
                    "supply_chain": supply_chain,
                    "announcements": announcements,
                    "news": news,
                }
            )

        return {"targets": details}

    def run_full_pipeline(
        self,
        codes: Optional[List[str]] = None,
        industry: Optional[str] = None,
        candidate_pool_size: int = 10,
        promote_top_k: int = 3,
        fetch_news: bool = True,
        save_snapshot: bool = True,
    ) -> Dict[str, Any]:
        """Run Stage 1 + Stage 2 and optionally store snapshot in SQLite."""
        s1 = self.run_stage1(
            codes=codes,
            industry=industry,
            candidate_pool_size=candidate_pool_size,
            promote_top_k=promote_top_k,
        )
        promoted_codes = [c["code"] for c in s1["promoted"]]
        s2 = self.run_stage2(promoted_codes, fetch_news=fetch_news) if promoted_codes else {"targets": []}

        snapshot_id = None
        if save_snapshot:
            snapshot_id = self.db.save_snapshot(
                industry_filter=industry or "",
                stage1=s1,
                stage2=s2,
            )
        return {"snapshot_id": snapshot_id, "stage1": s1, "stage2": s2}


def format_stage1_markdown(stage1: Dict[str, Any]) -> str:
    """Format Stage 1 screening results as a structured Markdown table."""
    lines = [
        f"## 【一階篩選總表】（產業配置：{stage1.get('industry_filter', '自動配置')}）",
        "",
        "| 代號 | 名稱 | 產業 | 參考股價 | PE / 5Y均PE | 殖利率 | 52週分位 | TTM EPS | 單季EPS(YoY) | 流動比率 | 5Y OCF正年數 | 結果 | 原因 / 備註 |",
        "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---|",
    ]

    def _fmt(v, suffix="", digits=2):
        if v is None:
            return "N/A"
        return f"{v:.{digits}f}{suffix}"

    for c in stage1.get("candidates", []):
        pe_str = f"{_fmt(c.get('pe'), digits=1)} / {_fmt(c.get('pe_5y_avg'), digits=1)}"
        eps_yoy = c.get("eps_yoy_pct")
        eps_str = f"{_fmt(c.get('latest_q_eps'))} ({_fmt(eps_yoy, '%', 1) if eps_yoy is not None else 'N/A'})"
        cr_str = "金融豁免" if c.get("is_financial") else _fmt(c.get("current_ratio"), "%", 1)
        ocf_str = f"{c.get('ocf_positive_years', 0)}/{c.get('years_evaluated', 0)}"
        reason = "；".join(c.get("elimination_reasons") or []) or f"評分 {c.get('score')}"
        lines.append(
            f"| {c['code']} | {c['name']} | {c.get('industry', '')} | "
            f"{_fmt(c.get('price'))} | {pe_str} | {_fmt(c.get('dividend_yield'), '%', 2)} | "
            f"{_fmt(c.get('percentile_52w'), '%', 1)} | {_fmt(c.get('ttm_eps'))} | "
            f"{eps_str} | {cr_str} | {ocf_str} | **{c.get('stage1_decision', c['status'])}** | {reason} |"
        )
    return "\n".join(lines)
