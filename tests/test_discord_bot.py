"""Unit tests for Discord Bot helpers and authorization."""

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from discord_bot import (
    _chunk_discord_text,
    format_markdown_for_discord,
    format_positions_text,
    format_quotes_text,
    format_stage1_discord_embed_text,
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

    def test_discord_markdown_conversion_and_chunking(self):
        raw = (
            "## 一階篩選\n"
            "#### 小標題\n"
            "---\n"
            "| 代號 | 名稱 | 評級 | 安全邊際區間 | 三個月內關鍵催化劑 | 風險失效條件 |\n"
            "| :--- | :--- | :--- | :--- | :--- | :--- |\n"
            "| `2308` | 台達電 | 首選配置 | `1150-1200` | AI液冷出貨放量、Q4營收續創新高與毛利率回穩 | 宏觀經濟急速冷凍、大客戶拉貨遞延 |\n"
            "| `1519` | 華城 | 首選配置 | `520-550` | 北美強韌電網拉貨、年底交貨認列衝刺 | 美國電網政策轉向、交期進一步延後 |\n"
        )
        converted = format_markdown_for_discord(raw)
        self.assertNotIn("| :---", converted)
        self.assertNotIn("####", converted)
        self.assertNotIn("\n---\n", converted)
        self.assertIn("**小標題**", converted)
        self.assertIn("```text", converted)
        self.assertNotIn("`2308`  台達電", converted)
        self.assertIn("AI液冷出貨放量、Q4營收續創新高與毛利率回穩", converted)
        self.assertIn("美國電網政策轉向、交期進一步延後", converted)

        s1_text = format_stage1_discord_embed_text(
            {
                "candidates": [
                    {
                        "code": "2308",
                        "name": "台達電",
                        "price": 1235.0,
                        "pe": 33.78,
                        "pe_5y_avg": 23.58,
                        "dividend_yield": 1.03,
                        "percentile_52w": 21.56,
                        "current_ratio": 170.98,
                        "stage1_decision": "晉級首選標的",
                        "score": 50.0,
                        "elimination_reasons": [],
                    },
                    {
                        "code": "3596",
                        "name": "智易",
                        "price": 138.5,
                        "pe": 10.54,
                        "pe_5y_avg": 12.35,
                        "dividend_yield": 6.55,
                        "percentile_52w": 14.72,
                        "current_ratio": 122.77,
                        "stage1_decision": "淘汰",
                        "score": 40.0,
                        "elimination_reasons": ["流動比率 122.8% ≤ 150%"],
                    },
                ],
                "promoted": [{"code": "2308", "name": "台達電", "score": 50.0}],
            }
        )
        self.assertIn("```text", s1_text)
        self.assertIn("PASS", s1_text)
        self.assertIn("淘汰", s1_text)

        fenced = "```text\n" + ("line1234567890\n" * 20) + "```"
        chunks = _chunk_discord_text(fenced, limit=120)
        self.assertGreater(len(chunks), 1)
        for c in chunks:
            self.assertEqual(c.count("```") % 2, 0)


if __name__ == "__main__":
    unittest.main()
