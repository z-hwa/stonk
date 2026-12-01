"""Deterministic financial metrics and two-stage screening calculations for TW stocks."""

from typing import Any, Dict, List, Optional


def calc_52w_percentile(
    price: Optional[float], low_52w: Optional[float], high_52w: Optional[float]
) -> Optional[float]:
    """Return current price position within 52-week range in percent (0-100)."""
    if price is None or low_52w is None or high_52w is None:
        return None
    if high_52w <= low_52w or price <= 0:
        return None
    pct = (price - low_52w) / (high_52w - low_52w) * 100.0
    return round(pct, 2)


def calc_current_ratio_pct(
    current_assets: Optional[float], current_liabilities: Optional[float]
) -> Optional[float]:
    """Return Current Ratio in percent (e.g. 185.0 means 185%)."""
    if current_assets is None or current_liabilities is None:
        return None
    if current_liabilities <= 0:
        return None
    return round((current_assets / current_liabilities) * 100.0, 2)


def calc_ocf_quality_pct(
    ocf: Optional[float], net_income: Optional[float]
) -> Optional[float]:
    """Return OCF / Net Income ratio in percent when Net Income > 0."""
    if ocf is None or net_income is None or net_income <= 0:
        return None
    return round((ocf / net_income) * 100.0, 2)


def calc_dso(
    receivables: Optional[float], revenue: Optional[float], days: int = 90
) -> Optional[float]:
    """Return Days Sales Outstanding for a quarterly period (default 90 days)."""
    if receivables is None or revenue is None or revenue <= 0:
        return None
    return round((receivables / revenue) * days, 2)


def calc_dio(
    inventory: Optional[float], cogs: Optional[float], days: int = 90
) -> Optional[float]:
    """Return Days Inventory Outstanding for a quarterly period (default 90 days)."""
    if inventory is None or cogs is None or cogs <= 0:
        return None
    return round((inventory / cogs) * days, 2)


def calc_ttm_eps(quarterly_rows: List[Dict[str, Any]]) -> Optional[float]:
    """Sum EPS across the latest 4 quarters (expects rows sorted newest-first)."""
    if len(quarterly_rows) < 4:
        return None
    recent4 = quarterly_rows[:4]
    eps_vals = [r["eps"] for r in recent4 if r.get("eps") is not None]
    if len(eps_vals) == 4:
        return round(sum(eps_vals), 2)
    return None


def check_5y_cashflow(annual_rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Evaluate 5-year operating cash flow & free cash flow consistency."""
    rows = annual_rows[:5]
    ocf_vals = [r["ocf"] for r in rows if r.get("ocf") is not None]
    fcf_vals = [r["fcf"] for r in rows if r.get("fcf") is not None]

    ocf_pos_years = sum(1 for v in ocf_vals if v > 0)
    fcf_pos_years = sum(1 for v in fcf_vals if v > 0)
    years_count = len(ocf_vals)

    all_ocf_positive = years_count >= 4 and ocf_pos_years == years_count
    fcf_healthy = len(fcf_vals) >= 3 and (
        fcf_pos_years >= max(3, len(fcf_vals) - 1) and sum(fcf_vals) > 0
    )

    return {
        "years_evaluated": years_count,
        "ocf_positive_years": ocf_pos_years,
        "fcf_positive_years": fcf_pos_years,
        "all_ocf_positive": all_ocf_positive,
        "fcf_healthy": fcf_healthy,
        "total_ocf": sum(ocf_vals) if ocf_vals else None,
        "total_fcf": sum(fcf_vals) if fcf_vals else None,
    }


def _find_yoy_quarter(quarterly_rows: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Find same quarter last year from newest-first quarterly list."""
    if len(quarterly_rows) < 2:
        return None
    latest = quarterly_rows[0]
    fy, fq = latest.get("fiscal_year"), latest.get("fiscal_quarter")
    if fy and fq:
        for r in quarterly_rows[1:]:
            if r.get("fiscal_year") == fy - 1 and r.get("fiscal_quarter") == fq:
                return r
        return None
    if len(quarterly_rows) >= 5:
        return quarterly_rows[4]
    return None


def evaluate_stage1_candidate(
    company: Dict[str, Any],
    valuation: Optional[Dict[str, Any]],
    annual_rows: List[Dict[str, Any]],
    quarterly_rows: List[Dict[str, Any]],
    monthly_revs: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Evaluate one Taiwan stock against the Stage 1 Quantitative Margin-of-Safety rules
    and Hard Elimination rules.
    """
    code = company["code"]
    name = company.get("name", code)
    is_fin = bool(company.get("is_financial", 0))

    val = valuation or {}
    price = val.get("close")
    pe = val.get("pe")
    pe_5y_avg = val.get("pe_5y_avg")
    dy = val.get("dividend_yield")
    pct_52w = val.get("percentile_52w")

    cf_summary = check_5y_cashflow(annual_rows)
    ttm_eps = calc_ttm_eps(quarterly_rows)
    if ttm_eps is None and price and pe and pe > 0:
        # TWSE/TPEx official PE uses trailing 4Q EPS; derive implied TTM EPS when yfinance omits Q4.
        ttm_eps = round(price / pe, 2)

    latest_q = quarterly_rows[0] if quarterly_rows else {}
    prev_q = quarterly_rows[1] if len(quarterly_rows) >= 2 else {}
    yoy_q = _find_yoy_quarter(quarterly_rows)

    latest_eps = latest_q.get("eps")
    eps_yoy_pct = None
    if latest_eps is not None and yoy_q and yoy_q.get("eps") not in (None, 0):
        eps_yoy_pct = round((latest_eps - yoy_q["eps"]) / abs(yoy_q["eps"]) * 100.0, 2)

    eps_qoq_pct = None
    if latest_eps is not None and prev_q.get("eps") not in (None, 0):
        eps_qoq_pct = round((latest_eps - prev_q["eps"]) / abs(prev_q["eps"]) * 100.0, 2)

    current_ratio = latest_q.get("current_ratio")
    if current_ratio is None:
        current_ratio = calc_current_ratio_pct(
            latest_q.get("current_assets"), latest_q.get("current_liabilities")
        )

    # Condition checks
    cond_cashflow = bool(cf_summary["all_ocf_positive"] and cf_summary["fcf_healthy"])
    low_pos = pct_52w is not None and pct_52w <= 30.0
    pe_discount = (
        pe is not None and pe > 0 and pe_5y_avg is not None and pe_5y_avg > 0 and pe < pe_5y_avg
    )
    cond_valuation = bool(low_pos or pe_discount)
    cond_eps = bool(
        ttm_eps is not None
        and ttm_eps > 0
        and (latest_eps is None or latest_eps > 0)
        and (eps_yoy_pct is None or eps_yoy_pct > -20.0)
    )
    cond_liquidity = True if is_fin else bool(current_ratio is not None and current_ratio > 150.0)

    # Hard elimination rules
    eliminations: List[str] = []
    if not is_fin:
        if current_ratio is None:
            eliminations.append("缺少最新季流動比率")
        elif current_ratio <= 150.0:
            eliminations.append(f"流動比率 {current_ratio:.1f}% ≤ 150%")

    if latest_eps is None and ttm_eps is None:
        eliminations.append("缺少季度 EPS 資料")
    elif latest_eps is not None and latest_eps <= 0:
        eliminations.append(f"最新單季 EPS 轉虧 ({latest_eps:.2f})")
    elif eps_yoy_pct is not None and eps_yoy_pct <= -30.0:
        eliminations.append(f"單季 EPS 年減 {eps_yoy_pct:.1f}% (大幅衰退)")

    if pct_52w is None and not pe_discount:
        eliminations.append("缺少 52 週價格區間與估值資料")
    elif pct_52w is not None and pct_52w > 70.0 and not pe_discount:
        eliminations.append(f"股價處於 52 週 {pct_52w:.1f}% 相對高檔")

    if cf_summary["years_evaluated"] < 3:
        eliminations.append("近 5 年現金流量資料不足")
    elif not cf_summary["all_ocf_positive"]:
        eliminations.append(
            f"近 {cf_summary['years_evaluated']} 年 OCF 僅 {cf_summary['ocf_positive_years']} 年為正"
        )

    if not cond_valuation and not eliminations:
        eliminations.append(
            f"未達低估值條件 (52週位階={pct_52w}%, PE={pe}, 5Y均PE={pe_5y_avg})"
        )

    passed = len(eliminations) == 0

    # Composite defense + margin-of-safety score (0 - 100) for ranking
    score = 0.0
    if cond_cashflow:
        score += 25.0
    elif cf_summary["all_ocf_positive"]:
        score += 15.0

    if pct_52w is not None:
        score += max(0.0, min(25.0, (100.0 - pct_52w) * 0.25))
    if pe_discount and pe_5y_avg and pe:
        discount = min(0.5, (pe_5y_avg - pe) / pe_5y_avg)
        score += discount * 40.0  # up to +20
    if dy is not None and dy > 0:
        score += min(15.0, dy * 2.5)  # e.g. 4% DY -> +10, 6% -> +15
    if not is_fin and current_ratio is not None and current_ratio > 150.0:
        score += min(10.0, (current_ratio - 150.0) / 15.0)
    if eps_yoy_pct is not None and eps_yoy_pct > 0:
        score += min(10.0, eps_yoy_pct * 0.3)

    latest_rev = monthly_revs[0] if monthly_revs else {}

    return {
        "code": code,
        "name": name,
        "market": company.get("market"),
        "industry": company.get("industry") or company.get("sector_tag") or "",
        "is_financial": is_fin,
        "trade_date": val.get("trade_date"),
        "price": price,
        "pe": pe,
        "pe_5y_avg": pe_5y_avg,
        "pb": val.get("pb"),
        "dividend_yield": dy,
        "high_52w": val.get("high_52w"),
        "low_52w": val.get("low_52w"),
        "percentile_52w": pct_52w,
        "latest_quarter": latest_q.get("period"),
        "latest_q_eps": latest_eps,
        "eps_yoy_pct": eps_yoy_pct,
        "eps_qoq_pct": eps_qoq_pct,
        "ttm_eps": ttm_eps,
        "current_ratio": current_ratio,
        "ocf_positive_years": cf_summary["ocf_positive_years"],
        "fcf_positive_years": cf_summary["fcf_positive_years"],
        "years_evaluated": cf_summary["years_evaluated"],
        "latest_month_ym": latest_rev.get("ym"),
        "latest_month_yoy_pct": latest_rev.get("yoy_pct"),
        "cum_rev_yoy_pct": latest_rev.get("cum_yoy_pct"),
        "checks": {
            "cashflow_ok": cond_cashflow,
            "valuation_low_ok": cond_valuation,
            "eps_ok": cond_eps,
            "liquidity_ok": cond_liquidity,
        },
        "status": "晉級候選" if passed else "淘汰",
        "elimination_reasons": eliminations,
        "score": round(score, 2),
    }


def compute_stage2_quality_metrics(
    quarterly_rows: List[Dict[str, Any]],
    monthly_revs: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """
    Compute Stage 2 financial quality & working-capital turnover metrics
    across recent quarters (expects newest-first).
    """
    q_history = []
    for r in quarterly_rows[:6]:
        rev = r.get("revenue")
        cogs = r.get("cogs")
        gp = r.get("gross_profit")
        gross_margin = round(gp / rev * 100.0, 2) if gp is not None and rev and rev > 0 else None
        op_inc = r.get("op_income")
        op_margin = round(op_inc / rev * 100.0, 2) if op_inc is not None and rev and rev > 0 else None
        ocf_to_ni = r.get("ocf_to_ni")
        if ocf_to_ni is None:
            ocf_to_ni = calc_ocf_quality_pct(r.get("ocf"), r.get("net_income"))
        dso = r.get("dso") or calc_dso(r.get("receivables"), rev)
        dio = r.get("dio") or calc_dio(r.get("inventory"), cogs)

        q_history.append(
            {
                "period": r.get("period"),
                "revenue": rev,
                "gross_margin_pct": gross_margin,
                "op_margin_pct": op_margin,
                "net_income": r.get("net_income"),
                "eps": r.get("eps"),
                "ocf": r.get("ocf"),
                "fcf": r.get("fcf"),
                "ocf_to_ni_pct": ocf_to_ni,
                "current_ratio_pct": r.get("current_ratio"),
                "receivables": r.get("receivables"),
                "inventory": r.get("inventory"),
                "contract_liabilities": r.get("contract_liabilities"),
                "dso_days": dso,
                "dio_days": dio,
            }
        )

    latest = q_history[0] if q_history else {}
    prev = q_history[1] if len(q_history) >= 2 else {}

    dso_change = (
        round(latest["dso_days"] - prev["dso_days"], 2)
        if latest.get("dso_days") is not None and prev.get("dso_days") is not None
        else None
    )
    dio_change = (
        round(latest["dio_days"] - prev["dio_days"], 2)
        if latest.get("dio_days") is not None and prev.get("dio_days") is not None
        else None
    )

    # 4-quarter cumulative OCF / Net Income
    recent4 = q_history[:4]
    ocf_4q = [q["ocf"] for q in recent4 if q.get("ocf") is not None]
    ni_4q = [q["net_income"] for q in recent4 if q.get("net_income") is not None]
    ttm_ocf_to_ni = (
        round(sum(ocf_4q) / sum(ni_4q) * 100.0, 2)
        if len(ocf_4q) == 4 and len(ni_4q) == 4 and sum(ni_4q) > 0
        else None
    )

    return {
        "latest_period": latest.get("period"),
        "latest_ocf_to_ni_pct": latest.get("ocf_to_ni_pct"),
        "ttm_ocf_to_ni_pct": ttm_ocf_to_ni,
        "latest_dso_days": latest.get("dso_days"),
        "dso_qoq_change_days": dso_change,
        "latest_dio_days": latest.get("dio_days"),
        "dio_qoq_change_days": dio_change,
        "latest_contract_liabilities": latest.get("contract_liabilities"),
        "quarterly_history": q_history,
        "recent_monthly_revenues": monthly_revs[:6],
    }
