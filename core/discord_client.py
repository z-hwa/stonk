"""Shared Discord notification helper (Bot channel API primary, optional webhook fallback)."""

import logging
import os
from datetime import datetime, timezone
from typing import List, Optional

import requests

logger = logging.getLogger("stonk.discord")

_EMBED_DESC_LIMIT = 4096
_DISCORD_API_BASE = "https://discord.com/api/v10"


def _chunk_description(description: str, limit: int = _EMBED_DESC_LIMIT) -> List[str]:
    """Split long descriptions on newline boundaries to satisfy Discord's 4096-char limit."""
    text = description or ""
    if len(text) <= limit:
        return [text]

    chunks: List[str] = []
    remaining = text
    while len(remaining) > limit:
        split_at = remaining.rfind("\n", 0, limit)
        if split_at <= 0:
            split_at = limit
        chunks.append(remaining[:split_at])
        remaining = remaining[split_at:].lstrip("\n")
    if remaining:
        chunks.append(remaining)
    return chunks


def send_discord(
    webhook_url: Optional[str],
    title: str,
    description: str,
    color: int = 0x3498DB,
    timeout: int = 10,
    bot_token: Optional[str] = None,
    channel_id: Optional[str] = None,
) -> bool:
    """
    Send an embed message to Discord.
    Uses Discord Bot channel API when ``DISCORD_BOT_TOKEN`` and ``DISCORD_NOTIFY_CHANNEL_ID``
    are configured; otherwise falls back to ``webhook_url``.
    """
    token = (os.getenv("DISCORD_BOT_TOKEN", "") if bot_token is None else bot_token).strip()
    ch_id = (os.getenv("DISCORD_NOTIFY_CHANNEL_ID", "") if channel_id is None else channel_id).strip()
    wh = (webhook_url or "").strip()

    use_bot = bool(token and ch_id)
    if not use_bot and not wh:
        logger.debug("Discord Bot 頻道與 Webhook 皆未設定，略過發送: %s", title)
        return False

    chunks = _chunk_description(description)
    total = len(chunks)
    all_ok = True

    if use_bot:
        target_url = f"{_DISCORD_API_BASE}/channels/{ch_id}/messages"
        headers = {"Authorization": f"Bot {token}", "Content-Type": "application/json"}
    else:
        target_url = wh
        headers = None

    for idx, chunk in enumerate(chunks, start=1):
        chunk_title = title if total == 1 else f"{title} ({idx}/{total})"
        payload = {
            "embeds": [
                {
                    "title": chunk_title[:256],
                    "description": chunk,
                    "color": color,
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                }
            ]
        }
        try:
            resp = requests.post(target_url, json=payload, headers=headers, timeout=timeout)
            if not resp.ok:
                all_ok = False
                logger.warning(
                    "Discord 發送回應異常 (%s): %s", resp.status_code, resp.text[:200]
                )
        except Exception as exc:
            all_ok = False
            logger.warning("DC 發送失敗 (%s): %s", title, exc)
            print(f"DC 發送失敗: {exc}")

    return all_ok
