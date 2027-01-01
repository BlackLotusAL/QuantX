"""TradingView MACD + EMA200 Pullback Momentum Strategy (1h, Binance Futures)."""

from __future__ import annotations

import pandas as pd

try:
    from modules.quant.base_strategy import QuantXBaseStrategy
except ImportError:
    from quantx_base_strategy import QuantXBaseStrategy  # type: ignore


class TVMacdEma200Trend1h(QuantXBaseStrategy):
    """Classic TradingView MACD(12,26,9) signal crossover below/above zero aligned with EMA200 trend."""

    TV_SOURCE: str = "TradingView: MACD + 200 EMA Pullback Trend Strategy"
    ALPHA_FAMILY: str = "Momentum"
    HYPOTHESIS: str = "Buying MACD bullish crosses below zero in an EMA200 uptrend captures trend continuation after pullbacks."

    timeframe: str = "1h"
    can_short: bool = True
    stoploss: float = -0.04
    minimal_roi = {"0": 0.10, "360": 0.05, "960": 0.02}
    startup_candle_count: int = 220

    def populate_indicators(self, dataframe: pd.DataFrame, metadata: dict) -> pd.DataFrame:
        close = dataframe["close"]
        ema12 = close.ewm(span=12, adjust=False).mean()
        ema26 = close.ewm(span=26, adjust=False).mean()
        macd = ema12 - ema26
        signal = macd.ewm(span=9, adjust=False).mean()

        dataframe["macd"] = macd
        dataframe["macd_signal"] = signal
        dataframe["macd_hist"] = macd - signal
        dataframe["ema200"] = close.ewm(span=200, adjust=False).mean()
        dataframe["ema50"] = close.ewm(span=50, adjust=False).mean()
        return dataframe

    def populate_entry_trend(self, dataframe: pd.DataFrame, metadata: dict) -> pd.DataFrame:
        # Bullish MACD crossover below zero line while price & EMA50 are above EMA200
        dataframe.loc[
            (dataframe["close"] > dataframe["ema200"])
            & (dataframe["ema50"] > dataframe["ema200"])
            & (dataframe["macd"] < 0)
            & (dataframe["macd"] > dataframe["macd_signal"])
            & (dataframe["macd"].shift(1) <= dataframe["macd_signal"].shift(1))
            & (dataframe["volume"] > 0),
            "enter_long",
        ] = 1
        # Bearish MACD crossover above zero line while price & EMA50 are below EMA200
        dataframe.loc[
            (dataframe["close"] < dataframe["ema200"])
            & (dataframe["ema50"] < dataframe["ema200"])
            & (dataframe["macd"] > 0)
            & (dataframe["macd"] < dataframe["macd_signal"])
            & (dataframe["macd"].shift(1) >= dataframe["macd_signal"].shift(1))
            & (dataframe["volume"] > 0),
            "enter_short",
        ] = 1
        return dataframe

    def populate_exit_trend(self, dataframe: pd.DataFrame, metadata: dict) -> pd.DataFrame:
        dataframe.loc[
            (dataframe["macd"] < dataframe["macd_signal"])
            & (dataframe["macd"].shift(1) >= dataframe["macd_signal"].shift(1)),
            "exit_long",
        ] = 1
        dataframe.loc[
            (dataframe["macd"] > dataframe["macd_signal"])
            & (dataframe["macd"].shift(1) <= dataframe["macd_signal"].shift(1)),
            "exit_short",
        ] = 1
        return dataframe
