"""SQLite repository owning quant_* tables exclusively (strict module isolation)."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterator, Optional

from shared.decimal_utils import ZERO, to_decimal


QUANT_SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS quant_eval_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    strategy_name TEXT NOT NULL,
    run_at TEXT NOT NULL,
    trial_index INTEGER NOT NULL,
    gate1_passed INTEGER NOT NULL,
    oos_sharpe REAL,
    oos_max_dd REAL,
    oos_trades INTEGER,
    verdict TEXT NOT NULL,
    report_json TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_quant_eval_strategy ON quant_eval_runs(strategy_name, run_at DESC);

CREATE TABLE IF NOT EXISTS quant_risk_state (
    trade_date_utc TEXT PRIMARY KEY,
    day_start_equity_usdt TEXT NOT NULL,
    current_equity_usdt TEXT NOT NULL,
    daily_drawdown_pct TEXT NOT NULL DEFAULT '0.00',
    circuit_breaker_active INTEGER NOT NULL DEFAULT 0,
    triggered_at TEXT,
    updated_at TEXT NOT NULL
);
"""


class SQLiteQuantRepo:
    """Persists quant_eval_runs and quant_risk_state without touching pms_* or plan_* tables."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.init_schema()

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def init_schema(self) -> None:
        with self._conn() as conn:
            conn.executescript(QUANT_SCHEMA_SQL)

    def next_trial_index(self, strategy_name: str) -> int:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT COALESCE(MAX(trial_index), 0) FROM quant_eval_runs WHERE strategy_name = ?",
                (strategy_name,),
            ).fetchone()
            return int(row[0]) + 1

    def record_eval_run(
        self,
        strategy_name: str,
        gate1_passed: bool,
        oos_sharpe: Optional[float],
        oos_max_dd: Optional[float],
        oos_trades: Optional[int],
        verdict: str,
        report: dict[str, Any],
    ) -> dict[str, Any]:
        run_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        trial_index = self.next_trial_index(strategy_name)
        report_json = json.dumps(report, ensure_ascii=False)
        with self._conn() as conn:
            cur = conn.execute(
                """
                INSERT INTO quant_eval_runs
                (strategy_name, run_at, trial_index, gate1_passed, oos_sharpe, oos_max_dd, oos_trades, verdict, report_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    strategy_name,
                    run_at,
                    trial_index,
                    1 if gate1_passed else 0,
                    oos_sharpe,
                    oos_max_dd,
                    oos_trades,
                    verdict,
                    report_json,
                ),
            )
            run_id = cur.lastrowid
        return {
            "id": run_id,
            "strategy_name": strategy_name,
            "run_at": run_at,
            "trial_index": trial_index,
            "gate1_passed": gate1_passed,
            "oos_sharpe": oos_sharpe,
            "oos_max_dd": oos_max_dd,
            "oos_trades": oos_trades,
            "verdict": verdict,
            "report": report,
        }

    def list_eval_runs(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM quant_eval_runs ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        out = []
        for r in rows:
            out.append(
                {
                    "id": r["id"],
                    "strategy_name": r["strategy_name"],
                    "run_at": r["run_at"],
                    "trial_index": r["trial_index"],
                    "gate1_passed": bool(r["gate1_passed"]),
                    "oos_sharpe": r["oos_sharpe"],
                    "oos_max_dd": r["oos_max_dd"],
                    "oos_trades": r["oos_trades"],
                    "verdict": r["verdict"],
                    "report": json.loads(r["report_json"]),
                }
            )
        return out

    def get_risk_state(self, trade_date_utc: Optional[str] = None) -> Optional[dict[str, Any]]:
        d = trade_date_utc or datetime.now(timezone.utc).strftime("%Y-%m-%d")
        with self._conn() as conn:
            r = conn.execute(
                "SELECT * FROM quant_risk_state WHERE trade_date_utc = ?", (d,)
            ).fetchone()
        if not r:
            return None
        return {
            "trade_date_utc": r["trade_date_utc"],
            "day_start_equity_usdt": r["day_start_equity_usdt"],
            "current_equity_usdt": r["current_equity_usdt"],
            "daily_drawdown_pct": r["daily_drawdown_pct"],
            "circuit_breaker_active": bool(r["circuit_breaker_active"]),
            "triggered_at": r["triggered_at"],
            "updated_at": r["updated_at"],
        }

    def upsert_risk_state(
        self,
        trade_date_utc: str,
        day_start_equity_usdt: Decimal,
        current_equity_usdt: Decimal,
        daily_drawdown_pct: Decimal,
        circuit_breaker_active: bool,
        triggered_at: Optional[str] = None,
    ) -> dict[str, Any]:
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO quant_risk_state
                (trade_date_utc, day_start_equity_usdt, current_equity_usdt, daily_drawdown_pct, circuit_breaker_active, triggered_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(trade_date_utc) DO UPDATE SET
                    day_start_equity_usdt = excluded.day_start_equity_usdt,
                    current_equity_usdt = excluded.current_equity_usdt,
                    daily_drawdown_pct = excluded.daily_drawdown_pct,
                    circuit_breaker_active = excluded.circuit_breaker_active,
                    triggered_at = COALESCE(excluded.triggered_at, quant_risk_state.triggered_at),
                    updated_at = excluded.updated_at
                """,
                (
                    trade_date_utc,
                    str(day_start_equity_usdt),
                    str(current_equity_usdt),
                    f"{daily_drawdown_pct:.2f}",
                    1 if circuit_breaker_active else 0,
                    triggered_at,
                    now,
                ),
            )
        return self.get_risk_state(trade_date_utc) or {}

    def reset_circuit_breaker(self, trade_date_utc: Optional[str] = None) -> Optional[dict[str, Any]]:
        d = trade_date_utc or datetime.now(timezone.utc).strftime("%Y-%m-%d")
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with self._conn() as conn:
            cur = conn.execute(
                """
                UPDATE quant_risk_state
                SET circuit_breaker_active = 0, triggered_at = NULL, updated_at = ?
                WHERE trade_date_utc = ?
                """,
                (now, d),
            )
            if cur.rowcount == 0:
                return None
        return self.get_risk_state(d)
