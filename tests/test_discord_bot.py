"""Unit tests for Discord Bot helpers and authorization."""

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from discord_bot import (
    format_positions_text,
    format_quotes_text,
    format_watchlist_text,
    is_user_authorized,
    normalize_symbol,
    parse_allowed_user_ids,
)


class TestDiscordBotHelpers(unittest.TestCase):
    def test_allowed_user_ids_and_auth(self):
        self.assertEqual(parse_allowed_user_ids(""), set())
        ids = parse_allowed_user_ids("123456789012345678, 987654321098765432, bad")
        self.assertEqual(ids, {123456789012345678, 987654321098765432})
        self.assertTrue(is_user_authorized(123456789012345678, ids))
        self.assertFalse(is_user_authorized(111111, ids))
        self.assertFalse(is_user_authorized(123456789012345678, set()))

    def test_normalize_symbol(self):
        self.assertEqual(normalize_symbol(" 2308.tw "), "2308.TW")
        self.assertEqual(normalize_symbol("brk-b"), "BRK-B")
        with self.assertRaises(ValueError):
            normalize_symbol("bad symbol!")

    def test_formatters(self):
        pos_txt = format_positions_text(
            {"2308.TW": {"entry_price": 1125.0, "shares": 5, "entry_date": "2026-12-02"}}
        )
        self.assertIn("2308.TW", pos_txt)
        self.assertIn("NT$1125.00", pos_txt)
        self.assertIn("5股", pos_txt)

        wl_txt = format_watchlist_text(["2308.TW", "NVDA"])
        self.assertIn("2308.TW", wl_txt)
        self.assertIn("NVDA", wl_txt)

        q_txt = format_quotes_text(
            {
                "2308": {
                    "name": "台達電",
                    "price": 1165.0,
                    "prev_close": 1125.0,
                    "open": 1210.0,
                    "high": 1225.0,
                    "low": 1120.0,
                    "date": "20261202",
                    "time": "11:10:00",
                }
            },
            ["2308.TW", "9999"],
        )
        self.assertIn("台達電", q_txt)
        self.assertIn("NT$1165.00", q_txt)
        self.assertIn("+3.56%", q_txt)
        self.assertIn("查無報價", q_txt)


if __name__ == "__main__":
    unittest.main()
