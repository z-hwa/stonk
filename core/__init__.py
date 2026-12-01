"""Shared core utilities for Stonk engines (lazy package exports)."""

__all__ = [
    "ensure_daily_file_handler",
    "get_module_logger",
    "send_discord",
    "calc_rsi",
    "calc_macd",
    "calc_bollinger",
    "calc_atr",
    "BaseEngine",
]


def __getattr__(name):
    if name in ("ensure_daily_file_handler", "get_module_logger"):
        from core import logging_utils

        return getattr(logging_utils, name)
    if name == "send_discord":
        from core import discord_client

        return discord_client.send_discord
    if name in ("calc_rsi", "calc_macd", "calc_bollinger", "calc_atr"):
        from core import indicators

        return getattr(indicators, name)
    if name == "BaseEngine":
        from core import base_engine

        return base_engine.BaseEngine
    raise AttributeError(f"module 'core' has no attribute {name!r}")
