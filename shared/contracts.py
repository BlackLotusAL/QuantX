"""Shared cross-module data contracts (Single Source of Truth)."""

from __future__ import annotations

from decimal import Decimal
from enum import Enum
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


class ExecutionSide(str, Enum):
    BUY = "BUY"
    SELL = "SELL"
    LONG_OPEN = "LONG_OPEN"
    LONG_CLOSE = "LONG_CLOSE"
    SHORT_OPEN = "SHORT_OPEN"
    SHORT_CLOSE = "SHORT_CLOSE"


class CashEventType(str, Enum):
    DEPOSIT = "DEPOSIT"
    WITHDRAW = "WITHDRAW"
    INTERNAL_TRANSFER = "INTERNAL_TRANSFER"
    FUNDING_FEE = "FUNDING_FEE"
    DIVIDEND = "DIVIDEND"
    INTEREST = "INTEREST"
    STAKING = "STAKING"
    FEE = "FEE"
    REALIZED_PNL = "REALIZED_PNL"


class SnapshotStatus(str, Enum):
    OK = "OK"
    ALERT = "ALERT"


class ExecutionRecord(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    id: Optional[int] = None
    account: str
    symbol: str
    asset_name: str = ""
    market: str
    currency: str
    side: ExecutionSide
    qty: Decimal
    price: Decimal
    fee: Decimal = Decimal("0")
    fee_currency: str = ""
    realized_pnl: Decimal = Decimal("0")
    traded_at: str
    dedup_hash: str
    external_id: str = ""


class CashEventRecord(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    id: Optional[int] = None
    account: str
    currency: str
    event_type: CashEventType
    amount: Decimal
    occurred_at: str
    dedup_hash: str
    external_id: str = ""
    note: str = ""


class BalanceSnapshotRecord(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    id: Optional[int] = None
    account: str
    symbol_or_cash: str
    asset_name: str = ""
    currency: str
    official_qty: Decimal
    computed_qty: Decimal = Decimal("0")
    diff: Decimal = Decimal("0")
    reference_price: Decimal = Decimal("1")
    market_value: Decimal = Decimal("0")
    snapshot_date: str
    status: SnapshotStatus = SnapshotStatus.OK


class ImportBatch(BaseModel):
    """Output produced by any StatementImporter."""

    institution: str
    source_file: str
    executions: list[ExecutionRecord] = Field(default_factory=list)
    cash_events: list[CashEventRecord] = Field(default_factory=list)
    balance_snapshots: list[BalanceSnapshotRecord] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    diagnostics: dict[str, str | int | float] = Field(default_factory=dict)


class ImportSummary(BaseModel):
    institution: str
    source_file: str
    executions_parsed: int = 0
    executions_inserted: int = 0
    cash_events_parsed: int = 0
    cash_events_inserted: int = 0
    snapshots_upserted: int = 0
    snapshot_alerts: int = 0
    warnings: list[str] = Field(default_factory=list)
    diagnostics: dict[str, str | int | float] = Field(default_factory=dict)


class HoldingView(BaseModel):
    account: str
    symbol: str
    asset_name: str = ""
    market: str
    currency: str
    qty: str
    avg_cost: str
    reference_price: str
    market_value: str
    cost_basis: str
    unrealized_pnl: str
    unrealized_pnl_pct: str
    realized_pnl: str
    total_fees: str
    group_weight_pct: str
    snapshot_date: Optional[str] = None
    assertion_status: Literal["OK", "ALERT", "UNVERIFIED"] = "UNVERIFIED"


class CurrencyGroupView(BaseModel):
    currency: str
    accounts: list[str]
    holdings_market_value: str
    cash_balance: str
    total_assets: str
    net_deposit: str
    realized_pnl: str
    unrealized_pnl: str
    yield_and_funding: str
    cumulative_pnl: str
    cumulative_return_pct: str
    alert_count: int = 0


class PortfolioSnapshotItem(BaseModel):
    """Strict privacy-by-schema contract exposed from Module 1 to Module 2.

    Contains ZERO PII, ZERO account numbers, and ZERO absolute capital totals.
    """

    account: str
    symbol: str
    market: str
    currency: str
    avg_cost: str
    reference_price: str
    unrealized_pnl_pct: str
    group_weight_pct: str


class ZABankHoldingDraft(BaseModel):
    symbol: str
    name: str
    market: str
    currency: str
    opening_qty: str
    closing_qty: str
    reference_price: str
    market_value: str
    hkd_equivalent: str = "0"


class ZABankTradeDraft(BaseModel):
    trade_date: str
    settlement_date: str = ""
    symbol: str
    market: str
    currency: str
    side: Literal["BUY", "SELL"]
    qty: str
    price: str
    fee: str = "0"
    amount: str


class ZABankPrefillPayload(BaseModel):
    source_file: str
    period_start: str
    period_end: str
    statement_date: str
    official_total_hkd: str
    computed_total_hkd: str
    total_hkd_diff: str
    holdings: list[ZABankHoldingDraft] = Field(default_factory=list)
    trades: list[ZABankTradeDraft] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


# ==================== MODULE 2: TRADE PLAN CONTRACTS (P2) ====================

class PlanAction(str, Enum):
    BUY = "BUY"
    ADD = "ADD"
    HOLD = "HOLD"
    TRIM = "TRIM"
    EXIT = "EXIT"


class PlanStatus(str, Enum):
    PENDING = "PENDING"
    ADOPTED = "ADOPTED"
    REJECTED = "REJECTED"


class PlanOutcomeTag(str, Enum):
    HIT = "HIT"
    STOPPED = "STOPPED"
    MISSED = "MISSED"
    AVOIDED = "AVOIDED"


class PlanReasonItem(BaseModel):
    point: str
    source_url: str = ""
    source_name: str = ""
    published_at: str = ""


class TradePlanItem(BaseModel):
    """Canonical structured Trade Plan stored in `plan_items` (zero execution logic)."""

    id: str
    created_at: str
    venue: Literal["Binance", "OKX", "ZA Bank", "东方财富", "蚂蚁基金"]
    target_symbol: str
    asset_name: str = ""
    currency: str
    action: PlanAction
    reference_price: str
    suggested_position_pct: float
    stop_loss_price: str
    take_profit_price: str
    bull_reasons: list[PlanReasonItem] = Field(default_factory=list)
    bear_reasons: list[PlanReasonItem] = Field(default_factory=list)
    invalidation_condition: str
    status: PlanStatus = PlanStatus.PENDING
    decision_note: str = ""
    outcome_tag: Optional[PlanOutcomeTag] = None
    outcome_note: str = ""
    updated_at: str = ""
