"""Multi-source real-time & fundamental data fetcher for Taiwan stocks (TWSE/TPEx/MIS/yfinance/FinMind/News)."""

import json
import logging
import os
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

from tw_stock.db import TwStockDB
from tw_stock.metrics import (
    calc_52w_percentile,
    calc_current_ratio_pct,
    calc_dio,
    calc_dso,
    calc_ocf_quality_pct,
)

logger = logging.getLogger("tw_stock.fetcher")

_DEFAULT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
}

_TWSE_INDUSTRY_MAP = {
    "01": "水泥工業", "02": "食品工業", "03": "塑膠工業", "04": "紡織纖維",
    "05": "電機機械", "06": "電器電纜", "08": "玻璃陶瓷", "09": "造紙工業",
    "10": "鋼鐵工業", "11": "橡膠工業", "12": "汽車工業", "14": "建材營造",
    "15": "航運業", "16": "觀光餐旅", "17": "金融保險業", "18": "貿易百貨",
    "20": "其他", "21": "化學工業", "22": "生技醫療業", "23": "油電燃氣業",
    "24": "半導體業", "25": "電腦及週邊設備業", "26": "光電業", "27": "通信網路業",
    "28": "電子零組件業", "29": "電子通路業", "30": "資訊服務業", "31": "其他電子業",
    "32": "文化創意業", "33": "農業科技業", "34": "電子商務", "35": "綠能環保",
    "36": "數位雲端", "37": "運動休閒", "38": "居家生活",
}


def _normalize_industry(raw: Any) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    if s.isdigit():
        return _TWSE_INDUSTRY_MAP.get(s.zfill(2), s)
    return s


def _http_get_text(url: str, timeout: int = 20, retries: int = 2) -> str:
    """HTTP GET returning text, using requests if available else urllib.request."""
    last_err: Optional[Exception] = None
    for attempt in range(retries + 1):
        try:
            try:
                import requests  # type: ignore

                resp = requests.get(url, headers=_DEFAULT_HEADERS, timeout=timeout)
                resp.raise_for_status()
                resp.encoding = resp.apparent_encoding or "utf-8"
                return resp.text
            except ImportError:
                req = urllib.request.Request(url, headers=_DEFAULT_HEADERS)
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    return resp.read().decode("utf-8", errors="replace")
        except Exception as exc:
            last_err = exc
            if attempt < retries:
                time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"HTTP GET failed for {url}: {last_err}")


def _http_get_json(url: str, timeout: int = 20) -> Any:
    return json.loads(_http_get_text(url, timeout=timeout))


def _parse_float(val: Any) -> Optional[float]:
    if val is None:
        return None
    if isinstance(val, (int, float)):
        if val != val:  # NaN
            return None
        return float(val)
    s = str(val).strip().replace(",", "").replace("%", "")
    if not s or s in ("-", "--", "N/A", "nan", "None", "null"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _first_present(row: Dict[str, Any], keys: Iterable[str]) -> Any:
    for k in keys:
        if k in row and row[k] not in (None, ""):
            return row[k]
    return None


def _roc_ym_to_iso(ym_raw: Any) -> Optional[str]:
    """Convert '11511' / '115/11' / '202611' / '2026-11' to 'YYYY-MM'."""
    if ym_raw is None:
        return None
    s = str(ym_raw).strip().replace("-", "").replace("/", "")
    if len(s) == 5 and s.isdigit():  # e.g. 11511 -> 2026-11
        year = int(s[:3]) + 1911
        month = int(s[3:5])
        return f"{year:04d}-{month:02d}"
    if len(s) == 6 and s.isdigit():  # e.g. 202611
        return f"{s[:4]}-{s[4:6]}"
    return None


def _roc_date_to_iso(date_raw: Any) -> Optional[str]:
    """Convert '1151130' / '115/11/30' / '20261130' / '2026-11-30' to 'YYYY-MM-DD'."""
    if date_raw is None:
        return None
    s = str(date_raw).strip().replace("-", "").replace("/", "")
    if len(s) == 7 and s.isdigit():
        year = int(s[:3]) + 1911
        return f"{year:04d}-{s[3:5]}-{s[5:7]}"
    if len(s) == 8 and s.isdigit():
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    return None


def _date_to_quarter_period(dt_obj: Any) -> Tuple[str, int, int]:
    """Convert pandas/datetime timestamp to ('YYYYQ#', year, quarter)."""
    ts = datetime.strptime(str(dt_obj)[:10], "%Y-%m-%d")
    q = (ts.month - 1) // 3 + 1
    return f"{ts.year}Q{q}", ts.year, q


class TwDataFetcher:
    """Fetches authoritative TWSE/TPEx/MIS/yfinance/FinMind data into ``TwStockDB``."""

    TWSE_COMPANIES_URL = "https://openapi.twse.com.tw/v1/opendata/t187ap03_L"
    TWSE_DAILY_URL = "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL"
    TWSE_PE_URL = "https://openapi.twse.com.tw/v1/exchangeReport/BWIBBU_ALL"
    TWSE_REV_URL = "https://openapi.twse.com.tw/v1/opendata/t187ap05_L"
    TWSE_ANN_URL = "https://openapi.twse.com.tw/v1/opendata/t187ap04_L"

    TPEX_COMPANIES_URL = "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O"
    TPEX_DAILY_URL = "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_quotes"
    TPEX_PE_URL = "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_peratio_analysis"
    TPEX_REV_URL = "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap05_O"

    MIS_QUOTE_URL = "https://mis.twse.com.tw/stock/api/getStockInfo.jsp?ex_ch={channels}&json=1&delay=0"
    FINMIND_URL = "https://api.finmindtrade.com/api/v4/data"

    def __init__(self, db: Optional[TwStockDB] = None):
        self.db = db or TwStockDB()
        self.finmind_token = os.getenv("FINMIND_TOKEN", "").strip()

    # ------------------------------------------------------------------
    # 1. Official TWSE & TPEx Market-wide OpenAPI Sync
    # ------------------------------------------------------------------

    def sync_market_directory(self) -> Dict[str, int]:
        """Sync listed (TWSE) and OTC (TPEx) company directory."""
        today_rows: List[Dict[str, Any]] = []
        counts = {"twse": 0, "tpex": 0}

        try:
            data = _http_get_json(self.TWSE_COMPANIES_URL)
            for item in data:
                code = str(_first_present(item, ["公司代號", "Code"]) or "").strip()
                if not code:
                    continue
                today_rows.append(
                    {
                        "code": code,
                        "name": str(_first_present(item, ["公司簡稱", "公司名稱", "Name"]) or code).strip(),
                        "market": "TWSE",
                        "industry": _normalize_industry(_first_present(item, ["產業別", "Industry"])),
                    }
                )
            counts["twse"] = len(today_rows)
        except Exception as exc:
            logger.warning("TWSE company directory fetch failed: %s", exc)

        tpex_rows: List[Dict[str, Any]] = []
        try:
            data = _http_get_json(self.TPEX_COMPANIES_URL)
            for item in data:
                code = str(_first_present(item, ["SecuritiesCompanyCode", "公司代號"]) or "").strip()
                if not code:
                    continue
                tpex_rows.append(
                    {
                        "code": code,
                        "name": str(_first_present(item, ["CompanyName", "公司簡稱", "公司名稱"]) or code).strip(),
                        "market": "TPEX",
                        "industry": _normalize_industry(_first_present(item, ["產業別", "Industry"])),
                    }
                )
            counts["tpex"] = len(tpex_rows)
        except Exception as exc:
            logger.warning("TPEx company directory fetch failed: %s", exc)

        if today_rows or tpex_rows:
            self.db.upsert_companies(today_rows + tpex_rows)
        return counts

    def sync_daily_valuations(self, target_codes: Optional[Iterable[str]] = None) -> int:
        """Sync daily closing price, volume, PE, PB, dividend yield from TWSE & TPEx OpenAPI."""
        target_set = {str(c).strip() for c in target_codes} if target_codes else None
        today_str = datetime.now().strftime("%Y-%m-%d")
        merged: Dict[str, Dict[str, Any]] = {}

        # TWSE quotes + valuation
        try:
            for item in _http_get_json(self.TWSE_DAILY_URL):
                code = str(item.get("Code") or "").strip()
                if not code or (target_set and code not in target_set):
                    continue
                merged[code] = {
                    "code": code,
                    "trade_date": today_str,
                    "close": _parse_float(item.get("ClosingPrice")),
                    "volume": _parse_float(item.get("TradeVolume")),
                    "source": "TWSE_OPENAPI",
                }
        except Exception as exc:
            logger.warning("TWSE STOCK_DAY_ALL fetch failed: %s", exc)

        try:
            for item in _http_get_json(self.TWSE_PE_URL):
                code = str(item.get("Code") or "").strip()
                if not code or (target_set and code not in target_set):
                    continue
                row = merged.setdefault(code, {"code": code, "trade_date": today_str, "source": "TWSE_OPENAPI"})
                row["pe"] = _parse_float(item.get("PEratio"))
                row["pb"] = _parse_float(item.get("PBratio"))
                row["dividend_yield"] = _parse_float(item.get("DividendYield"))
        except Exception as exc:
            logger.warning("TWSE BWIBBU_ALL fetch failed: %s", exc)

        # TPEx quotes + valuation
        try:
            for item in _http_get_json(self.TPEX_DAILY_URL):
                code = str(_first_present(item, ["SecuritiesCompanyCode", "Code"]) or "").strip()
                if not code or (target_set and code not in target_set):
                    continue
                tdate = _roc_date_to_iso(item.get("Date")) or today_str
                merged[code] = {
                    "code": code,
                    "trade_date": tdate,
                    "close": _parse_float(_first_present(item, ["Close", "ClosingPrice"])),
                    "volume": _parse_float(_first_present(item, ["TradingShares", "TradeVolume"])),
                    "source": "TPEX_OPENAPI",
                }
        except Exception as exc:
            logger.warning("TPEx quotes fetch failed: %s", exc)

        try:
            for item in _http_get_json(self.TPEX_PE_URL):
                code = str(_first_present(item, ["SecuritiesCompanyCode", "Code"]) or "").strip()
                if not code or (target_set and code not in target_set):
                    continue
                tdate = _roc_date_to_iso(item.get("Date")) or today_str
                row = merged.setdefault(code, {"code": code, "trade_date": tdate, "source": "TPEX_OPENAPI"})
                row["pe"] = _parse_float(_first_present(item, ["PriceEarningRatio", "PEratio"]))
                row["pb"] = _parse_float(_first_present(item, ["PriceBookRatio", "PBratio"]))
                row["dividend_yield"] = _parse_float(_first_present(item, ["YieldRatio", "DividendYield"]))
        except Exception as exc:
            logger.warning("TPEx PE ratio fetch failed: %s", exc)

        if not merged:
            return 0
        return self.db.upsert_daily_valuation(merged.values())

    def sync_monthly_revenues(self, target_codes: Optional[Iterable[str]] = None) -> int:
        """Sync official TWSE & TPEx latest monthly revenue reports."""
        target_set = {str(c).strip() for c in target_codes} if target_codes else None
        rows: List[Dict[str, Any]] = []

        for source_name, url in (("TWSE_OPENAPI", self.TWSE_REV_URL), ("TPEX_OPENAPI", self.TPEX_REV_URL)):
            try:
                data = _http_get_json(url)
                for item in data:
                    code = str(_first_present(item, ["公司代號", "SecuritiesCompanyCode", "Code"]) or "").strip()
                    if not code or (target_set and code not in target_set):
                        continue
                    ym = _roc_ym_to_iso(_first_present(item, ["資料年月", "Date"]))
                    if not ym:
                        continue
                    rows.append(
                        {
                            "code": code,
                            "ym": ym,
                            "revenue": _parse_float(_first_present(item, ["營業收入-當月營收", "當月營收"])),
                            "prev_month_rev": _parse_float(_first_present(item, ["營業收入-上月營收", "上月營收"])),
                            "last_year_rev": _parse_float(_first_present(item, ["營業收入-去年當月營收", "去年同月營收"])),
                            "mom_pct": _parse_float(_first_present(item, ["營業收入-上月比較增減(%)", "上月比較增減(%)"])),
                            "yoy_pct": _parse_float(_first_present(item, ["營業收入-去年同月增減(%)", "去年同月增減(%)"])),
                            "cum_revenue": _parse_float(_first_present(item, ["累計營業收入-當月累計營收", "當月累計營收"])),
                            "cum_yoy_pct": _parse_float(_first_present(item, ["累計營業收入-前期比較增減(%)", "前期比較增減(%)"])),
                            "source": source_name,
                        }
                    )
            except Exception as exc:
                logger.warning("%s monthly revenue fetch failed: %s", source_name, exc)

        if not rows:
            return 0
        return self.db.upsert_monthly_revenue(rows)

    def sync_twse_announcements(self, target_codes: Optional[Iterable[str]] = None) -> int:
        """Sync recent MOPS material announcements from TWSE OpenAPI."""
        target_set = {str(c).strip() for c in target_codes} if target_codes else None
        rows: List[Dict[str, Any]] = []
        try:
            for item in _http_get_json(self.TWSE_ANN_URL):
                code = str(_first_present(item, ["公司代號", "Code"]) or "").strip()
                if not code or (target_set and code not in target_set):
                    continue
                ann_date = _roc_date_to_iso(_first_present(item, ["發言日期", "Date"])) or datetime.now().strftime("%Y-%m-%d")
                title = str(_first_present(item, ["主旨", "Subject"]) or "").strip()
                if not title:
                    continue
                rows.append(
                    {
                        "code": code,
                        "announce_date": ann_date,
                        "title": title,
                        "summary": str(_first_present(item, ["說明", "Description"]) or "").strip()[:1000],
                        "source": "TWSE_MOPS",
                    }
                )
        except Exception as exc:
            logger.warning("TWSE announcements fetch failed: %s", exc)
            return 0
        return self.db.insert_announcements(rows)

    # ------------------------------------------------------------------
    # 2. Real-time MIS Quote
    # ------------------------------------------------------------------

    def fetch_realtime_quotes(self, codes: Iterable[str]) -> Dict[str, Dict[str, Any]]:
        """Query TWSE MIS API for live/latest quote of listed & OTC stocks."""
        code_list = [str(c).strip() for c in codes if str(c).strip()]
        if not code_list:
            return {}

        channels: List[str] = []
        for c in code_list:
            comp = self.db.get_company(c)
            if comp and comp.get("market") == "TPEX":
                channels.append(f"otc_{c}.tw")
            elif comp and comp.get("market") == "TWSE":
                channels.append(f"tse_{c}.tw")
            else:
                channels.append(f"tse_{c}.tw")
                channels.append(f"otc_{c}.tw")

        url = self.MIS_QUOTE_URL.format(channels=urllib.parse.quote("|".join(channels)))
        try:
            payload = _http_get_json(url, timeout=15)
        except Exception as exc:
            logger.warning("MIS real-time quote failed: %s", exc)
            return {}

        results: Dict[str, Dict[str, Any]] = {}
        for item in payload.get("msgArray", []):
            code = str(item.get("c") or "").strip()
            if not code:
                continue
            last_trade = _parse_float(item.get("z"))
            prev_close = _parse_float(item.get("y"))

            # When z == '-' (between ticks or limit-up/limit-down lock), derive from best bid/ask
            bid_prices = [
                v for v in (_parse_float(x) for x in str(item.get("b") or "").split("_"))
                if v is not None and v > 0
            ]
            ask_prices = [
                v for v in (_parse_float(x) for x in str(item.get("a") or "").split("_"))
                if v is not None and v > 0
            ]
            best_bid = bid_prices[0] if bid_prices else None
            best_ask = ask_prices[0] if ask_prices else None

            if last_trade is not None and last_trade > 0:
                price = last_trade
            elif best_bid is not None and best_ask is not None:
                price = round((best_bid + best_ask) / 2.0, 2)
            elif best_bid is not None:
                price = best_bid
            elif best_ask is not None:
                price = best_ask
            else:
                price = prev_close

            if price is None:
                continue
            results[code] = {
                "code": code,
                "name": item.get("n") or code,
                "price": price,
                "prev_close": prev_close,
                "open": _parse_float(item.get("o")),
                "high": _parse_float(item.get("h")),
                "low": _parse_float(item.get("l")),
                "volume": _parse_float(item.get("v")),
                "date": item.get("d"),
                "time": item.get("t"),
                "exchange": item.get("ex"),
                "source": "TWSE_MIS",
            }
        return results

    # ------------------------------------------------------------------
    # 3. yfinance Historical 5Y OHLCV + Statements + Cashflows
    # ------------------------------------------------------------------

    def sync_stock_yfinance(self, code: str) -> Dict[str, Any]:
        """
        Sync 5-year daily prices (52w range, percentile, 5Y avg PE), 5-year annual cashflow,
        and recent quarterly financial statements for ``code`` via yfinance.
        """
        import pandas as pd  # type: ignore
        import yfinance as yf  # type: ignore

        code = str(code).strip()
        comp = self.db.get_company(code)
        candidates = (
            [comp["yf_symbol"]]
            if comp and comp.get("yf_symbol")
            else [f"{code}.TW", f"{code}.TWO"]
        )

        ticker = None
        yf_sym = candidates[0]
        hist = pd.DataFrame()
        for sym in candidates:
            t = yf.Ticker(sym)
            h = t.history(period="5y", interval="1d", auto_adjust=True)
            if h is not None and not h.empty:
                ticker = t
                yf_sym = sym
                hist = h
                break

        if ticker is None or hist.empty:
            return {"code": code, "ok": False, "error": "no yfinance price data"}

        info: Dict[str, Any] = {}
        try:
            info = ticker.info or {}
        except Exception:
            info = {}

        if comp is None:
            market = "TPEX" if yf_sym.endswith(".TWO") else "TWSE"
            self.db.upsert_companies(
                [
                    {
                        "code": code,
                        "name": info.get("shortName") or info.get("longName") or code,
                        "market": market,
                        "yf_symbol": yf_sym,
                        "industry": info.get("industry") or "",
                    }
                ]
            )

        close_ser = hist["Close"].dropna()
        last_close = float(close_ser.iloc[-1])
        last_date = close_ser.index[-1].strftime("%Y-%m-%d")
        recent_1y = close_ser.tail(252)
        high_52w = float(recent_1y.max())
        low_52w = float(recent_1y.min())
        pct_52w = calc_52w_percentile(last_close, low_52w, high_52w)

        # --- Annual Cashflows (5Y OCF / CapEx / FCF / EPS) ---
        annual_rows: List[Dict[str, Any]] = []
        pe_samples: List[float] = []
        shares_outstanding = _parse_float(info.get("sharesOutstanding"))
        try:
            ann_cf = ticker.cashflow
            ann_inc = ticker.income_stmt
            ann_bs = ticker.balance_sheet

            def _find_series(df, keys):
                if df is None or df.empty:
                    return None
                for k in keys:
                    if k in df.index:
                        return df.loc[k].dropna()
                return None

            ocf_s = _find_series(
                ann_cf,
                ["Operating Cash Flow", "Cash Flow From Continuing Operating Activities"],
            )
            capex_s = _find_series(ann_cf, ["Capital Expenditure", "Purchase Of PPE"])
            fcf_s = _find_series(ann_cf, ["Free Cash Flow"])
            ni_s = _find_series(
                ann_inc, ["Net Income", "Net Income Common Stockholders"]
            )
            eps_s = _find_series(ann_inc, ["Diluted EPS", "Basic EPS"])
            shares_s = _find_series(ann_bs, ["Ordinary Shares Number", "Share Issued"])

            years_seen = set()
            for s in (ocf_s, fcf_s, ni_s, eps_s):
                if s is not None:
                    for dt_idx in s.index:
                        years_seen.add(int(str(dt_idx)[:4]))

            for yr in sorted(years_seen, reverse=True)[:5]:
                def _val_for_yr(ser):
                    if ser is None:
                        return None
                    for idx, val in ser.items():
                        if int(str(idx)[:4]) == yr:
                            return float(val)
                    return None

                ocf_v = _val_for_yr(ocf_s)
                capex_v = _val_for_yr(capex_s)
                fcf_v = _val_for_yr(fcf_s)
                if fcf_v is None and ocf_v is not None and capex_v is not None:
                    fcf_v = ocf_v - abs(capex_v)
                ni_v = _val_for_yr(ni_s)
                eps_v = _val_for_yr(eps_s)
                if eps_v is None and ni_v is not None:
                    yr_shares = _val_for_yr(shares_s) or shares_outstanding
                    if yr_shares and yr_shares > 0:
                        eps_v = round(ni_v / yr_shares, 2)

                avg_pe = None
                yr_prices = close_ser[close_ser.index.year == yr]
                if not yr_prices.empty and eps_v and eps_v > 0:
                    avg_pe = round(float(yr_prices.mean()) / eps_v, 2)
                    if 0 < avg_pe < 200:
                        pe_samples.append(avg_pe)

                annual_rows.append(
                    {
                        "code": code,
                        "year": yr,
                        "ocf": ocf_v,
                        "capex": capex_v,
                        "fcf": fcf_v,
                        "net_income": ni_v,
                        "eps": eps_v,
                        "avg_pe": avg_pe,
                        "source": "yfinance",
                    }
                )
        except Exception as exc:
            logger.warning("%s annual cashflow parse failed: %s", code, exc)

        if annual_rows:
            self.db.upsert_annual_cashflow(annual_rows)

        pe_5y_avg = round(sum(pe_samples) / len(pe_samples), 2) if pe_samples else None

        # Merge with existing TWSE/TPEx PE/PB/DY if already present for today, else fallback to info
        existing_val = self.db.get_latest_valuation(code) or {}
        pe = existing_val.get("pe") or _parse_float(info.get("trailingPE") or info.get("forwardPE"))
        pb = existing_val.get("pb") or _parse_float(info.get("priceToBook"))
        dy = existing_val.get("dividend_yield")
        if dy is None and info.get("dividendYield") is not None:
            raw_dy = _parse_float(info.get("dividendYield"))
            if raw_dy is not None:
                dy = round(raw_dy * 100.0, 2) if raw_dy < 1.0 else round(raw_dy, 2)

        self.db.upsert_daily_valuation(
            [
                {
                    "code": code,
                    "trade_date": last_date,
                    "close": last_close,
                    "volume": float(hist["Volume"].iloc[-1]) if "Volume" in hist else None,
                    "pe": pe,
                    "pb": pb,
                    "dividend_yield": dy,
                    "high_52w": high_52w,
                    "low_52w": low_52w,
                    "percentile_52w": pct_52w,
                    "pe_5y_avg": pe_5y_avg,
                    "source": "yfinance+openapi",
                }
            ]
        )

        # --- Quarterly Financials ---
        q_rows: List[Dict[str, Any]] = []
        try:
            q_inc = ticker.quarterly_income_stmt
            q_bs = ticker.quarterly_balance_sheet
            q_cf = ticker.quarterly_cashflow

            def _q_lookup(df, keys):
                if df is None or df.empty:
                    return {}
                for k in keys:
                    if k in df.index:
                        out = {}
                        for col_dt, val in df.loc[k].dropna().items():
                            period, fy, fq = _date_to_quarter_period(col_dt)
                            out[period] = (float(val), fy, fq)
                        return out
                return {}

            rev_m = _q_lookup(q_inc, ["Total Revenue", "Operating Revenue", "Revenue"])
            cogs_m = _q_lookup(q_inc, ["Cost Of Revenue", "Reconciled Cost Of Revenue"])
            gp_m = _q_lookup(q_inc, ["Gross Profit"])
            op_m = _q_lookup(q_inc, ["Operating Income", "Total Operating Income As Reported"])
            ni_m = _q_lookup(q_inc, ["Net Income", "Net Income Common Stockholders"])
            eps_m = _q_lookup(q_inc, ["Diluted EPS", "Basic EPS"])

            ocf_m = _q_lookup(
                q_cf, ["Operating Cash Flow", "Cash Flow From Continuing Operating Activities"]
            )
            capex_m = _q_lookup(q_cf, ["Capital Expenditure", "Purchase Of PPE"])
            fcf_m = _q_lookup(q_cf, ["Free Cash Flow"])

            ca_m = _q_lookup(q_bs, ["Current Assets", "Total Current Assets"])
            cl_m = _q_lookup(q_bs, ["Current Liabilities", "Total Current Liabilities"])
            ar_m = _q_lookup(q_bs, ["Accounts Receivable", "Receivables"])
            inv_m = _q_lookup(q_bs, ["Inventory"])
            ap_m = _q_lookup(q_bs, ["Accounts Payable", "Payables"])
            shares_m = _q_lookup(q_bs, ["Ordinary Shares Number", "Share Issued"])

            all_periods = sorted(
                set(rev_m) | set(ni_m) | set(ca_m) | set(ocf_m), reverse=True
            )[:8]

            for p in all_periods:
                def _gv(m):
                    return m[p][0] if p in m else None

                fy = int(p[:4])
                fq = int(p[-1])
                rev = _gv(rev_m)
                cogs = _gv(cogs_m)
                gp = _gv(gp_m)
                if gp is None and rev is not None and cogs is not None:
                    gp = rev - cogs
                ni = _gv(ni_m)
                q_eps = _gv(eps_m)
                if q_eps is None and ni is not None:
                    q_shares = _gv(shares_m) or shares_outstanding
                    if q_shares and q_shares > 0:
                        q_eps = round(ni / q_shares, 2)
                ocf = _gv(ocf_m)
                capex = _gv(capex_m)
                fcf = _gv(fcf_m)
                if fcf is None and ocf is not None and capex is not None:
                    fcf = ocf - abs(capex)
                ca = _gv(ca_m)
                cl = _gv(cl_m)
                ar = _gv(ar_m)
                inv = _gv(inv_m)

                q_rows.append(
                    {
                        "code": code,
                        "period": p,
                        "fiscal_year": fy,
                        "fiscal_quarter": fq,
                        "revenue": rev,
                        "cogs": cogs,
                        "gross_profit": gp,
                        "op_income": _gv(op_m),
                        "net_income": ni,
                        "eps": q_eps,
                        "ocf": ocf,
                        "capex": capex,
                        "fcf": fcf,
                        "current_assets": ca,
                        "current_liabilities": cl,
                        "current_ratio": calc_current_ratio_pct(ca, cl),
                        "receivables": ar,
                        "inventory": inv,
                        "payables": _gv(ap_m),
                        "dso": calc_dso(ar, rev),
                        "dio": calc_dio(inv, cogs),
                        "ocf_to_ni": calc_ocf_quality_pct(ocf, ni),
                        "source": "yfinance",
                    }
                )
        except Exception as exc:
            logger.warning("%s quarterly financials parse failed: %s", code, exc)

        if q_rows:
            self.db.upsert_quarterly_financials(q_rows)

        return {
            "code": code,
            "ok": True,
            "yf_symbol": yf_sym,
            "close": last_close,
            "percentile_52w": pct_52w,
            "pe_5y_avg": pe_5y_avg,
            "annual_years": len(annual_rows),
            "quarters": len(q_rows),
        }

    # ------------------------------------------------------------------
    # 4. News / Earnings Call Headlines (Google News RSS + MOPS)
    # ------------------------------------------------------------------

    def fetch_stock_news(self, code: str, limit: int = 8) -> List[Dict[str, str]]:
        """Fetch latest zh-TW financial news / conference call headlines via Google News RSS."""
        comp = self.db.get_company(code)
        name = comp["name"] if comp else ""
        query = urllib.parse.quote(f"{code} {name} 法說會 OR 財報 OR 營收".strip())
        url = f"https://news.google.com/rss/search?q={query}&hl=zh-TW&gl=TW&ceid=TW:zh-Hant"
        items: List[Dict[str, str]] = []
        try:
            xml_text = _http_get_text(url, timeout=15, retries=1)
            root = ET.fromstring(xml_text)
            for item in root.findall("./channel/item")[:limit]:
                items.append(
                    {
                        "title": (item.findtext("title") or "").strip(),
                        "pubDate": (item.findtext("pubDate") or "").strip(),
                        "link": (item.findtext("link") or "").strip(),
                    }
                )
        except Exception as exc:
            logger.warning("Google News RSS failed for %s: %s", code, exc)
        return items
