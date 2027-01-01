"""Pluggable Ports (Python Protocols) for QuantX Hexagonal Architecture."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional, Protocol, runtime_checkable

from shared.contracts import (
    BalanceSnapshotRecord,
    CashEventRecord,
    ExecutionRecord,
    ImportBatch,
    PortfolioSnapshotItem,
)


@runtime_checkable
class StatementImporter(Protocol):
    """Module 1 Port: parse an institution's statement file into canonical records."""

    institution: str

    def can_handle(self, file_path: Path) -> bool: ...

    def parse(self, file_path: Path, password: Optional[str] = None) -> ImportBatch: ...


@runtime_checkable
class LedgerRepo(Protocol):
    """Module 1 Port: persistence abstraction for PMS tables."""

    def init_schema(self) -> None: ...

    def insert_executions(self, records: list[ExecutionRecord]) -> int: ...

    def insert_cash_events(self, records: list[CashEventRecord]) -> int: ...

    def upsert_balance_snapshots(self, records: list[BalanceSnapshotRecord]) -> int: ...

    def list_executions(
        self, account: Optional[str] = None, currency: Optional[str] = None
    ) -> list[ExecutionRecord]: ...

    def list_cash_events(
        self, account: Optional[str] = None, currency: Optional[str] = None
    ) -> list[CashEventRecord]: ...

    def list_balance_snapshots(
        self, account: Optional[str] = None
    ) -> list[BalanceSnapshotRecord]: ...

    def update_snapshot_official_qty(
        self, snapshot_id: int, official_qty: str
    ) -> Optional[BalanceSnapshotRecord]: ...


@runtime_checkable
class PortfolioQueryPort(Protocol):
    """Read-only contract exposed by Module 1 to Module 2."""

    def get_portfolio_snapshot(self) -> list[PortfolioSnapshotItem]: ...


@runtime_checkable
class NewsAndQuotePort(Protocol):
    """Module 2 Port: market quotes and news fetcher (implemented in P2)."""

    def fetch_recent_news(self, symbols: list[str], hours: int = 24) -> list[dict[str, Any]]: ...

    def fetch_latest_quotes(self, items: list[PortfolioSnapshotItem]) -> dict[str, dict[str, Any]]: ...


@runtime_checkable
class LLMClientPort(Protocol):
    """Module 2 Port: OpenAI-compatible reasoning client (implemented in P2)."""

    def generate_json(self, system_prompt: str, user_prompt: str, schema: dict[str, Any]) -> dict[str, Any]: ...


@runtime_checkable
class NotifierPort(Protocol):
    """Shared Port: notification & alert delivery (Web default, Telegram/Feishu plug-in)."""

    def notify(self, level: str, title: str, message: str) -> None: ...


@runtime_checkable
class QuantEnginePort(Protocol):
    """Module 3 Port: quantitative execution engine adapter (Freqtrade in P1)."""

    def health_check(self) -> dict[str, Any]: ...

    def stop_buy(self) -> bool: ...

    def force_exit_all(self) -> bool: ...
