"""Shared technical indicator calculations."""

import numpy as np
import pandas as pd


def calc_rsi(close: pd.Series, period: int = 14) -> pd.Series:
    """Calculate Wilder's smoothed RSI (EWM alpha=1/period) safely handling zero loss."""
    delta = close.diff()
    gain = delta.where(delta > 0, 0.0).ewm(
        alpha=1.0 / period, min_periods=period, adjust=False
    ).mean()
    loss = (-delta.where(delta < 0, 0.0)).ewm(
        alpha=1.0 / period, min_periods=period, adjust=False
    ).mean()

    rs = gain / loss.replace(0.0, np.nan)
    rsi = 100.0 - (100.0 / (1.0 + rs))
    # When loss == 0 and gain > 0, RSI is 100; when both == 0, RSI is 50.
    zero_loss = loss == 0
    rsi = rsi.where(~(zero_loss & (gain > 0)), 100.0)
    rsi = rsi.where(~(zero_loss & (gain == 0)), 50.0)
    return rsi


def calc_macd(
    close: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9
):
    """Calculate MACD line and signal line."""
    ema_fast = close.ewm(span=fast, adjust=False).mean()
    ema_slow = close.ewm(span=slow, adjust=False).mean()
    macd_line = ema_fast - ema_slow
    signal_line = macd_line.ewm(span=signal, adjust=False).mean()
    return macd_line, signal_line


def calc_bollinger(close: pd.Series, period: int = 20, std_mult: float = 2.0):
    """Calculate Bollinger Bands (upper, middle SMA, lower)."""
    sma = close.rolling(period).mean()
    std = close.rolling(period).std()
    return sma + std_mult * std, sma, sma - std_mult * std


def calc_atr(
    high: pd.Series, low: pd.Series, close: pd.Series, period: int = 14
) -> pd.Series:
    """Calculate Average True Range."""
    tr = pd.concat(
        [
            high - low,
            (high - close.shift(1)).abs(),
            (low - close.shift(1)).abs(),
        ],
        axis=1,
    ).max(axis=1)
    return tr.rolling(period).mean()
