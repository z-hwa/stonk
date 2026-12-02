import os
import sqlite3
from datetime import datetime

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger
from dotenv import load_dotenv
from pytz import timezone

from core.logging_utils import ensure_daily_file_handler, get_module_logger
from data_manager import update_local_cache
from discord_bot import start_discord_bot_in_background
from engine import StockEngine
from long_term_engine import LongTermEngine
from positions_store import get_store, get_watchlist_store
from profit_taking_engine import ProfitTakingEngine, is_tw_symbol
from trade_engine import TradeTimingEngine  # noqa: F401 (保留給排程切換)
from value_engine import ValueEngine  # noqa: F401 (保留給排程切換)

load_dotenv()

logger = get_module_logger("main_scheduler")


def get_watchlist_from_db():
    """從 SQLite 讀取最新的監控清單"""
    try:
        with sqlite3.connect("dataset/stocks.db") as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT symbol FROM watchlist")
            return [row[0] for row in cursor.fetchall()]
    except Exception as e:
        print(f"讀取資料庫失敗: {e}")
        logger.error(f"讀取資料庫失敗: {e}")
        return []


def get_timing_watchlist():
    """從 GCS/本機 watchlist store 讀取，若為空則 fallback 到 TIMING_WATCHLIST env var"""
    wl = get_watchlist_store().load()
    if wl:
        return wl
    raw = os.getenv("TIMING_WATCHLIST", "")
    return [s.strip() for s in raw.split(",") if s.strip()]


def get_lt_watchlist():
    """長期清單：LT_WATCHLIST env var，若空則沿用 get_timing_watchlist()"""
    raw = os.getenv("LT_WATCHLIST", "")
    if raw.strip():
        return [s.strip() for s in raw.split(",") if s.strip()]
    return get_timing_watchlist()


def long_term_scan_job():
    """長期 (年尺度) 掃描，每週執行一次"""
    lt_list = get_lt_watchlist()
    if not lt_list:
        return
    update_local_cache(symbols=lt_list)
    lt_engine = LongTermEngine(lt_list)
    lt_engine.run_long_term_scan()


def daily_scan_job():
    """收盤後完整掃描：資料同步 → RSI → 價值 → 交易時機 (目前停用)"""
    pass


def timing_scan_job():
    """美股盤前交易時機掃描 + 獲利回收 (自選股 ∪ GCP 持倉，排除台股)"""
    timing_list = get_timing_watchlist()
    held = list(get_store().load().keys())
    scan_list = sorted(s for s in (set(timing_list) | set(held)) if not is_tw_symbol(s))
    if not scan_list:
        return
    update_local_cache(symbols=scan_list)

    pt_engine = ProfitTakingEngine(timing_list)
    pt_engine.run_profit_scan(market_filter="us")


def tw_timing_scan_job(use_realtime: bool = True, quiet_if_empty: bool = True):
    """台股盤中/盤後獲利回收掃描 (自選股 ∪ GCP 持倉中之 .TW / .TWO)"""
    timing_list = get_timing_watchlist()
    held = list(get_store().load().keys())
    tw_list = sorted(s for s in (set(timing_list) | set(held)) if is_tw_symbol(s))
    if not tw_list:
        return
    update_local_cache(symbols=tw_list)

    pt_engine = ProfitTakingEngine(timing_list)
    pt_engine.run_profit_scan(
        market_filter="tw",
        use_realtime_tw=use_realtime,
        quiet_if_empty=quiet_if_empty,
    )


def _run_safely(job_name: str, fn, notifier: StockEngine):
    """安全執行排程任務，避免單次網路/資料異常中斷整體排程器"""
    ensure_daily_file_handler(logger, "scheduler")
    try:
        fn()
    except Exception as exc:
        logger.exception(f"排程任務 [{job_name}] 執行失敗: {exc}")
        print(f"❌ 排程任務 [{job_name}] 執行失敗: {exc}")
        notifier.send_discord(
            f"⚠️ 排程錯誤: {job_name}",
            f"執行發生例外：`{type(exc).__name__}: {exc}`",
            color=0xE74C3C,
        )


def main():
    ensure_daily_file_handler(logger, "scheduler")
    tw_tz = timezone("Asia/Taipei")
    scheduler = BlockingScheduler(timezone=tw_tz)
    system_engine = StockEngine([])

    # 1. 啟動通知
    system_engine.send_discord(
        "系統狀態",
        "🚀 監控排程系統已啟動\n"
        "模式：台股盤中/盤後止盈 + 美股獲利回收 + 長期掃描\n"
        f"時區：UTC+8 | 時間：`{datetime.now(tw_tz).strftime('%Y-%m-%d %H:%M:%S')}`",
        color=0x3498DB,
    )

    # 2. 啟動時執行一次美股與台股掃描
    _run_safely("timing_scan_startup", timing_scan_job, system_engine)
    _run_safely(
        "tw_timing_scan_startup",
        lambda: tw_timing_scan_job(use_realtime=True, quiet_if_empty=False),
        system_engine,
    )

    # 3. 台股盤中 + 盤後止盈掃描 (週一至五 10:30, 12:30 盤中即時；13:45 收盤確認)
    for hour, minute, rt, quiet, jid in (
        (10, 30, True, True, "tw_scan_1030"),
        (12, 30, True, True, "tw_scan_1230"),
        (13, 45, False, False, "tw_scan_1345"),
    ):
        scheduler.add_job(
            lambda _rt=rt, _q=quiet, _jid=jid: _run_safely(
                _jid, lambda: tw_timing_scan_job(use_realtime=_rt, quiet_if_empty=_q), system_engine
            ),
            CronTrigger(day_of_week="mon-fri", hour=hour, minute=minute, second=0, timezone=tw_tz),
            id=jid,
        )

    # 4. 美股盤前獲利回收掃描 (週一至五 22:00 UTC+8)
    scheduler.add_job(
        lambda: _run_safely("timing_scan_job", timing_scan_job, system_engine),
        CronTrigger(day_of_week="mon-fri", hour=22, minute=0, second=0, timezone=tw_tz),
        id="timing_scan_job",
    )

    # 5. 長期 (年尺度) 掃描 (每週日 22:00 UTC+8)
    scheduler.add_job(
        lambda: _run_safely("long_term_scan_job", long_term_scan_job, system_engine),
        CronTrigger(day_of_week="sun", hour=22, minute=0, second=0, timezone=tw_tz),
        id="long_term_scan_job",
    )

    # 6. 心跳通知 (每 12 小時)
    def _heartbeat():
        system_engine.send_discord(
            "系統心跳",
            f"💓 系統正常運行中\n時間：`{datetime.now(tw_tz).strftime('%Y-%m-%d %H:%M:%S')}`",
            0x2ECC71,
        )

    _heartbeat()
    scheduler.add_job(_heartbeat, "interval", hours=12, id="heartbeat_job")

    print("排程器運行中... (UTC+8)")
    print("  台股平日 10:30/12:30/13:45 | 美股平日 22:00 | 週日 22:00 長期 | 每 12h 心跳")
    bot_thread = start_discord_bot_in_background()
    if bot_thread is not None:
        print("  🤖 Discord Bot 指令監聽已啟動")
    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        system_engine.send_discord("系統關閉", "⚠️ 監控系統已停止運行。", color=0xE74C3C)
        print("系統關閉")


if __name__ == "__main__":
    main()
