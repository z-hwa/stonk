"""Shared Discord webhook notification helper."""

import logging
from datetime import datetime, timezone
from typing import List, Optional

import requests

logger = logging.getLogger("stonk.discord")

_EMBED_DESC_LIMIT = 4096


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
) -> bool:
    """Send an embed message to Discord. Returns True if all chunks succeeded."""
    if not webhook_url or not str(webhook_url).strip():
        logger.debug("DISCORD_WEBHOOK_URL 未設定，略過發送: %s", title)
        return False

    chunks = _chunk_description(description)
    total = len(chunks)
    all_ok = True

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
            resp = requests.post(webhook_url, json=payload, timeout=timeout)
            if not resp.ok:
                all_ok = False
                logger.warning(
                    "Discord webhook 回應異常 (%s): %s", resp.status_code, resp.text[:200]
                )
        except Exception as exc:
            all_ok = False
            logger.warning("DC 發送失敗 (%s): %s", title, exc)
            print(f"DC 發送失敗: {exc}")

    return all_ok
