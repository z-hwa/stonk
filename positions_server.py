"""
持倉管理 Web UI (FastAPI)
  - GET  /         → HTML 表格 + 表單
  - POST /add      → 新增/更新持倉
  - POST /remove   → 刪除持倉
  - GET  /healthz  → Cloud Run 健康檢查

認證 (擇一):
  POSITIONS_TOKEN=xxxxx  → URL 加 ?token=xxxxx 或 header Authorization: Bearer xxxxx
  未設定                 → 開放(僅本機測試用)

Cloud Run 部署:
  POSITIONS_BACKEND=gcs
  POSITIONS_GCS_BUCKET=your-bucket
  POSITIONS_TOKEN=long-random-string
"""
import hmac
import html
import os
import re
from datetime import date
from typing import Optional

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from positions_store import get_store, get_watchlist_store

load_dotenv()

app = FastAPI(title="Stonk Positions")
store = get_store()
watchlist_store = get_watchlist_store()

TOKEN = os.getenv("POSITIONS_TOKEN", "").strip()
_SYMBOL_RE = re.compile(r"^[A-Z0-9][A-Z0-9._-]{0,15}$")


def _normalize_symbol(raw: str) -> str:
    sym = raw.strip().upper()
    if not _SYMBOL_RE.match(sym):
        raise HTTPException(400, "invalid symbol format")
    return sym


def _check_token(request: Request):
    if not TOKEN:
        return  # 未設 token = 不檢查 (本機開發)
    auth = request.headers.get("authorization", "")
    if auth.startswith("Bearer ") and hmac.compare_digest(auth[7:], TOKEN):
        return
    qtoken = request.query_params.get("token", "")
    if qtoken and hmac.compare_digest(qtoken, TOKEN):
        return
    raise HTTPException(status_code=401, detail="invalid or missing token")


def _token_qs() -> str:
    """form action 帶上 token,POST 後仍能維持登入"""
    return f"?token={TOKEN}" if TOKEN else ""


PAGE = """<!doctype html>
<html lang="zh-Hant"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Stonk Positions</title>
<style>
  :root {{ color-scheme: light dark; }}
  body {{ font-family: -apple-system, system-ui, sans-serif; max-width: 720px;
         margin: 1.5rem auto; padding: 0 1rem; }}
  h1 {{ font-size: 1.3rem; margin: 0 0 1rem; }}
  table {{ width: 100%; border-collapse: collapse; margin-bottom: 1.5rem; }}
  th, td {{ padding: .5rem .6rem; border-bottom: 1px solid #8884; text-align: left; }}
  th {{ font-size: .85rem; opacity: .7; font-weight: 500; }}
  td.num {{ text-align: right; font-variant-numeric: tabular-nums; }}
  form.inline {{ display: inline; }}
  button {{ padding: .35rem .7rem; border: 1px solid #8886; background: transparent;
           border-radius: 6px; cursor: pointer; }}
  button:hover {{ background: #8882; }}
  button.danger {{ color: #c33; }}
  .add {{ display: grid; grid-template-columns: 1.2fr 1fr 1fr 1fr auto; gap: .5rem;
         padding: 1rem; border: 1px solid #8884; border-radius: 8px; }}
  .add input {{ padding: .5rem; border: 1px solid #8886; border-radius: 6px;
               background: transparent; color: inherit; font: inherit; }}
  .add button {{ background: #2563eb; color: white; border: none; }}
  .empty {{ opacity: .6; padding: 2rem 0; text-align: center; }}
  .meta {{ font-size: .8rem; opacity: .6; margin-top: 1rem; }}
  h2 {{ font-size: 1.1rem; margin: 2rem 0 .75rem; }}
  .chips {{ display: flex; flex-wrap: wrap; gap: .4rem; margin-bottom: 1rem; }}
  .chip {{ display: flex; align-items: center; gap: .3rem; padding: .3rem .7rem;
          background: #8881; border-radius: 20px; font-size: .9rem; font-weight: 500; }}
  .chip button {{ border: none; background: none; color: #c33; cursor: pointer;
                 padding: 0; font-size: 1rem; line-height: 1; }}
  .add-wl {{ display: flex; gap: .5rem; margin-top: .5rem; }}
  .add-wl input {{ flex: 1; padding: .5rem; border: 1px solid #8886; border-radius: 6px;
                  background: transparent; color: inherit; font: inherit; text-transform: uppercase; }}
  .add-wl button {{ background: #2563eb; color: white; border: none; padding: .5rem 1rem;
                   border-radius: 6px; cursor: pointer; }}
</style>
</head><body>
<h1>📈 Stonk Positions ({count})</h1>

{table_html}

<form class="add" method="post" action="/add{token_qs}">
  <input name="symbol" placeholder="Symbol (e.g. AAPL, 2308.TW)" required pattern="[A-Za-z0-9._-]+" autocapitalize="characters">
  <input name="entry_price" type="number" step="0.01" min="0.01" placeholder="Entry price" required>
  <input name="shares" type="number" step="0.001" min="0.001" placeholder="Shares (opt)">
  <input name="entry_date" type="date" value="{today}" required>
  <button type="submit">Add / Update</button>
</form>

<h2>👀 Watchlist ({wl_count})</h2>
<div class="chips">
{chips_html}
</div>
<form class="add-wl" method="post" action="/watchlist/add{token_qs}">
  <input name="symbol" placeholder="Add ticker (e.g. TSLA, 2330.TW)" required pattern="[A-Za-z0-9._-]+" autocapitalize="characters">
  <button type="submit">Add</button>
</form>

<p class="meta">backend: {backend}</p>
</body></html>"""


def _render(positions: dict, watchlist: list) -> str:
    tqs = html.escape(_token_qs(), quote=True)
    if positions:
        rows = []
        for sym in sorted(positions.keys()):
            p = positions[sym]
            safe_sym = html.escape(str(sym), quote=True)
            safe_date = html.escape(str(p.get("entry_date", "-")), quote=True)
            currency = "NT$" if str(sym).endswith((".TW", ".TWO")) else "$"
            shares_val = p.get("shares")
            shares_str = (
                f"{float(shares_val):g}" if shares_val not in (None, "") else "-"
            )
            rows.append(
                "<tr>"
                f"<td><strong>{safe_sym}</strong></td>"
                f"<td class='num'>{currency}{float(p.get('entry_price', 0)):.2f}</td>"
                f"<td class='num'>{shares_str}</td>"
                f"<td>{safe_date}</td>"
                "<td style='text-align:right'>"
                f"<form class='inline' method='post' action='/remove{tqs}' "
                f"onsubmit=\"return confirm('Remove {safe_sym}?')\">"
                f"<input type='hidden' name='symbol' value='{safe_sym}'>"
                "<button class='danger' type='submit'>×</button>"
                "</form></td>"
                "</tr>"
            )
        table_html = (
            "<table><thead><tr>"
            "<th>Symbol</th><th class='num'>Entry</th><th class='num'>Shares</th><th>Date</th><th></th>"
            "</tr></thead><tbody>"
            + "".join(rows)
            + "</tbody></table>"
        )
    else:
        table_html = "<div class='empty'>(no positions)</div>"

    if watchlist:
        chips = []
        for sym in watchlist:
            safe_sym = html.escape(str(sym), quote=True)
            chips.append(
                f"<span class='chip'>{safe_sym}"
                f"<form class='inline' method='post' action='/watchlist/remove{tqs}' "
                f"onsubmit=\"return confirm('Remove {safe_sym} from watchlist?')\">"
                f"<input type='hidden' name='symbol' value='{safe_sym}'>"
                "<button type='submit'>×</button>"
                "</form></span>"
            )
        chips_html = "\n".join(chips)
    else:
        chips_html = "<span style='opacity:.6'>（watchlist 為空）</span>"

    return PAGE.format(
        count=len(positions),
        table_html=table_html,
        wl_count=len(watchlist),
        chips_html=chips_html,
        token_qs=tqs,
        today=date.today().isoformat(),
        backend=html.escape(type(store).__name__),
    )


@app.get("/", response_class=HTMLResponse)
def index(request: Request, _=Depends(_check_token)):
    return _render(store.load(), watchlist_store.load())


@app.post("/add")
def add(
    request: Request,
    symbol: str = Form(...),
    entry_price: float = Form(...),
    entry_date: str = Form(...),
    shares: Optional[float] = Form(None),
    _=Depends(_check_token),
):
    if entry_price <= 0:
        raise HTTPException(400, "entry_price must be > 0")
    if shares is not None and shares <= 0:
        raise HTTPException(400, "shares must be > 0")
    store.add(_normalize_symbol(symbol), entry_price, entry_date.strip(), shares=shares)
    return RedirectResponse(url=f"/{_token_qs()}", status_code=303)


@app.post("/remove")
def remove(
    request: Request,
    symbol: str = Form(...),
    _=Depends(_check_token),
):
    store.remove(_normalize_symbol(symbol))
    return RedirectResponse(url=f"/{_token_qs()}", status_code=303)


@app.post("/watchlist/add")
def watchlist_add(
    request: Request,
    symbol: str = Form(...),
    _=Depends(_check_token),
):
    watchlist_store.add(_normalize_symbol(symbol))
    return RedirectResponse(url=f"/{_token_qs()}", status_code=303)


@app.post("/watchlist/remove")
def watchlist_remove(
    request: Request,
    symbol: str = Form(...),
    _=Depends(_check_token),
):
    watchlist_store.remove(_normalize_symbol(symbol))
    return RedirectResponse(url=f"/{_token_qs()}", status_code=303)


@app.get("/healthz")
def healthz():
    return {"ok": True, "backend": type(store).__name__}


if __name__ == "__main__":
    import uvicorn

    port = int(os.getenv("PORT", "8080"))
    uvicorn.run(app, host="0.0.0.0", port=port)
