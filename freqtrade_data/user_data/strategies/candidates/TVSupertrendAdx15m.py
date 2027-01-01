"""TradingView Supertrend + ADX + EMA200 Regime Trend Strategy (15m, Binance Futures)."""

from __future__ import annotations

import numpy as np
import pandas as pd

try:
    from modules.quant.base_strategy import QuantXBaseStrategy
except ImportError:  # Inside Freqtrade Docker container
    from quantx_base_strategy import QuantXBaseStrategy  # type: ignore


class TVSupertrendAdx15m(QuantXBaseStrategy):
    """Causal Supertrend direction flip confirmed by ADX trend strength and EMA200 regime."""

    TV_SOURCE: str = "TradingView: Supertrend + ADX Regime Filter"
    ALPHA_FAMILY: str = "Trend"
    HYPOTHESIS: str = "Supertrend flip aligned with EMA200 bias and ADX > 22 filters choppy whipsaws on 15m crypto futures."

    timeframe: str = "15m"
    can_short: bool = True
    stoploss: float = -0.035
    minimal_roi = {"0": 0.08, "120": 0.04, "360": 0.015}
    startup_candle_count: int = 220

    atr_period: int = 10
    atr_multiplier: float = 3.0
    adx_period: int = 14
    adx_threshold: float = 22.0

    def populate_indicators(self, dataframe: pd.DataFrame, metadata: dict) -> pd.DataFrame:
        high = dataframe["high"]
        low = dataframe["low"]
        close = dataframe["close"]
        prev_close = close.shift(1)

        # True Range & Wilder ATR (causal)
        tr = pd.concat(
            [(high - low), (high - prev_close).abs(), (low - prev_close).abs()],
            axis=1,
        ).max(axis=1)
        atr = tr.ewm(alpha=1.0 / self.atr_period, adjust=False).mean()
        dataframe["atr"] = atr

        # Causal Supertrend recursion
        hl2 = (high + low) * 0.5
        basic_ub = (hl2 + self.atr_multiplier * atr).to_numpy(dtype=float)
        basic_lb = (hl2 - self.atr_multiplier * atr).to_numpy(dtype=float)
        c_arr = close.to_numpy(dtype=float)
        n = len(c_arr)

        final_ub = np.copy(basic_ub)
        final_lb = np.copy(basic_lb)
        st_dir = np.ones(n, dtype=np.int8)

        for i in range(1, n):
            if np.isnan(final_ub[i - 1]):
                final_ub[i] = basic_ub[i]
                final_lb[i] = basic_lb[i]
                continue
            final_ub[i] = basic_ub[i] if (basic_ub[i] < final_ub[i - 1] or c_arr[i - 1] > final_ub[i - 1]) else final_ub[i - 1]
            final_lb[i] = basic_lb[i] if (basic_lb[i] > final_lb[i - 1] or c_arr[i - 1] < final_lb[i - 1]) else final_lb[i - 1]

            if st_dir[i - 1] == -1 and c_arr[i] > final_ub[i]:
                st_dir[i] = 1
            elif st_dir[i - 1] == 1 and c_arr[i] < final_lb[i]:
                st_dir[i] = -1
            else:
                st_dir[i] = st_dir[i - 1]

        dataframe["st_dir"] = st_dir
        dataframe["ema200"] = close.ewm(span=200, adjust=False).mean()

        # Causal ADX(14)
        up_move = high.diff()
        down_move = -low.diff()
        plus_dm = pd.Series(np.where((up_move > down_move) & (up_move > 0), up_move, 0.0), index=dataframe.index)
        minus_dm = pd.Series(np.where((down_move > up_move) & (down_move > 0), down_move, 0.0), index=dataframe.index)
        atr_adx = tr.ewm(alpha=1.0 / self.adx_period, adjust=False).mean().replace(0, np.nan)
        plus_di = 100.0 * plus_dm.ewm(alpha=1.0 / self.adx_period, adjust=False).mean() / atr_adx
        minus_di = 100.0 * minus_dm.ewm(alpha=1.0 / self.adx_period, adjust=False).mean() / atr_adx
        dx = 100.0 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan)
        dataframe["adx"] = dx.ewm(alpha=1.0 / self.adx_period, adjust=False).mean()
        return dataframe

    def populate_entry_trend(self, dataframe: pd.DataFrame, metadata: dict) -> pd.DataFrame:
        dataframe.loc[
            (dataframe["st_dir"] == 1)
            & (dataframe["st_dir"].shift(1) == -1)
            & (dataframe["close"] > dataframe["ema200"])
            & (dataframe["adx"] > self.adx_threshold)
            & (dataframe["volume"] > 0),
            "enter_long",
        ] = 1
        dataframe.loc[
            (dataframe["st_dir"] == -1)
            & (dataframe["st_dir"].shift(1) == 1)
            & (dataframe["close"] < dataframe["ema200"])
            & (dataframe["adx"] > self.adx_threshold)
            & (dataframe["volume"] > 0),
            "enter_short",
        ] = 1
        return dataframe

    def populate_exit_trend(self, dataframe: pd.DataFrame, metadata: dict) -> pd.DataFrame:
        dataframe.loc[dataframe["st_dir"] == -1, "exit_long"] = 1
        dataframe.loc[dataframe["st_dir"] == 1, "exit_short"] = 1
        return dataframe
