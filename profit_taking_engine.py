"""
ProfitTakingEngine — 獲利回收 + 重新入場 + 台股波段防守引擎

哲學:
  LongTermEngine SELL = 棄守 (基本面壞了)
  ProfitTaking   SELL = 獲利回收 (過熱先分批減碼，或跌破進場後追蹤止損出清，等回調買回)

支援美股與台股 (*.TW / *.TWO)：
  - 台股盤中支援依已開盤時間比例推算預估全日量，避免誤觸量價背離
  - ATR 移動停利改以「進場日後最高價」計算，並依獲利幅度動態縮緊倍數
  - 兩段式提醒：過熱分批減碼 (PT_TRIM_NOTIFY_MIN=4) / 明確獲利了結 (ATR停利+達標 或 >=PT_SELL_NOTIFY_MIN)
  - 台股專屬防守停損提醒 (PT_TW_STOP_LOSS_PCT=0.08 或跌破均線雙防線)
"""

import os
from datetime import datetime
from typing import Optional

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


def _is_tw_trading_hours(now_tw: Optional[pd.Timestamp] = None) -> bool:
    ts = now_tw or pd.Timestamp.now(tz="Asia/Taipei")
    if ts.weekday() >= 5:
        return False
    mins = ts.hour * 60 + ts.minute
    return (9 * 60) <= mins < (13 * 60 + 30)


def _tw_intraday_volume_scale(now_tw: Optional[pd.Timestamp] = None) -> Optional[float]:
    """
    Return volume projection multiplier (270 / elapsed_minutes) during TW intraday (09:00-13:30).
    Returns None before 09:15 (too noisy) or outside regular TW trading hours.
    """
    ts = now_tw or pd.Timestamp.now(tz="Asia/Taipei")
    if ts.weekday() >= 5:
        return None
    mins = ts.hour * 60 + ts.minute
    open_mins = 9 * 60
    close_mins = 13 * 60 + 30
    if mins < open_mins + 15 or mins >= close_mins:
        return None
    elapsed = mins - open_mins
    return 270.0 / float(elapsed)


class ProfitTakingEngine(BaseEngine):
    default_discord_color = 0xF39C12

    def __init__(self, watchlist):
        super().__init__(watchlist)
        self.positions_store = get_store()

        self.atr_trail_mult = float(os.getenv("PT_ATR_TRAIL_MULT", 2.0))
        self.rsi_overbought = int(os.getenv("PT_RSI_OVERBOUGHT", 75))
        self.ma_deviation_pct = float(os.getenv("PT_MA_DEVIATION_PCT", 0.15))
        self.profit_target_pct = float(os.getenv("PT_PROFIT_TARGET_PCT", 0.30))
        self.tw_profit_trim_pct = float(os.getenv("PT_TW_PROFIT_TRIM_PCT", 0.15))
        self.tw_profit_target_pct = float(os.getenv("PT_TW_PROFIT_TARGET_PCT", 0.25))
        self.tw_stop_loss_pct = float(os.getenv("PT_TW_STOP_LOSS_PCT", 0.08))
        self.trim_notify_min = int(os.getenv("PT_TRIM_NOTIFY_MIN", 4))
        self.sell_notify_min = int(os.getenv("PT_SELL_NOTIFY_MIN", 6))
        self.reentry_notify_min = int(os.getenv("PT_REENTRY_NOTIFY_MIN", 3))

    _calc_rsi = staticmethod(calc_rsi)
    _calc_atr = staticmethod(calc_atr)
    _calc_bollinger = staticmethod(calc_bollinger)

    @staticmethod
    def _slice_since_entry(
        series: pd.Series, entry_date: Optional[str], fallback: bool = True
    ) -> pd.Series:
        if not entry_date:
            return series.tail(20) if fallback else series.iloc[0:0]
        try:
            entry_ts = pd.Timestamp(entry_date).normalize()
            idx = series.index
            if idx.tz is not None:
                idx_naive = idx.tz_localize(None).normalize()
            else:
                idx_naive = idx.normalize()
            sliced = series[idx_naive >= entry_ts]
            if not sliced.empty or not fallback:
                return sliced
            return series.tail(20)
        except Exception:
            return series.tail(20) if fallback else series.iloc[0:0]

    def _had_ma_support(
        self,
        close: pd.Series,
        ma: pd.Series,
        entry_price: float,
        entry_date: Optional[str] = None,
    ) -> bool:
        """進場價或持有期間曾站上均線才算有效跌破，避免低位階抄底誤觸。"""
        last_ma = ma.iloc[-1]
        if not pd.isna(last_ma) and entry_price >= float(last_ma):
            return True
        if entry_date:
            since_close = self._slice_since_entry(close, entry_date, fallback=False)
            if since_close.empty:
                return False
            since_ma = ma.reindex(since_close.index)
            valid = (~since_ma.isna()) & (since_close >= since_ma)
            return bool(valid.any())
        valid = (~ma.tail(20).isna()) & (close.tail(20) >= ma.tail(20))
        return bool(valid.any())

    def _effective_atr_mult(self, unrealized_pct: float) -> float:
        """Tighten trailing stop for big winners, keep slightly wider room early on."""
        if unrealized_pct >= 0.25:
            return min(self.atr_trail_mult, 1.5)
        if unrealized_pct < 0.10:
            return max(self.atr_trail_mult, 2.2)
        return self.atr_trail_mult

    def evaluate_profit_take(
        self,
        ohlcv,
        entry_price,
        entry_date: Optional[str] = None,
        symbol: Optional[str] = None,
        is_intraday_tw: bool = False,
        now_tw: Optional[pd.Timestamp] = None,
    ):
        """
        評估是否該獲利了結／分批減碼。只對已獲利部位。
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

        # 1. 動態停利 ATR (3 分) — 以進場後最高價計算，並依獲利縮緊倍數
        atr = self._calc_atr(high, low, close)
        if not pd.isna(atr.iloc[-1]):
            since_high = self._slice_since_entry(high, entry_date)
            since_close = self._slice_since_entry(close, entry_date)
            trailing_high = max(float(since_high.max()), float(since_close.max()))
            eff_mult = self._effective_atr_mult(unrealized_pct)
            stop = trailing_high - eff_mult * float(atr.iloc[-1])
            if trailing_high > entry_price and price < stop:
                signals.append(
                    ("ATR停利", 3, f"止損={stop:.2f},高={trailing_high:.2f}({eff_mult:.1f}x)")
                )

        # 2. RSI 過熱 (2 分)
        rsi = self._calc_rsi(close)
        last_rsi = float(rsi.iloc[-1])
        if not pd.isna(last_rsi) and last_rsi > self.rsi_overbought:
            signals.append(("RSI過熱", 2, f"RSI={last_rsi:.1f}"))

        # 3. 量價背離 (2 分): 價格創 20 日高但預估全日量萎縮 (< 0.7x 均量)
        if len(close) >= 20:
            is_price_high = price >= float(close.tail(20).max())
            avg_vol = float(volume.iloc[:-1].tail(20).mean()) if len(volume) > 20 else float(volume.rolling(20).mean().iloc[-1])
            cur_vol = float(volume.iloc[-1])
            proj_vol = cur_vol
            skip_vol = False
            if is_intraday_tw:
                scale = _tw_intraday_volume_scale(now_tw)
                if scale is None:
                    skip_vol = True
                else:
                    proj_vol = cur_vol * scale
            if not skip_vol and is_price_high and avg_vol > 0 and proj_vol < avg_vol * 0.7:
                signals.append(("量價背離", 2, f"新高但量={proj_vol/avg_vol:.1f}x均量"))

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

        # 6. 漲幅達標 (台股 15%/25% 階梯；美股 20%/30%)
        tw_mode = is_tw_symbol(symbol) if symbol else False
        trim_pct = self.tw_profit_trim_pct if tw_mode else min(0.20, self.profit_target_pct)
        full_pct = self.tw_profit_target_pct if tw_mode else self.profit_target_pct
        if unrealized_pct >= full_pct:
            signals.append(
                ("漲幅達標", 2, f"+{unrealized_pct*100:.1f}%(目標{full_pct*100:.0f}%)")
            )
        elif unrealized_pct >= trim_pct:
            signals.append(
                ("波段達標", 1, f"+{unrealized_pct*100:.1f}%(減碼線{trim_pct*100:.0f}%)")
            )

        return signals

    def evaluate_tw_defense(
        self, ohlcv, entry_price: float, entry_date: Optional[str] = None
    ):
        """
        台股持倉防守線評估（補上無 LongTermEngine 監控的跌破風險提醒）。
        低位階抄底且尚在均線下方者，僅在觸及停損線時提醒；由均線上方跌破才計入均線破位。
        回傳 [(signal_name, weight, detail)]
        """
        close = ohlcv["close"]
        price = float(close.iloc[-1])
        signals = []
        if entry_price <= 0:
            return signals

        unrealized_pct = (price - entry_price) / entry_price
        if unrealized_pct <= -self.tw_stop_loss_pct:
            signals.append(
                ("觸及停損線", 3, f"{unrealized_pct*100:.1f}%(停損-{self.tw_stop_loss_pct*100:.0f}%)")
            )

        ma50 = close.rolling(50).mean()
        if (
            len(close) >= 2
            and not pd.isna(ma50.iloc[-1])
            and not pd.isna(ma50.iloc[-2])
            and price < float(ma50.iloc[-1])
            and float(close.iloc[-2]) < float(ma50.iloc[-2])
            and self._had_ma_support(close, ma50, entry_price, entry_date)
        ):
            signals.append(("連2日跌破MA50", 2, f"MA50={float(ma50.iloc[-1]):.2f}"))

        ma250 = close.rolling(250).mean()
        if (
            not pd.isna(ma250.iloc[-1])
            and price < float(ma250.iloc[-1])
            and self._had_ma_support(close, ma250, entry_price, entry_date)
        ):
            signals.append(("跌破年線", 2, f"MA250={float(ma250.iloc[-1]):.2f}"))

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

    def _classify_profit_take_level(self, sigs, score: int) -> Optional[str]:
        has_atr_stop = any(n == "ATR停利" for n, _, _ in sigs)
        if score >= self.sell_notify_min or (has_atr_stop and score >= self.trim_notify_min):
            return "FULL_EXIT"
        if score >= self.trim_notify_min:
            return "TRIM"
        return None

    def run_profit_scan(
        self,
        market_filter: str = None,
        use_realtime_tw: bool = False,
        quiet_if_empty: bool = False,
    ):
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
        trim_profit_alerts = []
        defense_alerts = []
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
                tw_sym = is_tw_symbol(symbol)
                intraday_tw = bool(tw_sym and use_realtime_tw and _is_tw_trading_hours())
                ohlcv = self._load_ohlcv(
                    symbol, auto_fetch=True, use_realtime_tw=use_realtime_tw
                )
                if ohlcv is None:
                    logger.warning(f"{symbol} 持倉但快取取不到,跳過")
                    continue
                price = float(ohlcv["close"].iloc[-1])
                entry_price = positions[symbol].get("entry_price")
                entry_date = positions[symbol].get("entry_date")
                shares = positions[symbol].get("shares")
                if not entry_price or entry_price <= 0:
                    logger.warning(f"{symbol} 持倉缺 entry_price,跳過")
                    continue

                sigs = self.evaluate_profit_take(
                    ohlcv,
                    entry_price,
                    entry_date=entry_date,
                    symbol=symbol,
                    is_intraday_tw=intraday_tw,
                )
                score = sum(w for _, w, _ in sigs)
                level = self._classify_profit_take_level(sigs, score)
                item = {
                    "symbol": symbol,
                    "price": price,
                    "entry": entry_price,
                    "shares": shares,
                    "score": score,
                    "pnl_pct": (price - entry_price) / entry_price,
                    "signals": sigs,
                }
                if level == "FULL_EXIT":
                    take_profit_alerts.append(item)
                elif level == "TRIM":
                    trim_profit_alerts.append(item)

                cur = _currency_prefix(symbol)
                logger.info(
                    f"{symbol:8s} | 持倉 {cur}{entry_price:.2f}→{cur}{price:.2f} "
                    f"({(price-entry_price)/entry_price*100:+.1f}%) | "
                    f"PT_SELL={score}({level or '-'}) | {[n for n, _, _ in sigs]}"
                )

                # 台股防守線檢查（停損 / 均線破位）
                if tw_sym:
                    def_sigs = self.evaluate_tw_defense(
                        ohlcv, entry_price, entry_date=entry_date
                    )
                    def_score = sum(w for _, w, _ in def_sigs)
                    if def_score >= 3:
                        defense_alerts.append(
                            {
                                "symbol": symbol,
                                "price": price,
                                "entry": entry_price,
                                "shares": shares,
                                "score": def_score,
                                "pnl_pct": (price - entry_price) / entry_price,
                                "signals": def_sigs,
                            }
                        )
                        logger.info(
                            f"{symbol:8s} | 台股防守 DEFENSE={def_score} | {[n for n, _, _ in def_sigs]}"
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

        def _format_pos_lines(alerts, icon):
            alerts.sort(key=lambda x: x["score"], reverse=True)
            lines = []
            for a in alerts:
                cur = _currency_prefix(a["symbol"])
                details = " + ".join(f"{n}({d})" for n, _, d in a["signals"])
                shares_str = ""
                if a.get("shares"):
                    pnl_amt = (a["price"] - a["entry"]) * float(a["shares"])
                    shares_str = f" | {float(a['shares']):g}股 損益 {cur}{pnl_amt:+,.2f}"
                lines.append(
                    f"{icon} **{a['symbol']}** Score:{a['score']} | "
                    f"{cur}{a['entry']:.2f}→{cur}{a['price']:.2f} ({a['pnl_pct']*100:+.1f}%){shares_str}\n"
                    f"  _{details}_"
                )
            return "\n".join(lines)

        sections = []
        if take_profit_alerts:
            sections.append(f"**💰 明確獲利了結**\n{_format_pos_lines(take_profit_alerts, '💰')}")
        if trim_profit_alerts:
            sections.append(f"**🔥 過熱分批減碼**\n{_format_pos_lines(trim_profit_alerts, '🔥')}")
        if defense_alerts:
            sections.append(f"**🛡️ 防守停損提醒**\n{_format_pos_lines(defense_alerts, '🛡️')}")
        if add_position_alerts:
            sections.append(f"**➕ 加倉機會**\n{_format_pos_lines(add_position_alerts, '➕')}")
        if reentry_alerts:
            reentry_alerts.sort(key=lambda x: x["score"], reverse=True)
            r_lines = []
            for a in reentry_alerts:
                cur = _currency_prefix(a["symbol"])
                details = " + ".join(f"{n}({d})" for n, _, d in a["signals"])
                r_lines.append(
                    f"🔄 **{a['symbol']}** Score:{a['score']} | {cur}{a['price']:.2f}\n  _{details}_"
                )
            sections.append("**🔄 重新入場觀察**\n" + "\n".join(r_lines))

        has_any = bool(sections)
        if has_any or not quiet_if_empty:
            today_str = pd.Timestamp.now(tz="Asia/Taipei").strftime("%Y-%m-%d")
            title = f"{prefix} 📊 每日策略日報 ({today_str})"
            if has_any:
                body = "\n\n".join(sections)
                if defense_alerts:
                    color = 0xE74C3C
                elif take_profit_alerts:
                    color = 0xE67E22
                elif trim_profit_alerts:
                    color = 0xF39C12
                elif add_position_alerts:
                    color = 0x3498DB
                else:
                    color = 0x2ECC71
            else:
                body = (
                    f"今日掃描 {len(held_symbols)} 檔持倉、{len(reentry_symbols)} 檔觀察名單，"
                    "目前無觸發策略信號。"
                )
                color = 0x95A5A6
            self.send_discord(title, body, color=color)
        logger.info("========== 掃描結束 ==========")


if __name__ == "__main__":
    raw = os.getenv("LT_WATCHLIST") or os.getenv("TIMING_WATCHLIST", "")
    test_list = [s.strip() for s in raw.split(",") if s.strip()]
    if not test_list:
        print("請在 .env 設定 TIMING_WATCHLIST")
    else:
        engine = ProfitTakingEngine(test_list)
        engine.run_profit_scan()
