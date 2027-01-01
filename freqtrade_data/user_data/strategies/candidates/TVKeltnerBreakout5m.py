"""TradingView Keltner Channel + Volume Surge Breakout Strategy (5m, Binance Futures)."""

from __future__ import annotations

import numpy as np
import pandas as pd

try:
    from modules.quant.base_strategy import QuantXBaseStrategy
except ImportError:
    from quantx_base_strategy import QuantXBaseStrategy  # type: ignore


class TVKeltnerBreakout5m(QuantXBaseStrategy):
    """5m Keltner Channel breakout confirmed by positive EMA slope and volume Z-score surge."""

    TV_SOURCE: str = "TradingView: Keltner Channel Breakout + Volume Z-Score"
    ALPHA_FAMILY: str = "Breakout"
    HYPOTHESIS: str = "5m breaks outside Keltner Channel backed by 1.5-sigma volume surge capture institutional momentum bursts."

    timeframe: str = "5m"
    can_short: bool = True
    stoploss: float = -0.025
    minimal_roi = {"0": 0.045, "45": 0.02, "120": 0.008}
    startup_candle_count: int = 80

    kc_period: int = 20
    kc_mult: float = 2.0

    def populate_indicators(self, dataframe: pd.DataFrame, metadata: dict) -> pd.DataFrame:
        high = dataframe["high"]
        low = dataframe["low"]
        close = dataframe["close"]
        prev_close = close.shift(1)

        tr = pd.concat(
            [(high - low), (high - prev_close).abs(), (low - prev_close).abs()],
            axis=1,
        ).max(axis=1)
        atr = tr.ewm(alpha=1.0 / self.kc_period, adjust=False).mean()
        ema20 = close.ewm(span=self.kc_period, adjust=False).mean()

        dataframe["kc_mid"] = ema20
        dataframe["kc_upper"] = (ema20 + self.kc_mult * atr).shift(1)
        dataframe["kc_lower"] = (ema20 - self.kc_mult * atr).shift(1)
        dataframe["ema50"] = close.ewm(span=50, adjust=False).mean()

        vol_ma = dataframe["volume"].rolling(30).mean()
        vol_std = dataframe["volume"].rolling(30).std(ddof=0).replace(0, np.nan)
        dataframe["vol_z"] = (dataframe["volume"] - vol_ma) / vol_std
        return dataframe

    def populate_entry_trend(self, dataframe: pd.DataFrame, metadata: dict) -> pd.DataFrame:
        dataframe.loc[
            (dataframe["close"] > dataframe["kc_upper"])
            & (dataframe["kc_mid"] > dataframe["ema50"])
            & (dataframe["vol_z"] > 1.5)
            & (dataframe["volume"] > 0),
            "enter_long",
        ] = 1
        dataframe.loc[
            (dataframe["close"] < dataframe["kc_lower"])
            & (dataframe["kc_mid"] < dataframe["ema50"])
            & (dataframe["vol_z"] > 1.5)
            & (dataframe["volume"] > 0),
            "enter_short",
        ] = 1
        return dataframe

    def populate_exit_trend(self, dataframe: pd.DataFrame, metadata: dict) -> pd.DataFrame:
        dataframe.loc[dataframe["close"] < dataframe["kc_mid"], "exit_long"] = 1
        dataframe.loc[dataframe["close"] > dataframe["kc_mid"], "exit_short"] = 1
        return dataframe
