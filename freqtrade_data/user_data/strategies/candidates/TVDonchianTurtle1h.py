"""TradingView Donchian Turtle 20/10 Channel Breakout Strategy (1h, Binance Futures)."""

from __future__ import annotations

import pandas as pd

try:
    from modules.quant.base_strategy import QuantXBaseStrategy
except ImportError:
    from quantx_base_strategy import QuantXBaseStrategy  # type: ignore


class TVDonchianTurtle1h(QuantXBaseStrategy):
    """Classic Turtle 20-bar Donchian breakout with 10-bar exit channel and volume expansion."""

    TV_SOURCE: str = "TradingView: Donchian Channels / Turtle Traders 20-10"
    ALPHA_FAMILY: str = "Breakout"
    HYPOTHESIS: str = "1h structural breakouts above prior 20-bar highs (with volume expansion) capture crypto fat-tail trends."

    timeframe: str = "1h"
    can_short: bool = True
    stoploss: float = -0.045
    minimal_roi = {"0": 0.15, "720": 0.08, "1440": 0.04}
    startup_candle_count: int = 80

    entry_window: int = 20
    exit_window: int = 10

    def populate_indicators(self, dataframe: pd.DataFrame, metadata: dict) -> pd.DataFrame:
        # Strictly shift(1) prior channels so current bar compares against completed history only
        dataframe["dc_high_entry"] = dataframe["high"].rolling(self.entry_window).max().shift(1)
        dataframe["dc_low_entry"] = dataframe["low"].rolling(self.entry_window).min().shift(1)
        dataframe["dc_high_exit"] = dataframe["high"].rolling(self.exit_window).max().shift(1)
        dataframe["dc_low_exit"] = dataframe["low"].rolling(self.exit_window).min().shift(1)

        dataframe["ema50"] = dataframe["close"].ewm(span=50, adjust=False).mean()
        dataframe["vol_ma20"] = dataframe["volume"].rolling(20).mean()
        return dataframe

    def populate_entry_trend(self, dataframe: pd.DataFrame, metadata: dict) -> pd.DataFrame:
        dataframe.loc[
            (dataframe["close"] > dataframe["dc_high_entry"])
            & (dataframe["close"] > dataframe["ema50"])
            & (dataframe["volume"] > dataframe["vol_ma20"] * 1.1)
            & (dataframe["volume"] > 0),
            "enter_long",
        ] = 1
        dataframe.loc[
            (dataframe["close"] < dataframe["dc_low_entry"])
            & (dataframe["close"] < dataframe["ema50"])
            & (dataframe["volume"] > dataframe["vol_ma20"] * 1.1)
            & (dataframe["volume"] > 0),
            "enter_short",
        ] = 1
        return dataframe

    def populate_exit_trend(self, dataframe: pd.DataFrame, metadata: dict) -> pd.DataFrame:
        dataframe.loc[dataframe["close"] < dataframe["dc_low_exit"], "exit_long"] = 1
        dataframe.loc[dataframe["close"] > dataframe["dc_high_exit"], "exit_short"] = 1
        return dataframe
