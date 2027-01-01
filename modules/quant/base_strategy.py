"""QuantXBaseStrategy: mandatory base class enforcing <= 2% single-trade risk cap.

- No hard leverage cap (user may configure any futures leverage).
- Enforces single-trade max stop-loss risk <= 2.0% of current Binance quant equity.
- Works natively inside Freqtrade (`IStrategy`) and standalone in QuantX unit tests.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any, Optional

try:
    from freqtrade.strategy import IStrategy as _BaseStrategy  # type: ignore
except ImportError:
    class _BaseStrategy:  # pragma: no cover - lightweight fallback outside Freqtrade venv
        wallets: Any = None
        stoploss: float = -0.05
        timeframe: str = "5m"


MAX_SINGLE_TRADE_RISK_PCT = Decimal("0.02")  # Hard 2.0% single-trade risk cap
VALID_TIMEFRAMES = {"5m", "15m", "30m", "1h", "2h", "4h", "6h", "8h", "12h", "1d"}


def compute_max_stake_for_risk(
    total_equity: Decimal,
    stoploss_ratio: Decimal,
    leverage: Decimal = Decimal("1"),
    max_risk_pct: Decimal = MAX_SINGLE_TRADE_RISK_PCT,
) -> Decimal:
    """Compute maximum allowed margin stake so hitting stoploss loses <= max_risk_pct * total_equity.

    Formula:
      Position Notional = MarginStake * Leverage
      Loss at Stoploss  = Position Notional * |stoploss_ratio| <= total_equity * max_risk_pct
      => MarginStake <= (total_equity * max_risk_pct) / (|stoploss_ratio| * max(Leverage, 1))
    """
    if total_equity <= 0:
        return Decimal("0")
    stop_dist = abs(stoploss_ratio)
    if stop_dist <= 0:
        return Decimal("0")
    eff_lev = leverage if leverage > Decimal("1") else Decimal("1")
    max_risk_amount = total_equity * max_risk_pct
    return max_risk_amount / (stop_dist * eff_lev)


class QuantXBaseStrategy(_BaseStrategy):
    """All QuantX Binance Freqtrade strategies MUST inherit from this class."""

    INTERFACE_VERSION = 3
    can_short: bool = True
    timeframe: str = "5m"
    stoploss: float = -0.03  # Subclasses must keep a strict negative stoploss
    max_single_trade_risk_pct: float = float(MAX_SINGLE_TRADE_RISK_PCT)

    def custom_stake_amount(
        self,
        pair: str,
        current_time: datetime,
        current_rate: float,
        proposed_stake: float,
        min_stake: Optional[float],
        max_stake: float,
        leverage: float,
        entry_tag: Optional[str],
        side: str,
        **kwargs: Any,
    ) -> float:
        """Pre-trade hard risk gate: clamp stake so max stop-loss loss <= 2% of equity."""
        total_equity = self._get_total_stake_equity(fallback=max_stake)
        cap = compute_max_stake_for_risk(
            total_equity=Decimal(str(total_equity)),
            stoploss_ratio=Decimal(str(self.stoploss)),
            leverage=Decimal(str(leverage or 1.0)),
            max_risk_pct=Decimal(str(min(self.max_single_trade_risk_pct, float(MAX_SINGLE_TRADE_RISK_PCT)))),
        )
        allowed = min(float(cap), float(proposed_stake), float(max_stake))
        if min_stake is not None and allowed < float(min_stake):
            return 0.0
        return max(0.0, allowed)

    def _get_total_stake_equity(self, fallback: float) -> float:
        wallets = getattr(self, "wallets", None)
        if wallets is not None and hasattr(wallets, "get_total_stake_amount"):
            try:
                val = float(wallets.get_total_stake_amount())
                if val > 0:
                    return val
            except Exception:
                pass
        return max(0.0, float(fallback))
