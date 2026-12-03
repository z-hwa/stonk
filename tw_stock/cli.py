"""CLI tools for the Taiwan Stock 3-month recommendation & fundamental database system."""

import argparse
import json
import os
import sys
from typing import List, Optional

from dotenv import load_dotenv

load_dotenv()

from tw_stock.db import TwStockDB
from tw_stock.fetcher import TwDataFetcher
from tw_stock.llm_analyst import run_tw_llm_analysis
from tw_stock.screener import TwThreeMonthScreener, format_stage1_markdown
from tw_stock.supply_chain import seed_curated_universe

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_PROMPT_PATH = os.path.join(_PROJECT_ROOT, "prompts", "tw_3m_analyst_prompt.md")


def _parse_codes(raw_codes: Optional[List[str]]) -> Optional[List[str]]:
    if not raw_codes:
        return None
    out: List[str] = []
    for item in raw_codes:
        for part in str(item).split(","):
            p = part.strip()
            if p:
                out.append(p)
    return out or None


def cmd_sync(args) -> int:
    db = TwStockDB(args.db)
    fetcher = TwDataFetcher(db)
    screener = TwThreeMonthScreener(db, fetcher)
    codes = _parse_codes(args.codes)
    res = screener.sync_data(
        codes=codes,
        industry=args.industry,
        sync_market_wide=not args.skip_openapi,
        sync_yfinance=not args.skip_yf,
        include_supply_chain=not args.no_supply_chain,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def cmd_quote(args) -> int:
    db = TwStockDB(args.db)
    seed_curated_universe(db)
    fetcher = TwDataFetcher(db)
    codes = _parse_codes(args.codes) or []
    quotes = fetcher.fetch_realtime_quotes(codes)
    print(json.dumps(quotes, ensure_ascii=False, indent=2))
    return 0


def cmd_screen(args) -> int:
    db = TwStockDB(args.db)
    fetcher = TwDataFetcher(db)
    screener = TwThreeMonthScreener(db, fetcher)
    codes = _parse_codes(args.codes)
    if args.sync:
        screener.sync_data(codes=codes, industry=args.industry)
    result = screener.run_full_pipeline(
        codes=codes,
        industry=args.industry,
        candidate_pool_size=args.limit,
        promote_top_k=args.top_k,
        fetch_news=not args.no_news,
        save_snapshot=not args.no_save,
    )
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(format_stage1_markdown(result["stage1"]))
        promoted = result["stage1"].get("promoted", [])
        if promoted:
            print("\n### 晉級首選標的:", ", ".join(f"{c['code']} {c['name']}" for c in promoted))
        else:
            print("\n⚠️ 目前資料庫無符合全部條件的晉級標的（可先執行 `sync` 同步最新財報與股價）。")
    return 0


def cmd_inspect(args) -> int:
    db = TwStockDB(args.db)
    seed_curated_universe(db)
    fetcher = TwDataFetcher(db)
    screener = TwThreeMonthScreener(db, fetcher)
    codes = _parse_codes(args.codes) or []
    if args.sync:
        screener.sync_data(codes=codes, sync_market_wide=not args.skip_openapi)
    s2 = screener.run_stage2(codes, fetch_news=not args.no_news)
    print(json.dumps(s2, ensure_ascii=False, indent=2))
    return 0


def cmd_news(args) -> int:
    db = TwStockDB(args.db)
    seed_curated_universe(db)
    fetcher = TwDataFetcher(db)
    codes = _parse_codes(args.codes) or []
    out = {}
    for c in codes:
        out[c] = {
            "mops_announcements": db.get_announcements(c, limit=5),
            "news": fetcher.fetch_stock_news(c, limit=args.limit),
        }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def cmd_prompt(args) -> int:
    if not os.path.exists(DEFAULT_PROMPT_PATH):
        print(f"找不到 prompt 模板: {DEFAULT_PROMPT_PATH}", file=sys.stderr)
        return 1
    with open(DEFAULT_PROMPT_PATH, "r", encoding="utf-8") as f:
        template = f.read()

    industry_str = args.industry or "（留白，由系統自動配置涵蓋電子、傳產、設備等產業）"
    rendered = template.replace("{{INDUSTRY_FOCUS}}", industry_str)
    print(rendered)

    if args.with_data:
        db = TwStockDB(args.db)
        screener = TwThreeMonthScreener(db)
        result = screener.run_full_pipeline(
            industry=args.industry,
            candidate_pool_size=10,
            promote_top_k=3,
            fetch_news=not args.no_news,
            save_snapshot=False,
        )
        print("\n---\n### 系統預先檢索之真實市場與財報數據 (JSON)\n```json")
        print(json.dumps(result, ensure_ascii=False, indent=2))
        print("```")
    return 0


def cmd_analyze(args) -> int:
    res = run_tw_llm_analysis(
        industry=args.industry,
        sync=args.sync,
        limit=args.limit,
        top_k=args.top_k,
        use_cache=not args.no_cache,
    )
    llm = res["llm"]
    if llm.get("ok"):
        tag = "（快取）" if llm.get("cached") else ""
        print(f"=== LLM 分析報告 {tag} ===")
        print(llm["text"])
        return 0
    print(format_stage1_markdown(res["pipeline"]["stage1"]))
    print(f"\n⚠️ LLM 分析未執行: {llm.get('error')}")
    return 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Taiwan Stock 3-Month Analyst & Data CLI")
    parser.add_argument("--db", default=None, help="Path to SQLite DB (default: dataset/tw_stocks.db)")
    sub = parser.add_subparsers(dest="command", required=True)

    p_sync = sub.add_parser("sync", help="Sync TWSE/TPEx OpenAPI + yfinance 5Y fundamentals into SQLite")
    p_sync.add_argument("--codes", nargs="*", help="Specific stock codes (e.g. 2330 2383)")
    p_sync.add_argument("--industry", help="Industry keyword filter (e.g. 半導體, 重電, AI伺服器)")
    p_sync.add_argument("--skip-openapi", action="store_true", help="Skip TWSE/TPEx market-wide OpenAPI sync")
    p_sync.add_argument("--skip-yf", action="store_true", help="Skip yfinance 5Y history/statements sync")
    p_sync.add_argument("--no-supply-chain", action="store_true", help="Do not auto-include upstream/downstream peers")
    p_sync.set_defaults(func=cmd_sync)

    p_quote = sub.add_parser("quote", help="Fetch real-time TWSE MIS quotes")
    p_quote.add_argument("codes", nargs="+", help="Stock codes (e.g. 2330 2454)")
    p_quote.set_defaults(func=cmd_quote)

    p_screen = sub.add_parser("screen", help="Run Stage 1 + Stage 2 screening")
    p_screen.add_argument("--codes", nargs="*", help="Candidate codes")
    p_screen.add_argument("--industry", help="Industry focus filter")
    p_screen.add_argument("--limit", type=int, default=10, help="Stage 1 candidate pool size (default: 10)")
    p_screen.add_argument("--top-k", type=int, default=3, help="Max promoted targets (default: 3)")
    p_screen.add_argument("--sync", action="store_true", help="Sync fresh data before screening")
    p_screen.add_argument("--no-news", action="store_true", help="Skip fetching Google News RSS in Stage 2")
    p_screen.add_argument("--no-save", action="store_true", help="Do not store analysis snapshot")
    p_screen.add_argument("--json", action="store_true", help="Output full JSON payload")
    p_screen.set_defaults(func=cmd_screen)

    p_inspect = sub.add_parser("inspect", help="Deep-dive Stage 2 inspection for specific stock codes")
    p_inspect.add_argument("codes", nargs="+", help="Stock codes to inspect")
    p_inspect.add_argument("--sync", action="store_true", help="Sync fresh data before inspecting")
    p_inspect.add_argument("--skip-openapi", action="store_true", help="Skip market-wide OpenAPI sync when --sync")
    p_inspect.add_argument("--no-news", action="store_true", help="Skip Google News RSS")
    p_inspect.set_defaults(func=cmd_inspect)

    p_news = sub.add_parser("news", help="Fetch MOPS announcements and news headlines")
    p_news.add_argument("codes", nargs="+", help="Stock codes")
    p_news.add_argument("--limit", type=int, default=6, help="Max news items per stock")
    p_news.set_defaults(func=cmd_news)

    p_prompt = sub.add_parser("prompt", help="Print maintained 3-month analyst prompt (with optional live DB context)")
    p_prompt.add_argument("--industry", default=None, help="Industry focus")
    p_prompt.add_argument("--with-data", action="store_true", help="Append Stage 1/2 JSON data from local DB")
    p_prompt.add_argument("--no-news", action="store_true", help="Skip news when --with-data is set")
    p_prompt.set_defaults(func=cmd_prompt)

    p_analyze = sub.add_parser("analyze", help="Run Stage 1+2 screening and Gemini LLM standard-prompt analysis")
    p_analyze.add_argument("--industry", default=None, help="Industry focus")
    p_analyze.add_argument("--limit", type=int, default=10, help="Candidate pool size (default: 10)")
    p_analyze.add_argument("--top-k", type=int, default=3, help="Max promoted targets (default: 3)")
    p_analyze.add_argument("--sync", action="store_true", help="Sync fresh data before analyzing")
    p_analyze.add_argument("--no-cache", action="store_true", help="Bypass 12h LLM response cache (still respects quota/cooldown)")
    p_analyze.set_defaults(func=cmd_analyze)

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
