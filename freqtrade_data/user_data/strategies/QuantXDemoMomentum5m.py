"""QuantX P1 Demo Strategy (>= 5m, zero lookahead, inherits QuantXBaseStrategy 2% risk cap)."""

from __future__ import annotations

try:
    from modules.quant.base_strategy import QuantXBaseStrategy
except ImportError:  # When mounted inside Freqtrade Docker container
    from quantx_base_strategy import QuantXBaseStrategy  # type: ignore


class QuantXDemoMomentum5m(QuantXBaseStrategy):
    """Causal 5m EMA crossover + volume confirmation demo strategy for Binance Futures."""

    timeframe: str = "5m"
    stoploss: float = -0.03
    minimal_roi = {"0": 0.06, "60": 0.03, "180": 0.01}
    startup_candle_count: int = 50

    def populate_indicators(self, dataframe, metadata: dict):
        dataframe["ema_fast"] = dataframe["close"].ewm(span=12, adjust=False).mean()
        dataframe["ema_slow"] = dataframe["close"].ewm(span=26, adjust=False).mean()
        dataframe["vol_ma"] = dataframe["volume"].rolling(20).mean()
        return dataframe

    def populate_entry_trend(self, dataframe, metadata: dict):
        dataframe.loc[
            (dataframe["ema_fast"] > dataframe["ema_slow"])
            & (dataframe["ema_fast"].shift(1) <= dataframe["ema_slow"].shift(1))
            & (dataframe["volume"] > dataframe["vol_ma"]),
            "enter_long",
        ] = 1
        dataframe.loc[
            (dataframe["ema_fast"] < dataframe["ema_slow"])
            & (dataframe["ema_fast"].shift(1) >= dataframe["ema_slow"].shift(1))
            & (dataframe["volume"] > dataframe["vol_ma"]),
            "enter_short",
        ] = 1
        return dataframe

    def populate_exit_trend(self, dataframe, metadata: dict):
        dataframe.loc[dataframe["ema_fast"] < dataframe["ema_slow"], "exit_long"] = 1
        dataframe.loc[dataframe["ema_fast"] > dataframe["ema_slow"], "exit_short"] = 1
        return dataframe
