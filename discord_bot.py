"""
Discord Bot (Slash Commands) for managing positions, watchlist, TW quotes, and scans.

Required env vars:
  DISCORD_BOT_TOKEN        — Bot token from Discord Developer Portal
  DISCORD_ALLOWED_USER_IDS — Comma-separated Discord user IDs allowed to mutate/run scans
Optional env vars:
  DISCORD_GUILD_ID         — Server (Guild) ID for instant slash-command sync
"""

import asyncio
import os
import re
import threading
import time
import unicodedata
from datetime import date
from typing import Iterable, List, Optional, Set

from dotenv import load_dotenv

from core.logging_utils import ensure_daily_file_handler, get_module_logger
from data_manager import update_local_cache
from positions_store import get_store, get_watchlist_store
from profit_taking_engine import ProfitTakingEngine, is_tw_symbol
from tw_stock.fetcher import TwDataFetcher
from tw_stock.llm_analyst import TwLLMAnalyst
from tw_stock.screener import TwThreeMonthScreener, format_stage1_markdown

load_dotenv()

logger = get_module_logger("discord_bot")
_SYMBOL_RE = re.compile(r"^[A-Z0-9][A-Z0-9._-]{0,15}$")


def parse_allowed_user_ids(raw: Optional[str] = None) -> Set[int]:
    val = os.getenv("DISCORD_ALLOWED_USER_IDS", "") if raw is None else raw
    ids: Set[int] = set()
    for part in val.split(","):
        p = part.strip()
        if p.isdigit():
            ids.add(int(p))
    return ids


def normalize_symbol(raw: str) -> str:
    sym = raw.strip().upper()
    if not _SYMBOL_RE.match(sym):
        raise ValueError(f"無效的股票代號格式: {raw!r}")
    return sym


def is_user_authorized(user_id: int, allowed_ids: Set[int]) -> bool:
    if not allowed_ids:
        return False
    return int(user_id) in allowed_ids


def format_positions_text(positions: dict) -> str:
    if not positions:
        return "目前沒有任何持倉紀錄。"
    lines = [f"**目前持倉 ({len(positions)} 檔)**"]
    for sym in sorted(positions.keys()):
        p = positions[sym]
        cur = "NT$" if is_tw_symbol(sym) else "$"
        shares = p.get("shares")
        shares_str = f" | {float(shares):g}股" if shares not in (None, "") else ""
        lines.append(
            f"• `{sym}` — 成本 `{cur}{float(p.get('entry_price', 0)):.2f}`{shares_str} | 建倉 `{p.get('entry_date', '-')}`"
        )
    return "\n".join(lines)


def format_watchlist_text(watchlist: List[str]) -> str:
    if not watchlist:
        return "目前自選股清單為空。"
    items = ", ".join(f"`{s}`" for s in sorted(watchlist))
    return f"**自選股清單 ({len(watchlist)} 檔)**\n{items}"


def format_quotes_text(quotes: dict, requested: Iterable[str]) -> str:
    lines = ["**台股即時報價 (TWSE MIS)**"]
    found = 0
    for raw_code in requested:
        code = str(raw_code).strip().split(".")[0]
        q = quotes.get(code)
        if not q:
            lines.append(f"• `{code}` — 查無報價")
            continue
        found += 1
        price = q.get("price")
        prev = q.get("prev_close")
        chg_str = ""
        if price is not None and prev and prev > 0:
            pct = (price - prev) / prev * 100.0
            chg_str = f" ({pct:+.2f}%)"
        lines.append(
            f"• `{code}` **{q.get('name', code)}** — `NT${price:.2f}`{chg_str} "
            f"(開 {q.get('open')} / 高 {q.get('high')} / 低 {q.get('low')} | {q.get('date')} {q.get('time')})"
        )
    if found == 0:
        lines.append("⚠️ 未取得任何即時報價，請確認代號是否正確或為交易時段。")
    return "\n".join(lines)


def _truncate_discord(text: str, limit: int = 1900) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 20] + "\n...（內容過長已截斷）"


def _parse_pipe_row(line: str) -> List[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split("|")]


def _is_table_separator(line: str) -> bool:
    cells = _parse_pipe_row(line)
    if not cells:
        return False
    return all(re.fullmatch(r":?-{2,}:?", c) is not None for c in cells)


def _display_width(text: str) -> int:
    """Return monospace display column width (CJK wide/fullwidth = 2)."""
    w = 0
    for ch in text:
        w += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return w


def _pad_display(text: str, width: int, align_right: bool = False) -> str:
    cur = _display_width(text)
    pad = max(0, width - cur)
    return (" " * pad + text) if align_right else (text + " " * pad)


def _truncate_display(text: str, max_width: int) -> str:
    if _display_width(text) <= max_width:
        return text
    out = []
    w = 0
    for ch in text:
        cw = 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
        if w + cw > max_width - 1:
            break
        out.append(ch)
        w += cw
    return "".join(out) + "…"


def format_aligned_table(
    headers: List[str],
    rows: List[List[str]],
    right_align_cols: Optional[Set[int]] = None,
    max_col_width: int = 24,
) -> str:
    """Format rows into a CJK-width-aligned monospace table inside a ```text block."""
    right_cols = right_align_cols or set()
    clean_headers = [_truncate_display(h.replace("**", "").replace("`", "").strip(), max_col_width) for h in headers]
    clean_rows = [
        [_truncate_display(c.replace("**", "").replace("`", "").strip(), max_col_width) for c in row]
        for row in rows
    ]

    num_cols = len(clean_headers)
    widths = [_display_width(h) for h in clean_headers]
    for row in clean_rows:
        for idx in range(min(num_cols, len(row))):
            widths[idx] = max(widths[idx], _display_width(row[idx]))

    def _fmt_row(cells: List[str]) -> str:
        parts = []
        for idx in range(num_cols):
            val = cells[idx] if idx < len(cells) else ""
            parts.append(_pad_display(val, widths[idx], align_right=(idx in right_cols)))
        return "  ".join(parts).rstrip()

    sep = "  ".join("-" * w for w in widths)
    body = [_fmt_row(clean_headers), sep] + [_fmt_row(r) for r in clean_rows]
    return "```text\n" + "\n".join(body) + "\n```"


def _format_table_with_full_details(
    headers: List[str],
    rows: List[List[str]],
    right_align_cols: Optional[Set[int]] = None,
    short_col_threshold: int = 22,
) -> str:
    """
    Render short columns as an aligned ```text``` table and expand any wide
    narrative columns underneath each row so nothing gets truncated with '…'.
    """
    clean_headers = [h.replace("**", "").replace("`", "").strip() for h in headers]
    clean_rows = [
        [c.replace("**", "").strip() for c in row]
        for row in rows
    ]

    num_cols = len(clean_headers)
    col_max_widths = [_display_width(h) for h in clean_headers]
    for r in clean_rows:
        for idx in range(min(num_cols, len(r))):
            plain = r[idx].replace("`", "")
            col_max_widths[idx] = max(col_max_widths[idx], _display_width(plain))

    short_cols = [
        idx for idx in range(num_cols) if col_max_widths[idx] <= short_col_threshold or idx < 2
    ]
    long_cols = [idx for idx in range(num_cols) if idx not in short_cols]

    if not long_cols:
        return format_aligned_table(
            clean_headers, clean_rows, right_align_cols=right_align_cols, max_col_width=short_col_threshold
        )

    short_headers = [clean_headers[idx] for idx in short_cols]
    short_rows = [
        [r[idx] if idx < len(r) else "" for idx in short_cols]
        for r in clean_rows
    ]
    remapped_right = {
        new_i for new_i, old_i in enumerate(short_cols) if right_align_cols and old_i in right_align_cols
    }
    blocks = [
        format_aligned_table(
            short_headers,
            short_rows,
            right_align_cols=remapped_right,
            max_col_width=max(short_col_threshold, 26),
        )
    ]

    for r in clean_rows:
        label_parts = [r[idx].replace("`", "") for idx in short_cols[:2] if idx < len(r) and r[idx]]
        title = " ".join(label_parts)
        detail_lines = []
        for idx in long_cols:
            if idx < len(r) and r[idx] and r[idx] != "-":
                detail_lines.append(f"• **{clean_headers[idx]}**：{r[idx]}")
        if detail_lines:
            blocks.append(f"**{title}**\n" + "\n".join(detail_lines))

    return "\n".join(blocks)


def format_stage1_discord_embed_text(stage1: dict) -> str:
    """Build a crisp CJK-aligned monospace table + elimination summary for Discord Embed."""
    headers = ["代號", "名稱", "現價", "PE/5Y", "殖利", "52W%", "流動%", "結果"]
    rows: List[List[str]] = []
    elim_notes: List[str] = []

    def _f(v, digits=1, suffix=""):
        return "N/A" if v is None else f"{v:.{digits}f}{suffix}"

    for c in stage1.get("candidates", []):
        pe_s = f"{_f(c.get('pe'))}/{_f(c.get('pe_5y_avg'))}"
        cr_s = "金融" if c.get("is_financial") else _f(c.get("current_ratio"), 0, "%")
        dec = c.get("stage1_decision", c.get("status", ""))
        badge = "PASS" if "晉級" in dec else "觀察" if "備選" in dec else "淘汰"
        rows.append(
            [
                str(c.get("code", "")),
                str(c.get("name", ""))[:5],
                _f(c.get("price"), 1),
                pe_s,
                _f(c.get("dividend_yield"), 1, "%"),
                _f(c.get("percentile_52w"), 0, "%"),
                cr_s,
                badge,
            ]
        )
        if badge == "淘汰" and c.get("elimination_reasons"):
            elim_notes.append(f"• `{c['code']} {c['name']}`：{'；'.join(c['elimination_reasons'])}")

    table_block = format_aligned_table(
        headers, rows, right_align_cols={2, 3, 4, 5, 6}, max_col_width=14
    )
    parts = [table_block]
    promoted = stage1.get("promoted", [])
    if promoted:
        p_str = "、".join(f"**{c['code']} {c['name']}** (`{c['score']}`分)" for c in promoted)
        parts.append(f"🏆 **晉級首選標的**：{p_str}")
    if elim_notes:
        parts.append("**淘汰原因摘要**\n" + "\n".join(elim_notes[:7]))
    return "\n".join(parts)


def format_markdown_for_discord(text: str) -> str:
    """
    Convert GFM Markdown (pipe tables -> CJK-aligned ```text``` code blocks,
    H4+ -> bold, horizontal rules -> blank lines) for clean Discord rendering.
    """
    lines = text.splitlines()
    out: List[str] = []
    i = 0
    in_code = False

    while i < len(lines):
        line = lines[i]
        stripped = line.strip()

        if stripped.startswith("```"):
            in_code = not in_code
            out.append(line)
            i += 1
            continue

        if in_code:
            out.append(line)
            i += 1
            continue

        # Convert GFM pipe table block into a CJK-aligned ```text``` table
        if (
            "|" in line
            and i + 1 < len(lines)
            and "|" in lines[i + 1]
            and _is_table_separator(lines[i + 1])
        ):
            headers = _parse_pipe_row(line)
            sep_cells = _parse_pipe_row(lines[i + 1])
            right_cols = {
                idx for idx, s in enumerate(sep_cells) if s.endswith(":") and not s.startswith(":")
            }
            table_rows: List[List[str]] = []
            i += 2
            while i < len(lines) and "|" in lines[i] and lines[i].strip():
                row_cells = _parse_pipe_row(lines[i])
                if row_cells:
                    table_rows.append(row_cells)
                i += 1
            if table_rows:
                out.append(
                    _format_table_with_full_details(
                        headers,
                        table_rows,
                        right_align_cols=right_cols,
                        short_col_threshold=22,
                    )
                )
            continue

        h_match = re.match(r"^#{4,6}\s+(.+)$", stripped)
        if h_match:
            title = h_match.group(1).strip("* ")
            out.append(f"**{title}**")
            i += 1
            continue

        if re.fullmatch(r"[-*_]{3,}", stripped):
            if out and out[-1] != "":
                out.append("")
            i += 1
            continue

        out.append(line)
        i += 1

    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()


def _chunk_discord_text(text: str, limit: int = 1900) -> List[str]:
    if len(text) <= limit:
        return [text]
    chunks: List[str] = []
    remaining = text
    open_fence = ""

    while len(remaining) > limit:
        max_body = limit - (len(open_fence) + 5 if open_fence else 5)
        split_at = remaining.rfind("\n", 0, max_body)
        if split_at <= 0:
            split_at = max_body
        part = remaining[:split_at]
        remaining = remaining[split_at:].lstrip("\n")

        if open_fence:
            part = f"{open_fence}\n{part}"
            open_fence = ""

        fence_lines = [ln.strip() for ln in part.splitlines() if ln.strip().startswith("```")]
        if len(fence_lines) % 2 == 1:
            open_fence = fence_lines[-1]
            part = f"{part}\n```"
        chunks.append(part)

    if remaining:
        chunks.append(f"{open_fence}\n{remaining}" if open_fence else remaining)
    return chunks


def create_bot():
    """Build and configure the discord.py Client + CommandTree."""
    import discord  # type: ignore
    from discord import app_commands  # type: ignore

    intents = discord.Intents.default()
    client = discord.Client(intents=intents)
    tree = app_commands.CommandTree(client)

    async def _require_auth(interaction: discord.Interaction) -> bool:
        allowed = parse_allowed_user_ids()
        if not allowed:
            await interaction.response.send_message(
                f"⚠️ 尚未設定 `DISCORD_ALLOWED_USER_IDS`，無法執行修改或掃描指令。\n"
                f"你的 Discord User ID 是：`{interaction.user.id}`\n"
                f"請將 `DISCORD_ALLOWED_USER_IDS={interaction.user.id}` 加入 VM 的 `.env` 並重啟服務。",
                ephemeral=True,
            )
            return False
        if not is_user_authorized(interaction.user.id, allowed):
            await interaction.response.send_message(
                f"⛔ 你沒有權限執行此指令（User ID: `{interaction.user.id}`）。",
                ephemeral=True,
            )
            return False
        return True

    @tree.command(name="whoami", description="查詢你自己的 Discord User ID 與權限狀態")
    async def whoami(interaction: discord.Interaction):
        allowed = parse_allowed_user_ids()
        ok = is_user_authorized(interaction.user.id, allowed)
        status = "✅ 已授權" if ok else ("⚠️ 尚未設定白名單" if not allowed else "⛔ 未授權")
        await interaction.response.send_message(
            f"你的 Discord User ID：`{interaction.user.id}`\n權限狀態：{status}",
            ephemeral=True,
        )

    @tree.command(name="pos_list", description="查看目前所有持倉")
    async def pos_list(interaction: discord.Interaction):
        if not await _require_auth(interaction):
            return
        await interaction.response.defer(ephemeral=True)
        positions = await asyncio.to_thread(lambda: get_store().load())
        await interaction.followup.send(_truncate_discord(format_positions_text(positions)), ephemeral=True)

    @tree.command(name="pos_add", description="新增或更新持倉（台股請帶 .TW 或 .TWO，例如 2308.TW）")
    @app_commands.describe(
        symbol="股票代號（如 2308.TW、NVDA）",
        entry_price="買入成本價",
        shares="持有股數（選填，如 5）",
        entry_date="買入日期 YYYY-MM-DD（選填，預設今天）",
    )
    async def pos_add(
        interaction: discord.Interaction,
        symbol: str,
        entry_price: float,
        shares: Optional[float] = None,
        entry_date: Optional[str] = None,
    ):
        if not await _require_auth(interaction):
            return
        if entry_price <= 0:
            await interaction.response.send_message("❌ `entry_price` 必須大於 0。", ephemeral=True)
            return
        if shares is not None and shares <= 0:
            await interaction.response.send_message("❌ `shares` 必須大於 0。", ephemeral=True)
            return
        try:
            sym = normalize_symbol(symbol)
        except ValueError as exc:
            await interaction.response.send_message(f"❌ {exc}", ephemeral=True)
            return

        dt = (entry_date or date.today().isoformat()).strip()
        await interaction.response.defer(ephemeral=True)

        def _save():
            get_store().add(sym, entry_price, dt, shares=shares)
            if sym.isdigit() and len(sym) == 4:
                return "⚠️ 提醒：純 4 碼數字台股建議加上 `.TW` 或 `.TWO`（例如 `2308.TW`），排程才能正確抓取台股行情。"
            return ""

        note = await asyncio.to_thread(_save)
        cur = "NT$" if is_tw_symbol(sym) else "$"
        shares_str = f"、{shares:g} 股" if shares is not None else ""
        msg = f"✅ 已更新持倉：`{sym}` @ `{cur}{entry_price:.2f}`{shares_str}（`{dt}`）"
        if note:
            msg += f"\n{note}"
        await interaction.followup.send(msg, ephemeral=True)

    @tree.command(name="pos_remove", description="刪除持倉紀錄")
    @app_commands.describe(symbol="要刪除的股票代號（如 2308.TW）")
    async def pos_remove(interaction: discord.Interaction, symbol: str):
        if not await _require_auth(interaction):
            return
        try:
            sym = normalize_symbol(symbol)
        except ValueError as exc:
            await interaction.response.send_message(f"❌ {exc}", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        await asyncio.to_thread(lambda: get_store().remove(sym))
        await interaction.followup.send(f"🗑️ 已刪除持倉：`{sym}`", ephemeral=True)

    @tree.command(name="wl_list", description="查看目前自選股清單")
    async def wl_list(interaction: discord.Interaction):
        if not await _require_auth(interaction):
            return
        await interaction.response.defer(ephemeral=True)
        wl = await asyncio.to_thread(lambda: get_watchlist_store().load())
        await interaction.followup.send(_truncate_discord(format_watchlist_text(wl)), ephemeral=True)

    @tree.command(name="wl_add", description="新增標的到自選股清單")
    @app_commands.describe(symbol="股票代號（如 2308.TW、AAPL）")
    async def wl_add(interaction: discord.Interaction, symbol: str):
        if not await _require_auth(interaction):
            return
        try:
            sym = normalize_symbol(symbol)
        except ValueError as exc:
            await interaction.response.send_message(f"❌ {exc}", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        wl = await asyncio.to_thread(lambda: get_watchlist_store().add(sym))
        await interaction.followup.send(f"✅ 已加入自選股：`{sym}`（目前共 {len(wl)} 檔）", ephemeral=True)

    @tree.command(name="wl_remove", description="從自選股清單移除標的")
    @app_commands.describe(symbol="股票代號（如 2308.TW）")
    async def wl_remove(interaction: discord.Interaction, symbol: str):
        if not await _require_auth(interaction):
            return
        try:
            sym = normalize_symbol(symbol)
        except ValueError as exc:
            await interaction.response.send_message(f"❌ {exc}", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        wl = await asyncio.to_thread(lambda: get_watchlist_store().remove(sym))
        await interaction.followup.send(f"🗑️ 已移出自選股：`{sym}`（目前共 {len(wl)} 檔）", ephemeral=True)

    @tree.command(name="tw_quote", description="查詢台股即時／最新報價 (TWSE MIS)")
    @app_commands.describe(codes="股票代號，可用空白或逗號分隔（如 2308 1519 6274）")
    async def tw_quote(interaction: discord.Interaction, codes: str):
        if not await _require_auth(interaction):
            return
        code_list = [c.strip() for c in re.split(r"[\s,]+", codes) if c.strip()]
        if not code_list:
            await interaction.response.send_message("❌ 請輸入至少一個台股代號。", ephemeral=True)
            return
        await interaction.response.defer()
        quotes = await asyncio.to_thread(lambda: TwDataFetcher().fetch_realtime_quotes(code_list))
        await interaction.followup.send(_truncate_discord(format_quotes_text(quotes, code_list)))

    @tree.command(name="tw_screen", description="執行台股三個月週期篩選（有設定 GEMINI_API_KEY 時自動帶入標準 Prompt 分析）")
    @app_commands.describe(
        industry="聚焦產業關鍵字（選填，如 半導體、重電、AI伺服器）",
        sync="是否同步最新資料（預設 False 以快速查詢本地 DB）",
        use_llm="是否使用 Gemini LLM 依標準 Prompt 產出深度報告（預設 True）",
    )
    async def tw_screen(
        interaction: discord.Interaction,
        industry: Optional[str] = None,
        sync: bool = False,
        use_llm: bool = True,
    ):
        if not await _require_auth(interaction):
            return
        await interaction.response.defer()

        def _run():
            screener = TwThreeMonthScreener()
            if sync:
                screener.sync_data(industry=industry, sync_market_wide=True, sync_yfinance=True)
            res = screener.run_full_pipeline(
                industry=industry,
                candidate_pool_size=10,
                promote_top_k=3,
                fetch_news=use_llm,
                save_snapshot=True,
            )

            stage1_title = f"📊 一階量化篩選總表（{res['stage1'].get('industry_filter', '自動配置')}）"
            stage1_desc = format_stage1_discord_embed_text(res["stage1"])

            analyst = TwLLMAnalyst()
            llm_info = {"ok": False, "text": "", "note": ""}
            if use_llm and analyst.api_key:
                llm_res = analyst.analyze(res, industry=industry, discord_format=True)
                if llm_res.get("ok"):
                    usage = llm_res.get("usage", {})
                    badge = (
                        f"📦 {llm_res.get('fallback_note') or '快取'}"
                        if llm_res.get("cached")
                        else f"🤖 {llm_res.get('model', analyst.model)}"
                    )
                    llm_info = {
                        "ok": True,
                        "text": format_markdown_for_discord(llm_res["text"]),
                        "footer": f"{badge} | 今日額度 {usage.get('daily_count', '?')}/{usage.get('daily_limit', '?')}",
                    }
                else:
                    llm_info["note"] = f"⚠️ **LLM 未執行**：{llm_res.get('error')}"
            elif use_llm:
                llm_info["note"] = "ℹ️ 尚未設定 `GEMINI_API_KEY`，目前僅顯示量化篩選結果。"

            return stage1_title, stage1_desc, llm_info

        stage1_title, stage1_desc, llm_info = await asyncio.to_thread(_run)

        embed_chunks = _chunk_discord_text(stage1_desc, limit=3800)
        for idx, chunk in enumerate(embed_chunks):
            emb = discord.Embed(
                title=stage1_title if idx == 0 else f"{stage1_title} (續 {idx + 1})",
                description=chunk,
                color=0x3498DB,
            )
            if not llm_info["ok"] and llm_info["note"] and idx == len(embed_chunks) - 1:
                emb.set_footer(text=llm_info["note"].replace("**", ""))
            await interaction.followup.send(embed=emb)

        if llm_info["ok"]:
            llm_chunks = _chunk_discord_text(llm_info["text"], limit=3800)
            for idx, chunk in enumerate(llm_chunks[:5]):
                emb = discord.Embed(
                    title=(
                        "🔍 二階深度體檢與最終決策排序"
                        if idx == 0
                        else f"🔍 二階深度體檢 (續 {idx + 1}/{len(llm_chunks)})"
                    ),
                    description=chunk,
                    color=0x2ECC71,
                )
                if idx == len(llm_chunks) - 1:
                    emb.set_footer(text=llm_info["footer"])
                await interaction.followup.send(embed=emb)

    @tree.command(name="scan_now", description="立即執行一次獲利回收掃描（結果會發送到通知頻道）")
    @app_commands.describe(market="掃描市場：tw / us / all（預設 tw）")
    async def scan_now(interaction: discord.Interaction, market: str = "tw"):
        if not await _require_auth(interaction):
            return
        m = market.strip().lower()
        if m not in ("tw", "us", "all"):
            await interaction.response.send_message("❌ `market` 請填 `tw`、`us` 或 `all`。", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)

        def _scan():
            wl = get_watchlist_store().load()
            if not wl:
                raw = os.getenv("TIMING_WATCHLIST", "")
                wl = [s.strip() for s in raw.split(",") if s.strip()]
            held = list(get_store().load().keys())
            targets = sorted(set(wl) | set(held))
            if m == "tw":
                targets = [s for s in targets if is_tw_symbol(s)]
            elif m == "us":
                targets = [s for s in targets if not is_tw_symbol(s)]
            if targets:
                update_local_cache(symbols=targets)
            engine = ProfitTakingEngine(wl)
            mf = None if m == "all" else m
            engine.run_profit_scan(
                market_filter=mf,
                use_realtime_tw=(m in ("tw", "all")),
                quiet_if_empty=False,
            )
            return len(targets)

        cnt = await asyncio.to_thread(_scan)
        await interaction.followup.send(f"✅ 已完成 `{m}` 獲利回收掃描（共檢查 {cnt} 檔），結果已發送至通知頻道。", ephemeral=True)

    @client.event
    async def on_guild_join(guild):
        guild_id = os.getenv("DISCORD_GUILD_ID", "").strip()
        if guild_id.isdigit() and guild.id == int(guild_id):
            try:
                tree.copy_global_to(guild=guild)
                synced = await tree.sync(guild=guild)
                logger.info(f"加入目標伺服器 {guild.id}，已同步 {len(synced)} 個斜線指令")
            except Exception as exc:
                logger.warning(f"加入伺服器 {guild.id} 同步指令失敗: {exc}")

    @client.event
    async def on_ready():
        ensure_daily_file_handler(logger, "discord_bot")
        guild_id = os.getenv("DISCORD_GUILD_ID", "").strip()
        try:
            global_synced = await tree.sync()
            logger.info(f"Discord Bot 已上線 ({client.user}), 全域同步 {len(global_synced)} 個指令")
        except Exception as exc:
            logger.exception(f"Discord 全域指令同步失敗: {exc}")

        if guild_id.isdigit():
            guild = discord.Object(id=int(guild_id))
            try:
                tree.copy_global_to(guild=guild)
                synced = await tree.sync(guild=guild)
                logger.info(f"已即時同步 {len(synced)} 個指令到 Guild {guild_id}")
            except discord.Forbidden:
                invite_url = (
                    f"https://discord.com/oauth2/authorize?client_id={client.application_id}"
                    "&permissions=2147502080&scope=bot%20applications.commands"
                )
                logger.warning(
                    f"無權限同步指令到 Guild {guild_id} (403 Missing Access)，"
                    f"請用此連結將 Bot 邀請至伺服器（含 applications.commands）: {invite_url}"
                )
            except Exception as exc:
                logger.exception(f"Discord Guild 指令同步失敗: {exc}")

    return client, tree


def run_bot(token: Optional[str] = None) -> None:
    """Run Discord Bot blocking (auto-reconnects on transient errors)."""
    ensure_daily_file_handler(logger, "discord_bot")
    bot_token = (token or os.getenv("DISCORD_BOT_TOKEN", "")).strip()
    if not bot_token:
        logger.info("未設定 DISCORD_BOT_TOKEN，略過啟動 Discord Bot。")
        return

    while True:
        try:
            client, _ = create_bot()
            client.run(bot_token, log_handler=None)
            break
        except Exception as exc:
            logger.exception(f"Discord Bot 連線異常，15 秒後重試: {exc}")
            time.sleep(15)


def start_discord_bot_in_background() -> Optional[threading.Thread]:
    """Start Discord Bot in a daemon thread if DISCORD_BOT_TOKEN is configured."""
    token = os.getenv("DISCORD_BOT_TOKEN", "").strip()
    if not token:
        return None
    t = threading.Thread(target=run_bot, args=(token,), name="discord-bot", daemon=True)
    t.start()
    return t


if __name__ == "__main__":
    run_bot()
