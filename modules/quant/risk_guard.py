"""Ultra-thin RiskGuard Daemon: enforces daily 5% drawdown Kill Switch via Freqtrade REST API."""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Optional

from modules.quant.repo import SQLiteQuantRepo
from shared.decimal_utils import ZERO, to_decimal
from shared.ports import NotifierPort, QuantEnginePort

logger = logging.getLogger("quantx.riskguard")

DEFAULT_KILL_SWITCH_PCT = Decimal("5.00")


class LogNotifier:
    """Default local NotifierPort implementation (logs + persists to RiskGuard response)."""

    def __init__(self) -> None:
        self.events: list[dict[str, str]] = []

    def notify(self, level: str, title: str, message: str) -> None:
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.events.append({"ts": ts, "level": level, "title": title, "message": message})
        logger.warning("[%s] %s: %s", level, title, message)


class RiskGuard:
    """Polls Freqtrade equity and triggers /stopbuy + /forceexit all on >= 5% daily drawdown."""

    def __init__(
        self,
        repo: SQLiteQuantRepo,
        engine: QuantEnginePort,
        kill_switch_pct: Decimal = DEFAULT_KILL_SWITCH_PCT,
        notifier: Optional[NotifierPort] = None,
    ) -> None:
        self.repo = repo
        self.engine = engine
        self.kill_switch_pct = kill_switch_pct
        self.notifier = notifier or LogNotifier()

    def check_once(
        self,
        override_equity_usdt: Optional[Decimal] = None,
        trade_date_utc: Optional[str] = None,
    ) -> dict[str, Any]:
        """Execute a single deterministic RiskGuard tick."""
        today_utc = trade_date_utc or datetime.now(timezone.utc).strftime("%Y-%m-%d")
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        if override_equity_usdt is not None:
            current_equity = to_decimal(override_equity_usdt)
        else:
            bal_fn = getattr(self.engine, "get_balance_usdt", None)
            fetched = bal_fn() if callable(bal_fn) else None
            if fetched is None:
                existing = self.repo.get_risk_state(today_utc)
                return {
                    "online": False,
                    "state": existing or self._empty_state(today_utc),
                    "actions_taken": [],
                }
            current_equity = fetched

        existing = self.repo.get_risk_state(today_utc)
        if existing is None:
            day_start = current_equity
            breaker_active = False
            triggered_at = None
        else:
            day_start = to_decimal(existing["day_start_equity_usdt"])
            if day_start <= ZERO and current_equity > ZERO:
                day_start = current_equity
            breaker_active = bool(existing["circuit_breaker_active"])
            triggered_at = existing["triggered_at"]

        drawdown_pct = ZERO
        if day_start > ZERO and current_equity < day_start:
            drawdown_pct = ((day_start - current_equity) / day_start) * Decimal("100")

        actions_taken: list[str] = []
        if drawdown_pct >= self.kill_switch_pct and not breaker_active:
            stop_ok = self.engine.stop_buy()
            exit_ok = self.engine.force_exit_all()
            actions_taken.append(f"stopbuy:{stop_ok}")
            actions_taken.append(f"forceexit_all:{exit_ok}")
            breaker_active = True
            triggered_at = now_iso
            self.notifier.notify(
                "CRITICAL",
                "QuantX RiskGuard 5% 日内熔断已触发",
                f"UTC {today_utc} 净值从 {day_start:.2f} 跌至 {current_equity:.2f}（回撤 -{drawdown_pct:.2f}% >= {self.kill_switch_pct:.2f}%），已调用 stopbuy 与 forceexit all。",
            )

        state = self.repo.upsert_risk_state(
            trade_date_utc=today_utc,
            day_start_equity_usdt=day_start,
            current_equity_usdt=current_equity,
            daily_drawdown_pct=drawdown_pct,
            circuit_breaker_active=breaker_active,
            triggered_at=triggered_at,
        )
        return {"online": True, "state": state, "actions_taken": actions_taken}

    def trigger_manual_breaker(self, trade_date_utc: Optional[str] = None) -> dict[str, Any]:
        """Manual Panic Kill Switch from UI/CLI."""
        today_utc = trade_date_utc or datetime.now(timezone.utc).strftime("%Y-%m-%d")
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        stop_ok = self.engine.stop_buy()
        exit_ok = self.engine.force_exit_all()
        existing = self.repo.get_risk_state(today_utc)
        day_start = to_decimal(existing["day_start_equity_usdt"]) if existing else ZERO
        curr = to_decimal(existing["current_equity_usdt"]) if existing else ZERO
        dd = to_decimal(existing["daily_drawdown_pct"]) if existing else ZERO
        state = self.repo.upsert_risk_state(
            trade_date_utc=today_utc,
            day_start_equity_usdt=day_start,
            current_equity_usdt=curr,
            daily_drawdown_pct=dd,
            circuit_breaker_active=True,
            triggered_at=now_iso,
        )
        self.notifier.notify("CRITICAL", "手动触发 RiskGuard 全局熔断", "已发送 stopbuy 与 forceexit all。")
        return {"state": state, "actions_taken": [f"stopbuy:{stop_ok}", f"forceexit_all:{exit_ok}"]}

    def reset_breaker(self, trade_date_utc: Optional[str] = None) -> dict[str, Any]:
        today_utc = trade_date_utc or datetime.now(timezone.utc).strftime("%Y-%m-%d")
        state = self.repo.reset_circuit_breaker(today_utc)
        if state is None:
            state = self.repo.upsert_risk_state(today_utc, ZERO, ZERO, ZERO, False, None)
        return {"state": state}

    def run_forever(self, interval_seconds: float = 5.0) -> None:
        logger.info("RiskGuard daemon started (interval=%ss, kill_switch=%s%%)", interval_seconds, self.kill_switch_pct)
        while True:
            try:
                self.check_once()
            except Exception as exc:
                logger.exception("RiskGuard tick error: %s", exc)
            time.sleep(interval_seconds)

    @staticmethod
    def _empty_state(today_utc: str) -> dict[str, Any]:
        return {
            "trade_date_utc": today_utc,
            "day_start_equity_usdt": "0",
            "current_equity_usdt": "0",
            "daily_drawdown_pct": "0.00",
            "circuit_breaker_active": False,
            "triggered_at": None,
            "updated_at": "",
        }
