"""TradingView LazyBear TTM Squeeze Momentum Strategy (15m, Binance Futures)."""

from __future__ import annotations

import numpy as np
import pandas as pd

try:
    from modules.quant.base_strategy import QuantXBaseStrategy
except ImportError:
    from quantx_base_strategy import QuantXBaseStrategy  # type: ignore


class TVTtmSqueeze15m(QuantXBaseStrategy):
    """Bollinger Bands inside Keltner Channel volatility compression release + momentum histogram."""

    TV_SOURCE: str = "TradingView: LazyBear Squeeze Momentum Indicator (TTM Squeeze)"
    ALPHA_FAMILY: str = "VolatilitySqueeze"
    HYPOTHESIS: str = "Volatility compression (BB inside KC) followed by squeeze release predicts directional expansion on 15m futures."

    timeframe: str = "15m"
    can_short: bool = True
    stoploss: float = -0.03
    minimal_roi = {"0": 0.07, "90": 0.035, "240": 0.015}
    startup_candle_count: int = 80

    length: int = 20
    bb_mult: float = 2.0
    kc_mult: float = 1.5

    def populate_indicators(self, dataframe: pd.DataFrame, metadata: dict) -> pd.DataFrame:
        high = dataframe["high"]
        low = dataframe["low"]
        close = dataframe["close"]
        prev_close = close.shift(1)

        # Bollinger Bands
        basis = close.rolling(self.length).mean()
        dev = self.bb_mult * close.rolling(self.length).std(ddof=0)
        bb_upper = basis + dev
        bb_lower = basis - dev

        # Keltner Channels (True Range SMA)
        tr = pd.concat(
            [(high - low), (high - prev_close).abs(), (low - prev_close).abs()],
            axis=1,
        ).max(axis=1)
        range_ma = tr.rolling(self.length).mean()
        kc_upper = basis + range_ma * self.kc_mult
        kc_lower = basis - range_ma * self.kc_mult

        # Squeeze ON when BB is strictly inside KC
        sqz_on = (bb_lower > kc_lower) & (bb_upper < kc_upper)
        dataframe["sqz_on"] = sqz_on.astype(int)
        dataframe["sqz_recently_on"] = sqz_on.rolling(4).max().shift(1).fillna(0)

        # Causal linear-regression momentum proxy (close minus midline of Donchian & SMA)
        donchian_mid = (high.rolling(self.length).max() + low.rolling(self.length).min()) * 0.5
        val = close - (donchian_mid + basis) * 0.5

        # Rolling OLS endpoint (causal window of length)
        x = np.arange(self.length, dtype=float)
        x_mean = x.mean()
        x_var = np.sum((x - x_mean) ** 2)
        weights = (x - x_mean) / x_var
        x_end = self.length - 1 - x_mean

        def _linreg_end(arr: np.ndarray) -> float:
            slope = float(np.dot(arr, weights))
            return float(arr.mean() + slope * x_end)

        dataframe["sqz_mom"] = val.rolling(self.length).apply(_linreg_end, raw=True)
        dataframe["ema50"] = close.ewm(span=50, adjust=False).mean()
        return dataframe

    def populate_entry_trend(self, dataframe: pd.DataFrame, metadata: dict) -> pd.DataFrame:
        # Enter on squeeze release (was squeezed recently, now firing) in momentum direction
        dataframe.loc[
            (dataframe["sqz_on"] == 0)
            & (dataframe["sqz_recently_on"] >= 1)
            & (dataframe["sqz_mom"] > 0)
            & (dataframe["sqz_mom"] > dataframe["sqz_mom"].shift(1))
            & (dataframe["close"] > dataframe["ema50"])
            & (dataframe["volume"] > 0),
            "enter_long",
        ] = 1
        dataframe.loc[
            (dataframe["sqz_on"] == 0)
            & (dataframe["sqz_recently_on"] >= 1)
            & (dataframe["sqz_mom"] < 0)
            & (dataframe["sqz_mom"] < dataframe["sqz_mom"].shift(1))
            & (dataframe["close"] < dataframe["ema50"])
            & (dataframe["volume"] > 0),
            "enter_short",
        ] = 1
        return dataframe

    def populate_exit_trend(self, dataframe: pd.DataFrame, metadata: dict) -> pd.DataFrame:
        dataframe.loc[
            (dataframe["sqz_mom"] < dataframe["sqz_mom"].shift(1)) & (dataframe["sqz_mom"] < 0),
            "exit_long",
        ] = 1
        dataframe.loc[
            (dataframe["sqz_mom"] > dataframe["sqz_mom"].shift(1)) & (dataframe["sqz_mom"] > 0),
            "exit_short",
        ] = 1
        return dataframe
