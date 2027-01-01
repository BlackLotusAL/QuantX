"""SQLite WAL Ledger Repository owning pms_* tables exclusively."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from typing import Iterator, Optional

from shared.contracts import (
    BalanceSnapshotRecord,
    CashEventRecord,
    CashEventType,
    ExecutionRecord,
    ExecutionSide,
    SnapshotStatus,
)
from shared.decimal_utils import ALERT_THRESHOLD, to_decimal


SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS pms_executions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account TEXT NOT NULL,
    symbol TEXT NOT NULL,
    asset_name TEXT NOT NULL DEFAULT '',
    market TEXT NOT NULL,
    currency TEXT NOT NULL,
    side TEXT NOT NULL,
    qty TEXT NOT NULL,
    price TEXT NOT NULL,
    fee TEXT NOT NULL DEFAULT '0',
    fee_currency TEXT NOT NULL DEFAULT '',
    realized_pnl TEXT NOT NULL DEFAULT '0',
    traded_at TEXT NOT NULL,
    dedup_hash TEXT NOT NULL UNIQUE,
    external_id TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_pms_exec_acct_sym ON pms_executions(account, symbol, currency);
CREATE INDEX IF NOT EXISTS idx_pms_exec_traded_at ON pms_executions(traded_at);

CREATE TABLE IF NOT EXISTS pms_cash_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account TEXT NOT NULL,
    currency TEXT NOT NULL,
    event_type TEXT NOT NULL,
    amount TEXT NOT NULL,
    occurred_at TEXT NOT NULL,
    dedup_hash TEXT NOT NULL UNIQUE,
    external_id TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_pms_cash_acct_ccy ON pms_cash_events(account, currency);
CREATE INDEX IF NOT EXISTS idx_pms_cash_occurred ON pms_cash_events(occurred_at);

CREATE TABLE IF NOT EXISTS pms_balance_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account TEXT NOT NULL,
    symbol_or_cash TEXT NOT NULL,
    asset_name TEXT NOT NULL DEFAULT '',
    currency TEXT NOT NULL,
    official_qty TEXT NOT NULL,
    computed_qty TEXT NOT NULL DEFAULT '0',
    diff TEXT NOT NULL DEFAULT '0',
    reference_price TEXT NOT NULL DEFAULT '1',
    market_value TEXT NOT NULL DEFAULT '0',
    snapshot_date TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'OK',
    UNIQUE(account, symbol_or_cash, currency, snapshot_date)
);

CREATE INDEX IF NOT EXISTS idx_pms_snap_acct ON pms_balance_snapshots(account, snapshot_date);
"""


class SQLiteLedgerRepo:
    """SQLite implementation of LedgerRepo Protocol (owns pms_* tables only)."""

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
            conn.executescript(SCHEMA_SQL)
            # Safe additive migration for existing DBs
            for tbl in ("pms_executions", "pms_balance_snapshots"):
                cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({tbl})").fetchall()}
                if "asset_name" not in cols:
                    conn.execute(f"ALTER TABLE {tbl} ADD COLUMN asset_name TEXT NOT NULL DEFAULT ''")

    def insert_executions(self, records: list[ExecutionRecord]) -> int:
        if not records:
            return 0
        sql = """
        INSERT OR IGNORE INTO pms_executions
        (account, symbol, asset_name, market, currency, side, qty, price, fee, fee_currency, realized_pnl, traded_at, dedup_hash, external_id)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """
        rows = [
            (
                r.account,
                r.symbol,
                r.asset_name,
                r.market,
                r.currency,
                r.side.value,
                str(r.qty),
                str(r.price),
                str(r.fee),
                r.fee_currency,
                str(r.realized_pnl),
                r.traded_at,
                r.dedup_hash,
                r.external_id,
            )
            for r in records
        ]
        with self._conn() as conn:
            before = conn.total_changes
            conn.executemany(sql, rows)
            return conn.total_changes - before

    def insert_cash_events(self, records: list[CashEventRecord]) -> int:
        if not records:
            return 0
        sql = """
        INSERT OR IGNORE INTO pms_cash_events
        (account, currency, event_type, amount, occurred_at, dedup_hash, external_id, note)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """
        rows = [
            (
                r.account,
                r.currency,
                r.event_type.value,
                str(r.amount),
                r.occurred_at,
                r.dedup_hash,
                r.external_id,
                r.note,
            )
            for r in records
        ]
        with self._conn() as conn:
            before = conn.total_changes
            conn.executemany(sql, rows)
            return conn.total_changes - before

    def upsert_balance_snapshots(self, records: list[BalanceSnapshotRecord]) -> int:
        if not records:
            return 0
        sql = """
        INSERT INTO pms_balance_snapshots
        (account, symbol_or_cash, asset_name, currency, official_qty, computed_qty, diff, reference_price, market_value, snapshot_date, status)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(account, symbol_or_cash, currency, snapshot_date) DO UPDATE SET
            asset_name = CASE WHEN excluded.asset_name != '' THEN excluded.asset_name ELSE pms_balance_snapshots.asset_name END,
            official_qty = excluded.official_qty,
            computed_qty = excluded.computed_qty,
            diff = excluded.diff,
            reference_price = excluded.reference_price,
            market_value = excluded.market_value,
            status = excluded.status
        """
        rows = []
        for r in records:
            diff = r.official_qty - r.computed_qty
            status = SnapshotStatus.ALERT if abs(diff) > ALERT_THRESHOLD else SnapshotStatus.OK
            mv = r.market_value if r.market_value != Decimal("0") else (r.official_qty * r.reference_price)
            rows.append(
                (
                    r.account,
                    r.symbol_or_cash,
                    r.asset_name,
                    r.currency,
                    str(r.official_qty),
                    str(r.computed_qty),
                    str(diff),
                    str(r.reference_price),
                    str(mv),
                    r.snapshot_date,
                    status.value,
                )
            )
        with self._conn() as conn:
            conn.executemany(sql, rows)
            return len(rows)

    def list_executions(
        self,
        account: Optional[str] = None,
        currency: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> list[ExecutionRecord]:
        clauses = []
        params: list[object] = []
        if account:
            clauses.append("account = ?")
            params.append(account)
        if currency:
            clauses.append("currency = ?")
            params.append(currency)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        lim = f"LIMIT {int(limit)}" if limit else ""
        sql = f"SELECT * FROM pms_executions {where} ORDER BY traded_at ASC, id ASC {lim}"
        with self._conn() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [
            ExecutionRecord(
                id=row["id"],
                account=row["account"],
                symbol=row["symbol"],
                asset_name=row["asset_name"] if "asset_name" in row.keys() else "",
                market=row["market"],
                currency=row["currency"],
                side=ExecutionSide(row["side"]),
                qty=to_decimal(row["qty"]),
                price=to_decimal(row["price"]),
                fee=to_decimal(row["fee"]),
                fee_currency=row["fee_currency"],
                realized_pnl=to_decimal(row["realized_pnl"]),
                traded_at=row["traded_at"],
                dedup_hash=row["dedup_hash"],
                external_id=row["external_id"],
            )
            for row in rows
        ]

    def list_cash_events(
        self,
        account: Optional[str] = None,
        currency: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> list[CashEventRecord]:
        clauses = []
        params: list[object] = []
        if account:
            clauses.append("account = ?")
            params.append(account)
        if currency:
            clauses.append("currency = ?")
            params.append(currency)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        lim = f"LIMIT {int(limit)}" if limit else ""
        sql = f"SELECT * FROM pms_cash_events {where} ORDER BY occurred_at ASC, id ASC {lim}"
        with self._conn() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [
            CashEventRecord(
                id=row["id"],
                account=row["account"],
                currency=row["currency"],
                event_type=CashEventType(row["event_type"]),
                amount=to_decimal(row["amount"]),
                occurred_at=row["occurred_at"],
                dedup_hash=row["dedup_hash"],
                external_id=row["external_id"],
                note=row["note"],
            )
            for row in rows
        ]

    def list_balance_snapshots(
        self, account: Optional[str] = None
    ) -> list[BalanceSnapshotRecord]:
        where = "WHERE account = ?" if account else ""
        params = [account] if account else []
        sql = f"SELECT * FROM pms_balance_snapshots {where} ORDER BY snapshot_date DESC, account ASC, symbol_or_cash ASC"
        with self._conn() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [
            BalanceSnapshotRecord(
                id=row["id"],
                account=row["account"],
                symbol_or_cash=row["symbol_or_cash"],
                asset_name=row["asset_name"] if "asset_name" in row.keys() else "",
                currency=row["currency"],
                official_qty=to_decimal(row["official_qty"]),
                computed_qty=to_decimal(row["computed_qty"]),
                diff=to_decimal(row["diff"]),
                reference_price=to_decimal(row["reference_price"]),
                market_value=to_decimal(row["market_value"]),
                snapshot_date=row["snapshot_date"],
                status=SnapshotStatus(row["status"]),
            )
            for row in rows
        ]

    def update_snapshot_official_qty(
        self, snapshot_id: int, official_qty: str
    ) -> Optional[BalanceSnapshotRecord]:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM pms_balance_snapshots WHERE id = ?", (snapshot_id,)
            ).fetchone()
            if not row:
                return None
            new_official = to_decimal(official_qty)
            computed = to_decimal(row["computed_qty"])
            ref_price = to_decimal(row["reference_price"])
            diff = new_official - computed
            status = SnapshotStatus.ALERT if abs(diff) > ALERT_THRESHOLD else SnapshotStatus.OK
            mv = new_official * ref_price
            conn.execute(
                """
                UPDATE pms_balance_snapshots
                SET official_qty = ?, diff = ?, market_value = ?, status = ?
                WHERE id = ?
                """,
                (str(new_official), str(diff), str(mv), status.value, snapshot_id),
            )
        return BalanceSnapshotRecord(
            id=row["id"],
            account=row["account"],
            symbol_or_cash=row["symbol_or_cash"],
            currency=row["currency"],
            official_qty=new_official,
            computed_qty=computed,
            diff=diff,
            reference_price=ref_price,
            market_value=mv,
            snapshot_date=row["snapshot_date"],
            status=status,
        )

    def count_rows(self) -> dict[str, int]:
        with self._conn() as conn:
            return {
                "executions": conn.execute("SELECT COUNT(*) FROM pms_executions").fetchone()[0],
                "cash_events": conn.execute("SELECT COUNT(*) FROM pms_cash_events").fetchone()[0],
                "balance_snapshots": conn.execute("SELECT COUNT(*) FROM pms_balance_snapshots").fetchone()[0],
            }
