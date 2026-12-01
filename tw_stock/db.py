"""SQLite storage layer for Taiwan stock fundamentals, valuations, revenues, and supply chain."""

import json
import os
import sqlite3
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_TW_DB_PATH = os.path.join(_PROJECT_ROOT, "dataset", "tw_stocks.db")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class TwStockDB:
    """Manages ``dataset/tw_stocks.db`` with explicit schema and typed helpers."""

    def __init__(self, db_path: Optional[str] = None):
        self.db_path = db_path or DEFAULT_TW_DB_PATH
        os.makedirs(os.path.dirname(os.path.abspath(self.db_path)), exist_ok=True)
        self.init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS tw_companies (
                    code TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    market TEXT NOT NULL,
                    yf_symbol TEXT NOT NULL,
                    industry TEXT DEFAULT '',
                    sector_tag TEXT DEFAULT '',
                    is_financial INTEGER DEFAULT 0,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS tw_daily_valuation (
                    code TEXT NOT NULL,
                    trade_date TEXT NOT NULL,
                    close REAL,
                    volume REAL,
                    pe REAL,
                    pb REAL,
                    dividend_yield REAL,
                    high_52w REAL,
                    low_52w REAL,
                    percentile_52w REAL,
                    pe_5y_avg REAL,
                    source TEXT DEFAULT '',
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (code, trade_date)
                );

                CREATE TABLE IF NOT EXISTS tw_monthly_revenue (
                    code TEXT NOT NULL,
                    ym TEXT NOT NULL,
                    revenue REAL,
                    prev_month_rev REAL,
                    last_year_rev REAL,
                    mom_pct REAL,
                    yoy_pct REAL,
                    cum_revenue REAL,
                    cum_yoy_pct REAL,
                    source TEXT DEFAULT '',
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (code, ym)
                );

                CREATE TABLE IF NOT EXISTS tw_quarterly_financials (
                    code TEXT NOT NULL,
                    period TEXT NOT NULL,
                    fiscal_year INTEGER,
                    fiscal_quarter INTEGER,
                    revenue REAL,
                    cogs REAL,
                    gross_profit REAL,
                    op_income REAL,
                    net_income REAL,
                    eps REAL,
                    ocf REAL,
                    capex REAL,
                    fcf REAL,
                    current_assets REAL,
                    current_liabilities REAL,
                    current_ratio REAL,
                    receivables REAL,
                    inventory REAL,
                    payables REAL,
                    contract_liabilities REAL,
                    dso REAL,
                    dio REAL,
                    ocf_to_ni REAL,
                    source TEXT DEFAULT '',
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (code, period)
                );

                CREATE TABLE IF NOT EXISTS tw_annual_cashflow (
                    code TEXT NOT NULL,
                    year INTEGER NOT NULL,
                    ocf REAL,
                    capex REAL,
                    fcf REAL,
                    net_income REAL,
                    eps REAL,
                    avg_pe REAL,
                    source TEXT DEFAULT '',
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (code, year)
                );

                CREATE TABLE IF NOT EXISTS tw_supply_chain (
                    code TEXT PRIMARY KEY,
                    upstream_codes TEXT DEFAULT '[]',
                    downstream_codes TEXT DEFAULT '[]',
                    peer_codes TEXT DEFAULT '[]',
                    supply_chain_role TEXT DEFAULT '',
                    key_products TEXT DEFAULT '',
                    notes TEXT DEFAULT '',
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS tw_announcements (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    code TEXT NOT NULL,
                    announce_date TEXT NOT NULL,
                    title TEXT NOT NULL,
                    summary TEXT DEFAULT '',
                    source TEXT DEFAULT '',
                    updated_at TEXT NOT NULL,
                    UNIQUE (code, announce_date, title)
                );

                CREATE TABLE IF NOT EXISTS tw_analysis_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    industry_filter TEXT DEFAULT '',
                    stage1_json TEXT NOT NULL,
                    stage2_json TEXT DEFAULT '{}',
                    notes TEXT DEFAULT ''
                );

                CREATE INDEX IF NOT EXISTS idx_tw_val_date ON tw_daily_valuation(code, trade_date DESC);
                CREATE INDEX IF NOT EXISTS idx_tw_rev_ym ON tw_monthly_revenue(code, ym DESC);
                CREATE INDEX IF NOT EXISTS idx_tw_qtr_period ON tw_quarterly_financials(code, period DESC);
                CREATE INDEX IF NOT EXISTS idx_tw_ann_code ON tw_announcements(code, announce_date DESC);
                """
            )

    def upsert_companies(self, rows: Iterable[Dict[str, Any]]) -> int:
        now = _utc_now_iso()
        count = 0
        with self._connect() as conn:
            for row in rows:
                code = str(row["code"]).strip()
                market = str(row.get("market") or "TWSE").upper()
                yf_symbol = row.get("yf_symbol") or (
                    f"{code}.TWO" if market == "TPEX" else f"{code}.TW"
                )
                industry = row.get("industry") or ""
                is_fin = int(
                    row.get("is_financial")
                    if row.get("is_financial") is not None
                    else ("金融" in industry or "保險" in industry or "證券" in industry)
                )
                conn.execute(
                    """
                    INSERT INTO tw_companies
                        (code, name, market, yf_symbol, industry, sector_tag, is_financial, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(code) DO UPDATE SET
                        name = COALESCE(NULLIF(excluded.name, ''), tw_companies.name),
                        market = COALESCE(NULLIF(excluded.market, ''), tw_companies.market),
                        yf_symbol = COALESCE(NULLIF(excluded.yf_symbol, ''), tw_companies.yf_symbol),
                        industry = COALESCE(NULLIF(excluded.industry, ''), tw_companies.industry),
                        sector_tag = COALESCE(NULLIF(excluded.sector_tag, ''), tw_companies.sector_tag),
                        is_financial = CASE
                            WHEN excluded.industry != '' THEN excluded.is_financial
                            ELSE tw_companies.is_financial
                        END,
                        updated_at = excluded.updated_at
                    """,
                    (
                        code,
                        row.get("name") or code,
                        market,
                        yf_symbol,
                        industry,
                        row.get("sector_tag") or "",
                        is_fin,
                        now,
                    ),
                )
                count += 1
        return count

    def upsert_daily_valuation(self, rows: Iterable[Dict[str, Any]]) -> int:
        now = _utc_now_iso()
        count = 0
        with self._connect() as conn:
            for r in rows:
                conn.execute(
                    """
                    INSERT INTO tw_daily_valuation
                        (code, trade_date, close, volume, pe, pb, dividend_yield,
                         high_52w, low_52w, percentile_52w, pe_5y_avg, source, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(code, trade_date) DO UPDATE SET
                        close = COALESCE(excluded.close, tw_daily_valuation.close),
                        volume = COALESCE(excluded.volume, tw_daily_valuation.volume),
                        pe = COALESCE(excluded.pe, tw_daily_valuation.pe),
                        pb = COALESCE(excluded.pb, tw_daily_valuation.pb),
                        dividend_yield = COALESCE(excluded.dividend_yield, tw_daily_valuation.dividend_yield),
                        high_52w = COALESCE(excluded.high_52w, tw_daily_valuation.high_52w),
                        low_52w = COALESCE(excluded.low_52w, tw_daily_valuation.low_52w),
                        percentile_52w = COALESCE(excluded.percentile_52w, tw_daily_valuation.percentile_52w),
                        pe_5y_avg = COALESCE(excluded.pe_5y_avg, tw_daily_valuation.pe_5y_avg),
                        source = COALESCE(NULLIF(excluded.source, ''), tw_daily_valuation.source),
                        updated_at = excluded.updated_at
                    """,
                    (
                        str(r["code"]).strip(),
                        str(r["trade_date"]),
                        r.get("close"),
                        r.get("volume"),
                        r.get("pe"),
                        r.get("pb"),
                        r.get("dividend_yield"),
                        r.get("high_52w"),
                        r.get("low_52w"),
                        r.get("percentile_52w"),
                        r.get("pe_5y_avg"),
                        r.get("source") or "",
                        now,
                    ),
                )
                count += 1
        return count

    def upsert_monthly_revenue(self, rows: Iterable[Dict[str, Any]]) -> int:
        now = _utc_now_iso()
        count = 0
        with self._connect() as conn:
            for r in rows:
                conn.execute(
                    """
                    INSERT INTO tw_monthly_revenue
                        (code, ym, revenue, prev_month_rev, last_year_rev,
                         mom_pct, yoy_pct, cum_revenue, cum_yoy_pct, source, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(code, ym) DO UPDATE SET
                        revenue = COALESCE(excluded.revenue, tw_monthly_revenue.revenue),
                        prev_month_rev = COALESCE(excluded.prev_month_rev, tw_monthly_revenue.prev_month_rev),
                        last_year_rev = COALESCE(excluded.last_year_rev, tw_monthly_revenue.last_year_rev),
                        mom_pct = COALESCE(excluded.mom_pct, tw_monthly_revenue.mom_pct),
                        yoy_pct = COALESCE(excluded.yoy_pct, tw_monthly_revenue.yoy_pct),
                        cum_revenue = COALESCE(excluded.cum_revenue, tw_monthly_revenue.cum_revenue),
                        cum_yoy_pct = COALESCE(excluded.cum_yoy_pct, tw_monthly_revenue.cum_yoy_pct),
                        source = COALESCE(NULLIF(excluded.source, ''), tw_monthly_revenue.source),
                        updated_at = excluded.updated_at
                    """,
                    (
                        str(r["code"]).strip(),
                        str(r["ym"]),
                        r.get("revenue"),
                        r.get("prev_month_rev"),
                        r.get("last_year_rev"),
                        r.get("mom_pct"),
                        r.get("yoy_pct"),
                        r.get("cum_revenue"),
                        r.get("cum_yoy_pct"),
                        r.get("source") or "",
                        now,
                    ),
                )
                count += 1
        return count

    def upsert_quarterly_financials(self, rows: Iterable[Dict[str, Any]]) -> int:
        now = _utc_now_iso()
        count = 0
        with self._connect() as conn:
            for r in rows:
                conn.execute(
                    """
                    INSERT INTO tw_quarterly_financials
                        (code, period, fiscal_year, fiscal_quarter,
                         revenue, cogs, gross_profit, op_income, net_income, eps,
                         ocf, capex, fcf, current_assets, current_liabilities, current_ratio,
                         receivables, inventory, payables, contract_liabilities,
                         dso, dio, ocf_to_ni, source, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(code, period) DO UPDATE SET
                        fiscal_year = COALESCE(excluded.fiscal_year, tw_quarterly_financials.fiscal_year),
                        fiscal_quarter = COALESCE(excluded.fiscal_quarter, tw_quarterly_financials.fiscal_quarter),
                        revenue = COALESCE(excluded.revenue, tw_quarterly_financials.revenue),
                        cogs = COALESCE(excluded.cogs, tw_quarterly_financials.cogs),
                        gross_profit = COALESCE(excluded.gross_profit, tw_quarterly_financials.gross_profit),
                        op_income = COALESCE(excluded.op_income, tw_quarterly_financials.op_income),
                        net_income = COALESCE(excluded.net_income, tw_quarterly_financials.net_income),
                        eps = COALESCE(excluded.eps, tw_quarterly_financials.eps),
                        ocf = COALESCE(excluded.ocf, tw_quarterly_financials.ocf),
                        capex = COALESCE(excluded.capex, tw_quarterly_financials.capex),
                        fcf = COALESCE(excluded.fcf, tw_quarterly_financials.fcf),
                        current_assets = COALESCE(excluded.current_assets, tw_quarterly_financials.current_assets),
                        current_liabilities = COALESCE(excluded.current_liabilities, tw_quarterly_financials.current_liabilities),
                        current_ratio = COALESCE(excluded.current_ratio, tw_quarterly_financials.current_ratio),
                        receivables = COALESCE(excluded.receivables, tw_quarterly_financials.receivables),
                        inventory = COALESCE(excluded.inventory, tw_quarterly_financials.inventory),
                        payables = COALESCE(excluded.payables, tw_quarterly_financials.payables),
                        contract_liabilities = COALESCE(excluded.contract_liabilities, tw_quarterly_financials.contract_liabilities),
                        dso = COALESCE(excluded.dso, tw_quarterly_financials.dso),
                        dio = COALESCE(excluded.dio, tw_quarterly_financials.dio),
                        ocf_to_ni = COALESCE(excluded.ocf_to_ni, tw_quarterly_financials.ocf_to_ni),
                        source = COALESCE(NULLIF(excluded.source, ''), tw_quarterly_financials.source),
                        updated_at = excluded.updated_at
                    """,
                    (
                        str(r["code"]).strip(),
                        str(r["period"]),
                        r.get("fiscal_year"),
                        r.get("fiscal_quarter"),
                        r.get("revenue"),
                        r.get("cogs"),
                        r.get("gross_profit"),
                        r.get("op_income"),
                        r.get("net_income"),
                        r.get("eps"),
                        r.get("ocf"),
                        r.get("capex"),
                        r.get("fcf"),
                        r.get("current_assets"),
                        r.get("current_liabilities"),
                        r.get("current_ratio"),
                        r.get("receivables"),
                        r.get("inventory"),
                        r.get("payables"),
                        r.get("contract_liabilities"),
                        r.get("dso"),
                        r.get("dio"),
                        r.get("ocf_to_ni"),
                        r.get("source") or "",
                        now,
                    ),
                )
                count += 1
        return count

    def upsert_annual_cashflow(self, rows: Iterable[Dict[str, Any]]) -> int:
        now = _utc_now_iso()
        count = 0
        with self._connect() as conn:
            for r in rows:
                conn.execute(
                    """
                    INSERT INTO tw_annual_cashflow
                        (code, year, ocf, capex, fcf, net_income, eps, avg_pe, source, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(code, year) DO UPDATE SET
                        ocf = COALESCE(excluded.ocf, tw_annual_cashflow.ocf),
                        capex = COALESCE(excluded.capex, tw_annual_cashflow.capex),
                        fcf = COALESCE(excluded.fcf, tw_annual_cashflow.fcf),
                        net_income = COALESCE(excluded.net_income, tw_annual_cashflow.net_income),
                        eps = COALESCE(excluded.eps, tw_annual_cashflow.eps),
                        avg_pe = COALESCE(excluded.avg_pe, tw_annual_cashflow.avg_pe),
                        source = COALESCE(NULLIF(excluded.source, ''), tw_annual_cashflow.source),
                        updated_at = excluded.updated_at
                    """,
                    (
                        str(r["code"]).strip(),
                        int(r["year"]),
                        r.get("ocf"),
                        r.get("capex"),
                        r.get("fcf"),
                        r.get("net_income"),
                        r.get("eps"),
                        r.get("avg_pe"),
                        r.get("source") or "",
                        now,
                    ),
                )
                count += 1
        return count

    def upsert_supply_chain(self, rows: Iterable[Dict[str, Any]]) -> int:
        now = _utc_now_iso()
        count = 0
        with self._connect() as conn:
            for r in rows:
                conn.execute(
                    """
                    INSERT INTO tw_supply_chain
                        (code, upstream_codes, downstream_codes, peer_codes,
                         supply_chain_role, key_products, notes, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(code) DO UPDATE SET
                        upstream_codes = excluded.upstream_codes,
                        downstream_codes = excluded.downstream_codes,
                        peer_codes = excluded.peer_codes,
                        supply_chain_role = excluded.supply_chain_role,
                        key_products = excluded.key_products,
                        notes = excluded.notes,
                        updated_at = excluded.updated_at
                    """,
                    (
                        str(r["code"]).strip(),
                        json.dumps(r.get("upstream_codes") or [], ensure_ascii=False),
                        json.dumps(r.get("downstream_codes") or [], ensure_ascii=False),
                        json.dumps(r.get("peer_codes") or [], ensure_ascii=False),
                        r.get("supply_chain_role") or "",
                        r.get("key_products") or "",
                        r.get("notes") or "",
                        now,
                    ),
                )
                count += 1
        return count

    def insert_announcements(self, rows: Iterable[Dict[str, Any]]) -> int:
        now = _utc_now_iso()
        count = 0
        with self._connect() as conn:
            for r in rows:
                cur = conn.execute(
                    """
                    INSERT OR IGNORE INTO tw_announcements
                        (code, announce_date, title, summary, source, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(r["code"]).strip(),
                        str(r["announce_date"]),
                        str(r["title"]).strip(),
                        r.get("summary") or "",
                        r.get("source") or "",
                        now,
                    ),
                )
                count += cur.rowcount
        return count

    def save_snapshot(
        self, industry_filter: str, stage1: Any, stage2: Any = None, notes: str = ""
    ) -> int:
        now = _utc_now_iso()
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO tw_analysis_snapshots
                    (created_at, industry_filter, stage1_json, stage2_json, notes)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    now,
                    industry_filter or "",
                    json.dumps(stage1, ensure_ascii=False),
                    json.dumps(stage2 or {}, ensure_ascii=False),
                    notes,
                ),
            )
            return int(cur.lastrowid)

    # --- Query helpers ---

    def get_company(self, code: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM tw_companies WHERE code = ?", (str(code).strip(),)
            ).fetchone()
            return dict(row) if row else None

    def list_companies(
        self, industry_keyword: Optional[str] = None, exclude_financial: bool = False
    ) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM tw_companies WHERE 1=1"
        params: List[Any] = []
        if exclude_financial:
            sql += " AND is_financial = 0"
        if industry_keyword:
            sql += " AND (industry LIKE ? OR sector_tag LIKE ? OR name LIKE ?)"
            kw = f"%{industry_keyword.strip()}%"
            params.extend([kw, kw, kw])
        sql += " ORDER BY code ASC"
        with self._connect() as conn:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def get_latest_valuation(self, code: str) -> Optional[Dict[str, Any]]:
        """Return latest valuation, coalescing non-null 52w/5Y fields from recent rows."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM tw_daily_valuation
                WHERE code = ?
                ORDER BY trade_date DESC
                LIMIT 5
                """,
                (str(code).strip(),),
            ).fetchall()
            if not rows:
                return None
            merged = dict(rows[0])
            fill_fields = (
                "close",
                "volume",
                "pe",
                "pb",
                "dividend_yield",
                "high_52w",
                "low_52w",
                "percentile_52w",
                "pe_5y_avg",
            )
            for r in rows[1:]:
                rd = dict(r)
                for field in fill_fields:
                    if merged.get(field) is None and rd.get(field) is not None:
                        merged[field] = rd[field]
            return merged

    def get_monthly_revenues(self, code: str, limit: int = 12) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM tw_monthly_revenue
                WHERE code = ?
                ORDER BY ym DESC
                LIMIT ?
                """,
                (str(code).strip(), limit),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_quarterly_financials(self, code: str, limit: int = 8) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM tw_quarterly_financials
                WHERE code = ?
                ORDER BY period DESC
                LIMIT ?
                """,
                (str(code).strip(), limit),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_annual_cashflows(self, code: str, limit: int = 5) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM tw_annual_cashflow
                WHERE code = ?
                ORDER BY year DESC
                LIMIT ?
                """,
                (str(code).strip(), limit),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_supply_chain(self, code: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM tw_supply_chain WHERE code = ?", (str(code).strip(),)
            ).fetchone()
            if not row:
                return None
            d = dict(row)
            for k in ("upstream_codes", "downstream_codes", "peer_codes"):
                try:
                    d[k] = json.loads(d.get(k) or "[]")
                except json.JSONDecodeError:
                    d[k] = []
            return d

    def get_announcements(self, code: str, limit: int = 10) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM tw_announcements
                WHERE code = ?
                ORDER BY announce_date DESC, id DESC
                LIMIT ?
                """,
                (str(code).strip(), limit),
            ).fetchall()
            return [dict(r) for r in rows]
