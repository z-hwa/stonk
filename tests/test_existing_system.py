"""Unit tests for existing Stonk core, stores, server, and engines."""

import importlib
import os
import sys
import tempfile
import types
import unittest
from unittest.mock import MagicMock, patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from positions_store import (  # noqa: E402
    LocalPositionsStore,
    LocalWatchlistStore,
    get_store,
    get_watchlist_store,
)


def _has_module(name: str) -> bool:
    try:
        importlib.import_module(name)
        return True
    except ImportError:
        return False


class TestPositionsAndWatchlistStore(unittest.TestCase):
    def test_local_positions_crud(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "_positions.json")
            store = LocalPositionsStore(path)
            self.assertEqual(store.load(), {})

            store.add("nvda", 120.5, "2026-01-10")
            data = store.load()
            self.assertIn("NVDA", data)
            self.assertEqual(data["NVDA"]["entry_price"], 120.5)
            self.assertEqual(data["NVDA"]["entry_date"], "2026-01-10")
            self.assertNotIn("shares", data["NVDA"])

            store.add("2308.tw", 125.0, "2026-12-02", shares=5)
            data = store.load()
            self.assertEqual(data["2308.TW"]["entry_price"], 125.0)
            self.assertEqual(data["2308.TW"]["shares"], 5.0)

            store.remove("NVDA")
            store.remove("2308.TW")
            self.assertEqual(store.load(), {})

    def test_local_watchlist_crud(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "_watchlist.json")
            wl = LocalWatchlistStore(path)
            self.assertEqual(wl.load(), [])
            wl.add("tsm")
            wl.add("2330.tw")
            wl.add("TSM")
            self.assertEqual(wl.load(), ["2330.TW", "TSM"])
            wl.remove("tsm")
            self.assertEqual(wl.load(), ["2330.TW"])

    def test_get_store_defaults_to_local(self):
        with patch.dict(os.environ, {"POSITIONS_BACKEND": "local"}, clear=False):
            self.assertIsInstance(get_store(), LocalPositionsStore)
            self.assertIsInstance(get_watchlist_store(), LocalWatchlistStore)


class TestLoggingAndDiscordCore(unittest.TestCase):
    def test_daily_file_handler_idempotent(self):
        from core.logging_utils import ensure_daily_file_handler, get_module_logger

        with tempfile.TemporaryDirectory() as tmp:
            logger = get_module_logger("test_daily_logger_unique")
            logger.handlers.clear()
            ensure_daily_file_handler(logger, "unit", base_dir=tmp)
            ensure_daily_file_handler(logger, "unit", base_dir=tmp)
            self.assertEqual(len(logger.handlers), 1)
            for h in list(logger.handlers):
                logger.removeHandler(h)
                h.close()

    def test_discord_chunking_and_empty_webhook(self):
        # Provide lightweight requests stub if requests is not installed in bare test env
        fake_requests = None
        if not _has_module("requests"):
            fake_requests = types.ModuleType("requests")
            fake_requests.post = MagicMock()
            sys.modules["requests"] = fake_requests
        try:
            from core.discord_client import _chunk_description, send_discord

            chunks = _chunk_description("line\n" * 2000, limit=100)
            self.assertGreater(len(chunks), 1)
            self.assertTrue(all(len(c) <= 100 for c in chunks))
            with patch.dict(
                os.environ,
                {"DISCORD_BOT_TOKEN": "", "DISCORD_NOTIFY_CHANNEL_ID": ""},
                clear=False,
            ):
                self.assertFalse(send_discord("", "title", "desc"))

            with patch("core.discord_client.requests.post") as mock_post:
                mock_post.return_value = MagicMock(ok=True)
                ok = send_discord(
                    "",
                    "Test",
                    "Hello",
                    bot_token="bot-tok",
                    channel_id="1394140816355627049",
                )
                self.assertTrue(ok)
                called_url = mock_post.call_args[0][0]
                self.assertIn("/channels/1394140816355627049/messages", called_url)
                self.assertEqual(
                    mock_post.call_args[1]["headers"]["Authorization"],
                    "Bot bot-tok",
                )
        finally:
            if fake_requests is not None:
                sys.modules.pop("requests", None)


@unittest.skipUnless(
    _has_module("pandas") and _has_module("numpy") and _has_module("yfinance") and _has_module("dotenv"),
    "requires pandas, numpy, yfinance, python-dotenv",
)
class TestEnginesWithMarketDeps(unittest.TestCase):
    def _make_ohlcv(self, n=260, start_price=100.0, step=0.2):
        import numpy as np
        import pandas as pd

        dates = pd.date_range("2025-01-01", periods=n, freq="B")
        close = pd.Series([start_price + i * step for i in range(n)], index=dates)
        df = pd.DataFrame(
            {
                "Open": close * 0.995,
                "High": close * 1.01,
                "Low": close * 0.99,
                "Close": close,
                "Volume": np.full(n, 1_000_000.0),
            },
            index=dates,
        )
        return df

    def test_indicators_and_profit_taking(self):
        import pandas as pd
        from core.indicators import calc_atr, calc_bollinger, calc_macd, calc_rsi
        from profit_taking_engine import ProfitTakingEngine, _tw_intraday_volume_scale

        df = self._make_ohlcv()
        rsi = calc_rsi(df["Close"])
        self.assertGreater(float(rsi.iloc[-1]), 70.0)
        macd, sig = calc_macd(df["Close"])
        self.assertEqual(len(macd), len(sig))
        up, mid, lo = calc_bollinger(df["Close"])
        self.assertTrue((up.dropna() >= mid.dropna()).all())
        self.assertTrue((mid.dropna() >= lo.dropna()).all())
        atr = calc_atr(df["High"], df["Low"], df["Close"])
        self.assertGreater(float(atr.iloc[-1]), 0.0)

        engine = ProfitTakingEngine(["NVDA", "2308.TW"])
        self.assertTrue(engine._matches_market("2308.TW", "tw"))
        self.assertFalse(engine._matches_market("NVDA", "tw"))
        self.assertTrue(engine._matches_market("NVDA", "us"))
        ohlcv = engine._extract_ohlcv(df)
        sigs = engine.evaluate_profit_take(ohlcv, entry_price=80.0, entry_date="2025-01-01")
        names = [n for n, _, _ in sigs]
        self.assertIn("RSI過熱", names)
        self.assertIn("漲幅達標", names)

        # TW intraday volume scaling avoids false 量價背離 at 10:30 when 1/3 day has elapsed
        scale_1030 = _tw_intraday_volume_scale(pd.Timestamp("2026-12-03 10:30:00+08:00"))
        self.assertAlmostEqual(scale_1030, 3.0)
        ohlcv_tw = {k: v.copy() for k, v in ohlcv.items()}
        ohlcv_tw["volume"].iloc[-1] = 400_000.0  # 0.4x avg daily vol, but 1.2x projected at 10:30
        tw_sigs = engine.evaluate_profit_take(
            ohlcv_tw,
            entry_price=125.0,
            entry_date="2025-11-01",
            symbol="2308.TW",
            is_intraday_tw=True,
            now_tw=pd.Timestamp("2026-12-03 10:30:00+08:00"),
        )
        self.assertNotIn("量價背離", [n for n, _, _ in tw_sigs])
        self.assertIn("波段達標", [n for n, _, _ in tw_sigs])

        # Two-tier classification: ATR trailing stop + profit target (>=4) -> FULL_EXIT; score 4 without ATR -> TRIM
        self.assertEqual(engine._classify_profit_take_level([("ATR停利", 3, ""), ("波段達標", 1, "")], 4), "FULL_EXIT")
        self.assertEqual(engine._classify_profit_take_level([("RSI過熱", 2, ""), ("均線乖離", 2, "")], 4), "TRIM")

        # TW defensive stop-loss check when underwater
        def_sigs = engine.evaluate_tw_defense(ohlcv, entry_price=200.0)
        self.assertIn("觸及停損線", [n for n, _, _ in def_sigs])

        # Bottom-fishing below MA50 & MA250 should NOT trigger MA breakdown alerts unless hitting stop-loss
        df_down = self._make_ohlcv(start_price=200.0, step=-0.25)
        ohlcv_down = engine._extract_ohlcv(df_down)
        last_close = float(ohlcv_down["close"].iloc[-1])
        entry_dt = str(ohlcv_down["close"].index[-3].date())
        self.assertEqual(
            engine.evaluate_tw_defense(ohlcv_down, entry_price=last_close * 0.96, entry_date=entry_dt),
            [],
        )
        # Hard stop-loss still fires even on bottom-fishing positions
        sl_sigs = engine.evaluate_tw_defense(ohlcv_down, entry_price=last_close * 1.15, entry_date=entry_dt)
        self.assertIn("觸及停損線", [n for n, _, _ in sl_sigs])
        # Crossing down from above MA50 & MA250 DOES trigger MA breakdown alerts
        df_break = self._make_ohlcv(start_price=100.0, step=0.2)
        df_break.iloc[-2:, df_break.columns.get_loc("Close")] = 90.0
        break_sigs = engine.evaluate_tw_defense(
            engine._extract_ohlcv(df_break),
            entry_price=150.0,
            entry_date=str(df_break.index[-10].date()),
        )
        break_names = [n for n, _, _ in break_sigs]
        self.assertIn("連2日跌破MA50", break_names)
        self.assertIn("跌破年線", break_names)

        # Consolidated single-message scan notification (never sends multiple pings per scan)
        with patch("profit_taking_engine._ensure_file_handler"), \
             patch.object(engine.positions_store, "load", return_value={"2308.TW": {"entry_price": 150.0, "entry_date": str(df_break.index[-10].date())}}), \
             patch.object(engine, "_load_ohlcv", side_effect=lambda sym, **kw: engine._extract_ohlcv(df_break) if sym == "2308.TW" else ohlcv), \
             patch.object(engine, "evaluate_reentry", return_value=[("RSI冷卻", 2, "RSI=45"), ("長期多頭", 2, "MA50>MA250")]), \
             patch.object(engine, "send_discord") as mock_send:
            engine.run_profit_scan(market_filter=None, use_realtime_tw=False, quiet_if_empty=False)
            self.assertEqual(mock_send.call_count, 1)
            sent_body = mock_send.call_args[0][1]
            self.assertIn("防守停損提醒", sent_body)
            self.assertIn("加倉機會", sent_body)
            self.assertIn("重新入場觀察", sent_body)

    def test_long_term_growth_metrics(self):
        from long_term_engine import LongTermEngine

        engine = LongTermEngine(["NVDA"])
        qdata = {
            "revenue": [100, 110, 120, 130, 145],
            "net_income": [10, 12, 14, 16, 20],
            "op_income": [20, 22, 25, 28, 35],
            "eps": [1.0, 1.1, 1.2, 1.3, 1.5],
            "fcf": [10, 11, 12, 13, 15],
            "surprise": [0.06, 0.07, 0.08, 0.09],
            "eps_rev_up": 10,
            "eps_rev_down": 2,
            "roe": 0.30,
        }
        metrics = engine._calc_growth_metrics(qdata)
        self.assertEqual(metrics["growth_score_max"], 108)
        self.assertGreater(metrics["growth_score"], 80)


@unittest.skipUnless(_has_module("fastapi"), "requires fastapi")
class TestPositionsServer(unittest.TestCase):
    def test_render_escapes_html_and_normalizes_tw_symbols(self):
        from positions_server import _normalize_symbol, _render

        self.assertEqual(_normalize_symbol(" 2330.tw "), "2330.TW")
        self.assertEqual(_normalize_symbol("brk-b"), "BRK-B")
        rendered = _render(
            {"<script>": {"entry_price": 10, "entry_date": "2026-01-01"}},
            ["2330.TW"],
        )
        self.assertNotIn("<script>", rendered)
        self.assertIn("&lt;script&gt;", rendered)


if __name__ == "__main__":
    unittest.main()
