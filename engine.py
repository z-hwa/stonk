from datetime import datetime

from tqdm import tqdm

from core.base_engine import BaseEngine
from core.indicators import calc_rsi
from core.logging_utils import ensure_daily_file_handler, get_module_logger

logger = get_module_logger("stock_engine")


def _ensure_file_handler(prefix="scan"):
    ensure_daily_file_handler(logger, prefix)


class StockEngine(BaseEngine):
    def run_daily_scan(self):
        """執行 RSI 掃描邏輯"""
        _ensure_file_handler("scan")
        print(f"[{datetime.now()}] 啟動 RSI 策略掃描...")
        logger.info("========== RSI 策略掃描開始 ==========")
        signals = []
        error_count = 0
        skip_count = 0

        pbar = tqdm(
            self.watchlist,
            desc="RSI 掃描",
            unit="檔",
            bar_format="{l_bar}{bar}| {n_fmt}/{total_fmt} [{elapsed}<{remaining}]",
        )

        for symbol in pbar:
            pbar.set_postfix_str(symbol)
            try:
                df = self.get_local_data(symbol)
                if df is None or df.empty:
                    skip_count += 1
                    logger.debug(f"{symbol}: 無本地資料，跳過")
                    continue

                close_ser = self._extract_close_series(df)
                rsi = calc_rsi(close_ser, period=14)

                last_rsi = float(rsi.iloc[-1])
                last_price = float(close_ser.iloc[-1])

                logger.info(
                    f"{symbol:6s} | 價格:{last_price:8.2f} | RSI:{last_rsi:5.1f} | "
                    f"{'SIGNAL' if last_rsi < 35 else '-'}"
                )

                if last_rsi < 35:
                    signals.append({"symbol": symbol, "rsi": last_rsi, "price": last_price})

            except Exception as e:
                error_count += 1
                logger.error(f"{symbol} 掃描出錯: {e}")
                pbar.write(f"❌ {symbol}: {str(e)[:60]}")
                continue

        pbar.close()

        total = len(self.watchlist)
        scanned = total - skip_count - error_count
        summary = (
            f"RSI 掃描完成: 共 {total} 檔, 有效 {scanned} 檔, "
            f"觸發 {len(signals)} 檔, 跳過 {skip_count} 檔, 錯誤 {error_count} 檔"
        )
        print(f"✅ {summary}")
        logger.info(summary)

        if signals:
            signals.sort(key=lambda x: x["rsi"])
            report_lines = [
                f"🔍 **{s['symbol']}** — RSI `{s['rsi']:.1f}` | ${s['price']:.2f}"
                for s in signals[:15]
            ]
            body = f"從 {scanned} 檔中觸發 {len(signals)} 檔\n\n" + "\n".join(report_lines)
            self.send_discord("📉 RSI 超賣報告", body, color=0xF1C40F)
            logger.info(f"信號清單: {[s['symbol'] for s in signals]}")
        else:
            self.send_discord("掃描完畢", f"掃描 {scanned} 檔，今日無符合訊號。", color=0x95A5A6)

        logger.info("========== 掃描結束 ==========")
