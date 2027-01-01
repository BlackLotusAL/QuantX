"""Intentional lookahead strategy fixture used only by automated Gate 1 unit tests."""

from __future__ import annotations

from modules.quant.base_strategy import QuantXBaseStrategy


class BadLookaheadDemo(QuantXBaseStrategy):
    timeframe: str = "5m"
    stoploss: float = -0.03

    def populate_indicators(self, dataframe, metadata: dict):
        # Intentional lookahead bias: peeking at next candle's close!
        dataframe["future_close"] = dataframe["close"].shift(-1)
        return dataframe

    def populate_entry_trend(self, dataframe, metadata: dict):
        dataframe.loc[dataframe["future_close"] > dataframe["close"], "enter_long"] = 1
        return dataframe
