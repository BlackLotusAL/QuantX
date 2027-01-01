"""TradingView Everget Chandelier Exit Swing Strategy (4h, Binance Futures)."""

from __future__ import annotations

import numpy as np
import pandas as pd

try:
    from modules.quant.base_strategy import QuantXBaseStrategy
except ImportError:
    from quantx_base_strategy import QuantXBaseStrategy  # type: ignore


class TVChandelierExit4h(QuantXBaseStrategy):
    """Everget Chandelier Exit (Highest High / Lowest Low +/- ATR multiplier) on 4h swing bars."""

    TV_SOURCE: str = "TradingView: Everget Chandelier Exit (4h Swing)"
    ALPHA_FAMILY: str = "Trend"
    HYPOTHESIS: str = "4h ATR-anchored trailing stops drastically cut taker fee drag while riding multi-day crypto cycles."

    timeframe: str = "4h"
    can_short: bool = True
    stoploss: float = -0.06
    minimal_roi = {"0": 0.25, "2880": 0.12, "5760": 0.05}
    startup_candle_count: int = 80

    ce_length: int = 22
    ce_mult: float = 3.0

    def populate_indicators(self, dataframe: pd.DataFrame, metadata: dict) -> pd.DataFrame:
        high = dataframe["high"]
        low = dataframe["low"]
        close = dataframe["close"]
        prev_close = close.shift(1)

        tr = pd.concat(
            [(high - low), (high - prev_close).abs(), (low - prev_close).abs()],
            axis=1,
        ).max(axis=1)
        atr = tr.ewm(alpha=1.0 / self.ce_length, adjust=False).mean()

        raw_long_stop = (high.rolling(self.ce_length).max() - atr * self.ce_mult).to_numpy(dtype=float)
        raw_short_stop = (low.rolling(self.ce_length).min() + atr * self.ce_mult).to_numpy(dtype=float)
        c_arr = close.to_numpy(dtype=float)
        n = len(c_arr)

        long_stop = np.copy(raw_long_stop)
        short_stop = np.copy(raw_short_stop)
        ce_dir = np.ones(n, dtype=np.int8)

        for i in range(1, n):
            if np.isnan(long_stop[i - 1]) or np.isnan(short_stop[i - 1]):
                continue
            if c_arr[i - 1] > long_stop[i - 1]:
                long_stop[i] = max(raw_long_stop[i], long_stop[i - 1])
            if c_arr[i - 1] < short_stop[i - 1]:
                short_stop[i] = min(raw_short_stop[i], short_stop[i - 1])

            if c_arr[i] > short_stop[i - 1]:
                ce_dir[i] = 1
            elif c_arr[i] < long_stop[i - 1]:
                ce_dir[i] = -1
            else:
                ce_dir[i] = ce_dir[i - 1]

        dataframe["ce_dir"] = ce_dir
        dataframe["ema100"] = close.ewm(span=100, adjust=False).mean()
        return dataframe

    def populate_entry_trend(self, dataframe: pd.DataFrame, metadata: dict) -> pd.DataFrame:
        dataframe.loc[
            (dataframe["ce_dir"] == 1)
            & (dataframe["ce_dir"].shift(1) == -1)
            & (dataframe["volume"] > 0),
            "enter_long",
        ] = 1
        dataframe.loc[
            (dataframe["ce_dir"] == -1)
            & (dataframe["ce_dir"].shift(1) == 1)
            & (dataframe["volume"] > 0),
            "enter_short",
        ] = 1
        return dataframe

    def populate_exit_trend(self, dataframe: pd.DataFrame, metadata: dict) -> pd.DataFrame:
        dataframe.loc[dataframe["ce_dir"] == -1, "exit_long"] = 1
        dataframe.loc[dataframe["ce_dir"] == 1, "exit_short"] = 1
        return dataframe
