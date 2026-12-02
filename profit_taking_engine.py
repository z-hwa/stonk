"""
ProfitTakingEngine — 獲利回收 + 重新入場引擎

哲學:
  LongTermEngine SELL = 棄守 (基本面壞了)
  ProfitTaking   SELL = 獲利回收 (股票沒問題，只是過熱，等回調買回)

獲利回收只對「已獲利」的持倉評估。支援美股與台股 (*.TW / *.TWO)。
"""

import os
from datetime import datetime

import pandas as pd
from tqdm import tqdm

from core.base_engine import BaseEngine
from core.indicators import calc_atr, calc_bollinger, calc_rsi
from core.logging_utils import ensure_daily_file_handler, get_module_logger
from data_manager import _download_batch, _save_symbol_data
from positions_store import get_store

logger = get_module_logger("profit_taking")


def _ensure_file_handler():
    ensure_daily_file_handler(logger, "profit_take")


def is_tw_symbol(symbol: str) -> bool:
    return str(symbol).upper().endswith((".TW", ".TWO"))


def _currency_prefix(symbol: str) -> str:
    return "NT$" if is_tw_symbol(symbol) else "$"


class ProfitTakingEngine(BaseEngine):
    default_discord_color = 0xF39C12

    def __init__(self, watchlist):
        super().__init__(watchlist)
        self.positions_store = get_store()

        self.atr_trail_mult = float(os.getenv("PT_ATR_TRAIL_MULT", 2.0))
        self.rsi_overbought = int(os.getenv("PT_RSI_OVERBOUGHT", 75))
        self.ma_deviation_pct = float(os.getenv("PT_MA_DEVIATION_PCT", 0.15))
        self.profit_target_pct = float(os.getenv("PT_PROFIT_TARGET_PCT", 0.30))
        self.sell_notify_min = int(os.getenv("PT_SELL_NOTIFY_MIN", 4))
        self.reentry_notify_min = int(os.getenv("PT_REENTRY_NOTIFY_MIN", 3))

    _calc_rsi = staticmethod(calc_rsi)
    _calc_atr = staticmethod(calc_atr)
    _calc_bollinger = staticmethod(calc_bollinger)

    def evaluate_profit_take(self, ohlcv, entry_price):
        """
        評估是否該獲利了結。只對已獲利部位。
        回傳 [(signal_name, weight, detail)]
        """
        close = ohlcv["close"]
        high = ohlcv["high"]
        low = ohlcv["low"]
        volume = ohlcv["volume"]
        price = float(close.iloc[-1])
        signals = []

        unrealized_pct = (price - entry_price) / entry_price
        if unrealized_pct <= 0:
            return signals

        # 1. 動態停利 ATR (3 分)
        atr = self._calc_atr(high, low, close)
        if not pd.isna(atr.iloc[-1]):
            recent_high = float(close.tail(20).max())
            stop = recent_high - self.atr_trail_mult * float(atr.iloc[-1])
            if price < stop:
                signals.append(("ATR停利", 3, f"止損={stop:.2f},高={recent_high:.2f}"))

        # 2. RSI 過熱 (2 分)
        rsi = self._calc_rsi(close)
        last_rsi = float(rsi.iloc[-1])
        if not pd.isna(last_rsi) and last_rsi > self.rsi_overbought:
            signals.append(("RSI過熱", 2, f"RSI={last_rsi:.1f}"))

        # 3. 量價背離 (2 分): 價格創新高但量萎縮
        if len(close) >= 20:
            is_price_high = price >= float(close.tail(20).max())
            avg_vol = float(volume.rolling(20).mean().iloc[-1])
            cur_vol = float(volume.iloc[-1])
            if is_price_high and avg_vol > 0 and cur_vol < avg_vol * 0.7:
                signals.append(("量價背離", 2, f"新高但量={cur_vol/avg_vol:.1f}x均量"))

        # 4. 均線乖離過大 (2 分)
        ma50 = close.rolling(50).mean()
        if not pd.isna(ma50.iloc[-1]):
            deviation = (price - float(ma50.iloc[-1])) / float(ma50.iloc[-1])
            if deviation >= self.ma_deviation_pct:
                signals.append(("均線乖離", 2, f"偏離MA50 {deviation*100:+.1f}%"))

        # 5. 布林帶上軌突破後回落 (1 分)
        bb_upper, _, _ = self._calc_bollinger(close)
        if len(close) >= 2 and not pd.isna(bb_upper.iloc[-1]) and not pd.isna(bb_upper.iloc[-2]):
            prev_above = float(close.iloc[-2]) > float(bb_upper.iloc[-2])
            now_below = price <= float(bb_upper.iloc[-1])
            if prev_above and now_below:
                signals.append(("BB上軌回落", 1, f"BB上軌={float(bb_upper.iloc[-1]):.2f}"))

        # 6. 漲幅達標 (1 分)
        if unrealized_pct >= self.profit_target_pct:
            signals.append(
                ("漲幅達標", 1, f"+{unrealized_pct*100:.1f}%(目標{self.profit_target_pct*100:.0f}%)")
            )

        return signals

    def evaluate_reentry(self, ohlcv):
        """
        評估是否該重新入場 (獲利了結後等待的標的)。
        回傳 [(signal_name, weight, detail)]
        """
        close = ohlcv["close"]
        volume = ohlcv["volume"]
        price = float(close.iloc[-1])
        signals = []

        # 1. 回踩 MA50 支撐 (2 分)
        ma50 = close.rolling(50).mean()
        if not pd.isna(ma50.iloc[-1]):
            ma50_v = float(ma50.iloc[-1])
            if ma50_v * 0.98 <= price <= ma50_v * 1.02:
                signals.append(("MA50支撐", 2, f"MA50={ma50_v:.2f}"))

        # 2. RSI 冷卻 (2 分)
        rsi = self._calc_rsi(close)
        last_rsi = float(rsi.iloc[-1])
        if not pd.isna(last_rsi) and 40 <= last_rsi <= 55:
            signals.append(("RSI冷卻", 2, f"RSI={last_rsi:.1f}"))

        # 3. 布林帶中軌回踩 (1 分)
        _, bb_mid, _ = self._calc_bollinger(close)
        if not pd.isna(bb_mid.iloc[-1]):
            bb_mid_v = float(bb_mid.iloc[-1])
            if bb_mid_v * 0.98 <= price <= bb_mid_v * 1.02:
                signals.append(("BB中軌回踩", 1, f"中軌={bb_mid_v:.2f}"))

        # 4. 量縮企穩 (1 分): 連續 3 天跌幅收窄 + 量 < 均量
        if len(close) >= 20:
            daily_ret = close.pct_change()
            last3 = daily_ret.iloc[-3:].abs()
            narrowing = float(last3.iloc[-1]) < float(last3.iloc[-2]) < float(last3.iloc[-3])
            avg_vol = float(volume.rolling(20).mean().iloc[-1])
            low_vol = float(volume.iloc[-1]) < avg_vol if avg_vol > 0 else False
            if narrowing and low_vol:
                signals.append(("量縮企穩", 1, "波幅收窄+量縮"))

        # 5. 長期趨勢仍在 (2 分)
        ma250 = close.rolling(250).mean()
        if not pd.isna(ma50.iloc[-1]) and not pd.isna(ma250.iloc[-1]):
            if price > float(ma250.iloc[-1]) and float(ma50.iloc[-1]) > float(ma250.iloc[-1]):
                signals.append(("長期多頭", 2, "MA50>MA250"))

        return signals

    @staticmethod
    def _fetch_tw_intraday_bar(symbol: str):
        """Fetch live TWSE MIS quote and return a single-row OHLCV dict or None."""
        try:
            from tw_stock.fetcher import TwDataFetcher

            code = symbol.split(".")[0]
            quotes = TwDataFetcher().fetch_realtime_quotes([code])
            q = quotes.get(code)
            if not q or not q.get("price"):
                return None
            price = float(q["price"])
            vol_lots = q.get("volume")
            return {
                "date": pd.Timestamp.now(tz="Asia/Taipei").normalize().tz_localize(None),
                "open": float(q.get("open") or price),
                "high": float(q.get("high") or price),
                "low": float(q.get("low") or price),
                "close": price,
                "volume": float(vol_lots * 1000.0) if vol_lots is not None else 0.0,
            }
        except Exception as exc:
            logger.warning(f"{symbol} MIS 即時報價抓取失敗: {exc}")
            return None

    def _load_ohlcv(self, symbol, auto_fetch=False, use_realtime_tw=False):
        file_path = os.path.join(self.cache_dir, f"{symbol}.parquet")
        if not os.path.exists(file_path) and auto_fetch:
            logger.info(f"{symbol} 缺快取,呼叫 yfinance 抓取 (period=2y)...")
            try:
                data = _download_batch([symbol], period="2y")
                df = data.get(symbol)
                if df is None:
                    logger.warning(f"{symbol} yfinance 回傳為空 (可能被限速或 ticker 無效)")
                elif df.empty:
                    logger.warning(f"{symbol} yfinance 回傳 DataFrame 為空")
                else:
                    _save_symbol_data(symbol, df, mode="write")
                    logger.info(f"{symbol} 抓取成功,{len(df)} 筆")
            except Exception as e:
                logger.error(f"{symbol} 自動抓取例外: {type(e).__name__}: {e}")
                return None

        df = self.get_local_data(symbol)
        if df is None or df.empty:
            return None

        if is_tw_symbol(symbol):
            tw_now = pd.Timestamp.now(tz="Asia/Taipei")
            tw_today = tw_now.normalize()
            tw_closed = tw_now.weekday() < 5 and (
                tw_now.hour > 13 or (tw_now.hour == 13 and tw_now.minute >= 35)
            )
            idx_norm = df.index.normalize()
            if df.index.tz is not None:
                cutoff = tw_today if tw_closed else tw_today - pd.Timedelta(days=1)
                df = df[idx_norm <= cutoff]
            else:
                cutoff = (tw_today if tw_closed else tw_today - pd.Timedelta(days=1)).tz_localize(None)
                df = df[idx_norm <= cutoff]

            if use_realtime_tw:
                bar = self._fetch_tw_intraday_bar(symbol)
                if bar is not None:
                    ohlcv = self._extract_ohlcv(df) if not df.empty else None
                    if ohlcv is not None:
                        last_idx = ohlcv["close"].index[-1]
                        last_date = pd.Timestamp(last_idx).tz_localize(None).normalize()
                        if last_date < bar["date"]:
                            row_idx = bar["date"]
                            for k in ("open", "high", "low", "close", "volume"):
                                s = ohlcv[k]
                                ohlcv[k] = pd.concat([s, pd.Series([bar[k]], index=[row_idx])])
                            return ohlcv
                        elif last_date == bar["date"]:
                            for k in ("open", "high", "low", "close", "volume"):
                                if bar[k] > 0 or k != "volume":
                                    ohlcv[k].iloc[-1] = bar[k]
                            return ohlcv
        else:
            # 美股：去掉今天尚未收盤的不完整 bar
            today = pd.Timestamp.now(tz="UTC").normalize()
            if df.index.tz is not None:
                df = df[df.index.normalize() < today]
            else:
                df = df[df.index.normalize() < today.tz_localize(None)]

        if df.empty:
            return None
        return self._extract_ohlcv(df)

    @staticmethod
    def _matches_market(symbol: str, market_filter: str = None) -> bool:
        if not market_filter:
            return True
        if market_filter == "tw":
            return is_tw_symbol(symbol)
        if market_filter == "us":
            return not is_tw_symbol(symbol)
        return True

    def run_profit_scan(self, market_filter: str = None, use_realtime_tw: bool = False, quiet_if_empty: bool = False):
        """獲利回收以 GCP 持倉為準,重新入場以 watchlist − 持倉 為準"""
        _ensure_file_handler()
        tag = "[TW]" if market_filter == "tw" else "[US]" if market_filter == "us" else ""
        print(f"[{datetime.now()}] 啟動獲利回收掃描 {tag}...")
        logger.info(f"========== 獲利回收掃描開始 {tag} ==========")

        positions = self.positions_store.load()
        held_symbols = sorted(
            s for s in positions.keys() if self._matches_market(s, market_filter)
        )
        reentry_symbols = sorted(
            s
            for s in (set(self.watchlist) - set(positions.keys()))
            if self._matches_market(s, market_filter)
        )

        take_profit_alerts = []
        add_position_alerts = []
        reentry_alerts = []

        pbar = tqdm(
            held_symbols,
            desc="獲利回收",
            unit="檔",
            bar_format="{l_bar}{bar}| {n_fmt}/{total_fmt} [{elapsed}<{remaining}]",
        )
        for symbol in pbar:
            pbar.set_postfix_str(symbol)
            try:
                ohlcv = self._load_ohlcv(
                    symbol, auto_fetch=True, use_realtime_tw=use_realtime_tw
                )
                if ohlcv is None:
                    logger.warning(f"{symbol} 持倉但快取取不到,跳過")
                    continue
                price = float(ohlcv["close"].iloc[-1])
                entry_price = positions[symbol].get("entry_price")
                shares = positions[symbol].get("shares")
                if not entry_price or entry_price <= 0:
                    logger.warning(f"{symbol} 持倉缺 entry_price,跳過")
                    continue

                sigs = self.evaluate_profit_take(ohlcv, entry_price)
                score = sum(w for _, w, _ in sigs)
                if score >= self.sell_notify_min:
                    take_profit_alerts.append(
                        {
                            "symbol": symbol,
                            "price": price,
                            "entry": entry_price,
                            "shares": shares,
                            "score": score,
                            "pnl_pct": (price - entry_price) / entry_price,
                            "signals": sigs,
                        }
                    )
                cur = _currency_prefix(symbol)
                logger.info(
                    f"{symbol:8s} | 持倉 {cur}{entry_price:.2f}→{cur}{price:.2f} "
                    f"({(price-entry_price)/entry_price*100:+.1f}%) | "
                    f"PT_SELL={score} | {[n for n, _, _ in sigs]}"
                )

                add_sigs = self.evaluate_reentry(ohlcv)
                add_score = sum(w for _, w, _ in add_sigs)
                if add_score >= self.reentry_notify_min:
                    add_position_alerts.append(
                        {
                            "symbol": symbol,
                            "price": price,
                            "entry": entry_price,
                            "shares": shares,
                            "score": add_score,
                            "pnl_pct": (price - entry_price) / entry_price,
                            "signals": add_sigs,
                        }
                    )
                logger.info(
                    f"{symbol:8s} | 加倉評估 ADD={add_score} | {[n for n, _, _ in add_sigs]}"
                )
            except Exception as e:
                logger.error(f"{symbol} 獲利回收評估出錯: {e}")
        pbar.close()

        pbar = tqdm(
            reentry_symbols,
            desc="重新入場",
            unit="檔",
            bar_format="{l_bar}{bar}| {n_fmt}/{total_fmt} [{elapsed}<{remaining}]",
        )
        for symbol in pbar:
            pbar.set_postfix_str(symbol)
            try:
                ohlcv = self._load_ohlcv(symbol, use_realtime_tw=use_realtime_tw)
                if ohlcv is None:
                    continue
                price = float(ohlcv["close"].iloc[-1])
                sigs = self.evaluate_reentry(ohlcv)
                score = sum(w for _, w, _ in sigs)
                if score >= self.reentry_notify_min:
                    reentry_alerts.append(
                        {
                            "symbol": symbol,
                            "price": price,
                            "score": score,
                            "signals": sigs,
                        }
                    )
                cur = _currency_prefix(symbol)
                logger.info(
                    f"{symbol:8s} | 未持倉 {cur}{price:.2f} | REENTRY={score} | {[n for n, _, _ in sigs]}"
                )
            except Exception as e:
                logger.error(f"{symbol} 重新入場評估出錯: {e}")
        pbar.close()

        prefix = f"[PROFIT]{tag}" if tag else "[PROFIT]"

        if take_profit_alerts:
            take_profit_alerts.sort(key=lambda x: x["score"], reverse=True)
            lines = []
            for a in take_profit_alerts:
                cur = _currency_prefix(a["symbol"])
                details = " + ".join(f"{n}({d})" for n, _, d in a["signals"])
                shares_str = ""
                if a.get("shares"):
                    pnl_amt = (a["price"] - a["entry"]) * float(a["shares"])
                    shares_str = f" | {float(a['shares']):g}股 損益 {cur}{pnl_amt:+,.2f}"
                lines.append(
                    f"💰 **{a['symbol']}** Score:{a['score']} | "
                    f"{cur}{a['entry']:.2f}→{cur}{a['price']:.2f} ({a['pnl_pct']*100:+.1f}%){shares_str}\n"
                    f"  _{details}_"
                )
            self.send_discord(f"{prefix} 💰 獲利回收提醒", "\n\n".join(lines), color=0xF39C12)

        if add_position_alerts:
            add_position_alerts.sort(key=lambda x: x["score"], reverse=True)
            lines = []
            for a in add_position_alerts:
                cur = _currency_prefix(a["symbol"])
                details = " + ".join(f"{n}({d})" for n, _, d in a["signals"])
                lines.append(
                    f"➕ **{a['symbol']}** Score:{a['score']} | "
                    f"持倉{cur}{a['entry']:.2f} 現價{cur}{a['price']:.2f} ({a['pnl_pct']*100:+.1f}%)\n  _{details}_"
                )
            self.send_discord(f"{prefix} ➕ 加倉機會提醒", "\n\n".join(lines), color=0x3498DB)

        if reentry_alerts:
            reentry_alerts.sort(key=lambda x: x["score"], reverse=True)
            lines = []
            for a in reentry_alerts:
                cur = _currency_prefix(a["symbol"])
                details = " + ".join(f"{n}({d})" for n, _, d in a["signals"])
                lines.append(f"🔄 **{a['symbol']}** Score:{a['score']} | {cur}{a['price']:.2f}\n  _{details}_")
            self.send_discord(f"{prefix} 🔄 重新入場提醒", "\n\n".join(lines), color=0x2ECC71)

        if not quiet_if_empty or take_profit_alerts or add_position_alerts or reentry_alerts:
            self.send_discord(f"{prefix} 獲利策略", "\n\n掃描完成")
        logger.info("========== 掃描結束 ==========")


if __name__ == "__main__":
    raw = os.getenv("LT_WATCHLIST") or os.getenv("TIMING_WATCHLIST", "")
    test_list = [s.strip() for s in raw.split(",") if s.strip()]
    if not test_list:
        print("請在 .env 設定 TIMING_WATCHLIST")
    else:
        engine = ProfitTakingEngine(test_list)
        engine.run_profit_scan()
