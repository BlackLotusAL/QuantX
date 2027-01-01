"""TradingView Bollinger Bands + RSI Mean Reversion Strategy (5m, Binance Futures)."""

from __future__ import annotations

import numpy as np
import pandas as pd

try:
    from modules.quant.base_strategy import QuantXBaseStrategy
except ImportError:
    from quantx_base_strategy import QuantXBaseStrategy  # type: ignore


class TVBollingerRsiMeanRev5m(QuantXBaseStrategy):
    """5m Bollinger Band stretch + RSI extreme reversion guarded by low-ADX range filter."""

    TV_SOURCE: str = "TradingView: Bollinger Bands + RSI Mean Reversion (Range Guarded)"
    ALPHA_FAMILY: str = "MeanReversion"
    HYPOTHESIS: str = "In low-trend regimes (ADX < 24), 5m overshoot beyond 2.2-sigma Bollinger + RSI extremes reverts to midline."

    timeframe: str = "5m"
    can_short: bool = True
    stoploss: float = -0.022
    minimal_roi = {"0": 0.03, "45": 0.015, "120": 0.006}
    startup_candle_count: int = 80

    bb_period: int = 20
    bb_std: float = 2.2
    rsi_period: int = 14
    adx_period: int = 14

    def populate_indicators(self, dataframe: pd.DataFrame, metadata: dict) -> pd.DataFrame:
        high = dataframe["high"]
        low = dataframe["low"]
        close = dataframe["close"]
        prev_close = close.shift(1)

        # Bollinger Bands
        mid = close.rolling(self.bb_period).mean()
        std = close.rolling(self.bb_period).std(ddof=0)
        dataframe["bb_mid"] = mid
        dataframe["bb_upper"] = mid + self.bb_std * std
        dataframe["bb_lower"] = mid - self.bb_std * std

        # Causal Wilder RSI
        delta = close.diff()
        gain = delta.clip(lower=0.0)
        loss = (-delta).clip(lower=0.0)
        avg_gain = gain.ewm(alpha=1.0 / self.rsi_period, adjust=False).mean()
        avg_loss = loss.ewm(alpha=1.0 / self.rsi_period, adjust=False).mean().replace(0, np.nan)
        rs = avg_gain / avg_loss
        dataframe["rsi"] = 100.0 - (100.0 / (1.0 + rs))

        # Causal ADX filter to avoid fading runaway trends
        tr = pd.concat(
            [(high - low), (high - prev_close).abs(), (low - prev_close).abs()],
            axis=1,
        ).max(axis=1)
        up_move = high.diff()
        down_move = -low.diff()
        plus_dm = pd.Series(np.where((up_move > down_move) & (up_move > 0), up_move, 0.0), index=dataframe.index)
        minus_dm = pd.Series(np.where((down_move > up_move) & (down_move > 0), down_move, 0.0), index=dataframe.index)
        atr = tr.ewm(alpha=1.0 / self.adx_period, adjust=False).mean().replace(0, np.nan)
        pdi = 100.0 * plus_dm.ewm(alpha=1.0 / self.adx_period, adjust=False).mean() / atr
        mdi = 100.0 * minus_dm.ewm(alpha=1.0 / self.adx_period, adjust=False).mean() / atr
        dx = 100.0 * (pdi - mdi).abs() / (pdi + mdi).replace(0, np.nan)
        dataframe["adx"] = dx.ewm(alpha=1.0 / self.adx_period, adjust=False).mean()
        return dataframe

    def populate_entry_trend(self, dataframe: pd.DataFrame, metadata: dict) -> pd.DataFrame:
        # Enter on bar closing back inside band after extreme stretch
        dataframe.loc[
            (dataframe["close"].shift(1) < dataframe["bb_lower"].shift(1))
            & (dataframe["close"] > dataframe["bb_lower"])
            & (dataframe["rsi"].shift(1) < 28.0)
            & (dataframe["adx"] < 24.0)
            & (dataframe["volume"] > 0),
            "enter_long",
        ] = 1
        dataframe.loc[
            (dataframe["close"].shift(1) > dataframe["bb_upper"].shift(1))
            & (dataframe["close"] < dataframe["bb_upper"])
            & (dataframe["rsi"].shift(1) > 72.0)
            & (dataframe["adx"] < 24.0)
            & (dataframe["volume"] > 0),
            "enter_short",
        ] = 1
        return dataframe

    def populate_exit_trend(self, dataframe: pd.DataFrame, metadata: dict) -> pd.DataFrame:
        dataframe.loc[dataframe["close"] >= dataframe["bb_mid"], "exit_long"] = 1
        dataframe.loc[dataframe["close"] <= dataframe["bb_mid"], "exit_short"] = 1
        return dataframe
