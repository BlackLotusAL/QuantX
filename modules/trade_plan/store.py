"""SQLite persistence layer for Module 2 (`plan_*` tables only; strictly decoupled from pms_* / quant_*)."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from shared.contracts import (
    PlanAction,
    PlanOutcomeTag,
    PlanReasonItem,
    PlanStatus,
    TradePlanItem,
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class SQLiteTradePlanStore:
    """Persistent repository for `plan_items` in the shared QuantX SQLite database."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        return conn

    def init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS plan_items (
                    id TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    venue TEXT NOT NULL,
                    target_symbol TEXT NOT NULL,
                    asset_name TEXT NOT NULL DEFAULT '',
                    currency TEXT NOT NULL,
                    action TEXT NOT NULL,
                    reference_price TEXT NOT NULL,
                    suggested_position_pct REAL NOT NULL,
                    stop_loss_price TEXT NOT NULL,
                    take_profit_price TEXT NOT NULL,
                    bull_reasons TEXT NOT NULL,
                    bear_reasons TEXT NOT NULL,
                    invalidation_condition TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'PENDING',
                    decision_note TEXT NOT NULL DEFAULT '',
                    outcome_tag TEXT,
                    outcome_note TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_plan_items_status_created
                    ON plan_items(status, created_at DESC);
                """
            )

    @staticmethod
    def _row_to_item(row: sqlite3.Row) -> TradePlanItem:
        raw_bull = json.loads(row["bull_reasons"] or "[]")
        raw_bear = json.loads(row["bear_reasons"] or "[]")
        bull = [PlanReasonItem(**r) if isinstance(r, dict) else PlanReasonItem(point=str(r)) for r in raw_bull]
        bear = [PlanReasonItem(**r) if isinstance(r, dict) else PlanReasonItem(point=str(r)) for r in raw_bear]
        return TradePlanItem(
            id=row["id"],
            created_at=row["created_at"],
            venue=row["venue"],
            target_symbol=row["target_symbol"],
            asset_name=row["asset_name"] or "",
            currency=row["currency"],
            action=PlanAction(row["action"]),
            reference_price=row["reference_price"],
            suggested_position_pct=float(row["suggested_position_pct"]),
            stop_loss_price=row["stop_loss_price"],
            take_profit_price=row["take_profit_price"],
            bull_reasons=bull,
            bear_reasons=bear,
            invalidation_condition=row["invalidation_condition"],
            status=PlanStatus(row["status"]),
            decision_note=row["decision_note"] or "",
            outcome_tag=PlanOutcomeTag(row["outcome_tag"]) if row["outcome_tag"] else None,
            outcome_note=row["outcome_note"] or "",
            updated_at=row["updated_at"],
        )

    def insert_plans(self, plans: list[TradePlanItem]) -> list[TradePlanItem]:
        now = _utc_now_iso()
        saved: list[TradePlanItem] = []
        with self._connect() as conn:
            for item in plans:
                updated_at = item.updated_at or item.created_at or now
                conn.execute(
                    """
                    INSERT OR REPLACE INTO plan_items (
                        id, created_at, venue, target_symbol, asset_name, currency,
                        action, reference_price, suggested_position_pct,
                        stop_loss_price, take_profit_price,
                        bull_reasons, bear_reasons, invalidation_condition,
                        status, decision_note, outcome_tag, outcome_note, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        item.id,
                        item.created_at or now,
                        item.venue,
                        item.target_symbol,
                        item.asset_name,
                        item.currency,
                        item.action.value,
                        item.reference_price,
                        float(item.suggested_position_pct),
                        item.stop_loss_price,
                        item.take_profit_price,
                        json.dumps([r.model_dump() for r in item.bull_reasons], ensure_ascii=False),
                        json.dumps([r.model_dump() for r in item.bear_reasons], ensure_ascii=False),
                        item.invalidation_condition,
                        item.status.value,
                        item.decision_note,
                        item.outcome_tag.value if item.outcome_tag else None,
                        item.outcome_note,
                        updated_at,
                    ),
                )
                saved.append(item.model_copy(update={"updated_at": updated_at}))
        return saved

    def get_plan(self, plan_id: str) -> Optional[TradePlanItem]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM plan_items WHERE id = ?", (plan_id,)).fetchone()
            return self._row_to_item(row) if row else None

    def list_plans(
        self,
        status: Optional[str] = None,
        venue: Optional[str] = None,
        symbol: Optional[str] = None,
        limit: int = 100,
    ) -> list[TradePlanItem]:
        sql = "SELECT * FROM plan_items WHERE 1=1"
        params: list[object] = []
        if status:
            sql += " AND status = ?"
            params.append(status.upper())
        if venue:
            sql += " AND venue = ?"
            params.append(venue)
        if symbol:
            sql += " AND UPPER(target_symbol) = ?"
            params.append(symbol.upper())
        sql += " ORDER BY created_at DESC LIMIT ?"
        params.append(limit)
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
            return [self._row_to_item(r) for r in rows]

    def update_decision(
        self,
        plan_id: str,
        status: PlanStatus,
        decision_note: str = "",
    ) -> Optional[TradePlanItem]:
        now = _utc_now_iso()
        with self._connect() as conn:
            cur = conn.execute(
                """
                UPDATE plan_items
                SET status = ?, decision_note = ?, updated_at = ?
                WHERE id = ?
                """,
                (status.value, decision_note, now, plan_id),
            )
            if cur.rowcount == 0:
                return None
            row = conn.execute("SELECT * FROM plan_items WHERE id = ?", (plan_id,)).fetchone()
            return self._row_to_item(row) if row else None

    def update_review(
        self,
        plan_id: str,
        outcome_tag: Optional[PlanOutcomeTag],
        outcome_note: str = "",
    ) -> Optional[TradePlanItem]:
        now = _utc_now_iso()
        with self._connect() as conn:
            cur = conn.execute(
                """
                UPDATE plan_items
                SET outcome_tag = ?, outcome_note = ?, updated_at = ?
                WHERE id = ?
                """,
                (outcome_tag.value if outcome_tag else None, outcome_note, now, plan_id),
            )
            if cur.rowcount == 0:
                return None
            row = conn.execute("SELECT * FROM plan_items WHERE id = ?", (plan_id,)).fetchone()
            return self._row_to_item(row) if row else None

    def delete_plan(self, plan_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM plan_items WHERE id = ?", (plan_id,))
            return cur.rowcount > 0

    def counts_by_status(self) -> dict[str, int]:
        counts = {"PENDING": 0, "ADOPTED": 0, "REJECTED": 0, "TOTAL": 0}
        with self._connect() as conn:
            for row in conn.execute("SELECT status, COUNT(*) AS cnt FROM plan_items GROUP BY status"):
                st = row["status"]
                if st in counts:
                    counts[st] = int(row["cnt"])
                counts["TOTAL"] += int(row["cnt"])
        return counts
