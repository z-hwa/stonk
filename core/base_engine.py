"""Base class for Stonk market scanning engines."""

import os
from typing import Dict, Iterable, Optional

import pandas as pd
from dotenv import load_dotenv

from core.discord_client import send_discord as _send_discord

load_dotenv()

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class BaseEngine:
    """Shared cache access, OHLCV extraction, and Discord notification."""

    default_discord_color = 0x3498DB
    default_discord_timeout = 10

    def __init__(self, watchlist: Iterable[str], cache_dir: Optional[str] = None):
        self.watchlist = list(watchlist)
        self.base_dir = _PROJECT_ROOT
        self.cache_dir = cache_dir or os.path.join(_PROJECT_ROOT, "cache")
        self.webhook_url = os.getenv("DISCORD_WEBHOOK_URL")

    def get_local_data(self, symbol: str) -> Optional[pd.DataFrame]:
        """Read locally cached parquet OHLCV for ``symbol`` if available."""
        file_path = os.path.join(self.cache_dir, f"{symbol}.parquet")
        if os.path.exists(file_path):
            return pd.read_parquet(file_path)
        return None

    @staticmethod
    def _extract_close_series(df: pd.DataFrame) -> pd.Series:
        """Safely extract the Close Series from single- or multi-index DataFrames."""
        if df.columns.nlevels > 1:
            return df["Close"].iloc[:, 0]
        return df["Close"]

    @staticmethod
    def _extract_ohlcv(df: pd.DataFrame) -> Dict[str, pd.Series]:
        """Safely extract lower-case OHLCV Series dict from DataFrame."""
        fields = ("open", "high", "low", "close", "volume")
        if df.columns.nlevels > 1:
            return {k: df[k.capitalize()].iloc[:, 0] for k in fields}
        return {k: df[k.capitalize()] for k in fields}

    def send_discord(
        self,
        title: str,
        description: str,
        color: Optional[int] = None,
        timeout: Optional[int] = None,
    ) -> bool:
        """Send a Discord embed using the engine's configured webhook."""
        return _send_discord(
            self.webhook_url,
            title=title,
            description=description,
            color=self.default_discord_color if color is None else color,
            timeout=self.default_discord_timeout if timeout is None else timeout,
        )
