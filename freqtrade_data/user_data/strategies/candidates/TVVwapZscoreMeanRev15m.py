"""TradingView Rolling VWAP Z-Score Mean Reversion Strategy (15m, Binance Futures)."""

from __future__ import annotations

import numpy as np
import pandas as pd

try:
    from modules.quant.base_strategy import QuantXBaseStrategy
except ImportError:
    from quantx_base_strategy import QuantXBaseStrategy  # type: ignore


class TVVwapZscoreMeanRev15m(QuantXBaseStrategy):
    """Rolling 24h VWAP Z-Score reversion with RSI confirmation for 15m crypto perpetuals."""

    TV_SOURCE: str = "TradingView: Rolling VWAP Standard Deviation Bands / Z-Score"
    ALPHA_FAMILY: str = "MeanReversion"
    HYPOTHESIS: str = "Extreme +/-2.2 sigma deviations from 24h volume-weighted fair value tend to mean-revert in liquid perpetuals."

    timeframe: str = "15m"
    can_short: bool = True
    stoploss: float = -0.028
    minimal_roi = {"0": 0.04, "120": 0.02, "360": 0.008}
    startup_candle_count: int = 120

    vwap_window: int = 96  # 24 hours at 15m bars
    z_entry: float = 2.2
    rsi_period: int = 14

    def populate_indicators(self, dataframe: pd.DataFrame, metadata: dict) -> pd.DataFrame:
        typical = (dataframe["high"] + dataframe["low"] + dataframe["close"]) / 3.0
        vol = dataframe["volume"].replace(0, np.nan)
        pv_sum = (typical * dataframe["volume"]).rolling(self.vwap_window).sum()
        v_sum = vol.rolling(self.vwap_window).sum()
        r_vwap = pv_sum / v_sum

        dev = dataframe["close"] - r_vwap
        dev_std = dev.rolling(self.vwap_window).std(ddof=0).replace(0, np.nan)
        dataframe["r_vwap"] = r_vwap
        dataframe["vwap_z"] = dev / dev_std

        delta = dataframe["close"].diff()
        gain = delta.clip(lower=0.0).ewm(alpha=1.0 / self.rsi_period, adjust=False).mean()
        loss = (-delta).clip(lower=0.0).ewm(alpha=1.0 / self.rsi_period, adjust=False).mean().replace(0, np.nan)
        dataframe["rsi"] = 100.0 - (100.0 / (1.0 + gain / loss))
        return dataframe

    def populate_entry_trend(self, dataframe: pd.DataFrame, metadata: dict) -> pd.DataFrame:
        dataframe.loc[
            (dataframe["vwap_z"].shift(1) < -self.z_entry)
            & (dataframe["vwap_z"] > dataframe["vwap_z"].shift(1))
            & (dataframe["rsi"] < 35.0)
            & (dataframe["volume"] > 0),
            "enter_long",
        ] = 1
        dataframe.loc[
            (dataframe["vwap_z"].shift(1) > self.z_entry)
            & (dataframe["vwap_z"] < dataframe["vwap_z"].shift(1))
            & (dataframe["rsi"] > 65.0)
            & (dataframe["volume"] > 0),
            "enter_short",
        ] = 1
        return dataframe

    def populate_exit_trend(self, dataframe: pd.DataFrame, metadata: dict) -> pd.DataFrame:
        dataframe.loc[dataframe["vwap_z"] >= 0.0, "exit_long"] = 1
        dataframe.loc[dataframe["vwap_z"] <= 0.0, "exit_short"] = 1
        return dataframe
