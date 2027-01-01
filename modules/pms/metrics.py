"""Moving Weighted Average Cost, 4-Currency Grouping (CNY/HKD/USD/USDT) & Platform Drill-Down Engine."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from typing import Optional

from shared.contracts import (
    BalanceSnapshotRecord,
    CashEventType,
    CurrencyGroupView,
    ExecutionRecord,
    ExecutionSide,
    HoldingView,
    PortfolioSnapshotItem,
    SnapshotStatus,
)
from shared.decimal_utils import ZERO, fmt_dec
from shared.ports import LedgerRepo
from shared.symbols import SYMBOL_NAME_FALLBACK, resolve_asset_name


EPSILON = Decimal("1e-8")
CANONICAL_CURRENCIES = ("CNY", "HKD", "USD", "USDT")

PLATFORM_META = {
    "eastmoney": {"id": "eastmoney", "name": "东方财富", "subtitle": "A股 · ETF · 现金", "default_ccy": "CNY"},
    "ant_fund": {"id": "ant_fund", "name": "蚂蚁基金", "subtitle": "场外公募基金", "default_ccy": "CNY"},
    "za_bank": {"id": "za_bank", "name": "众安银行 ZA Bank", "subtitle": "港股 · 美股 · 美元货基", "default_ccy": "HKD"},
    "binance": {"id": "binance", "name": "币安 Binance", "subtitle": "现货 · 永续 · 理财 · 量化", "default_ccy": "USDT"},
    "okx": {"id": "okx", "name": "欧易 OKX", "subtitle": "现货 · 永续 · 质押", "default_ccy": "USDT"},
}


def normalize_currency(ccy: str) -> str:
    u = (ccy or "").strip().upper()
    if u in ("CNY", "RMB"):
        return "CNY"
    if u == "HKD":
        return "HKD"
    if u == "USD":
        return "USD"
    return "USDT"


def account_to_platform(account: str) -> str:
    a = (account or "").lower()
    if a.startswith("binance"):
        return "binance"
    if a.startswith("okx"):
        return "okx"
    if a == "eastmoney":
        return "eastmoney"
    if a == "ant_fund":
        return "ant_fund"
    if a == "za_bank":
        return "za_bank"
    return a or "other"


@dataclass
class _PositionState:
    account: str
    symbol: str
    market: str
    currency: str
    asset_name: str = ""
    qty: Decimal = ZERO
    avg_cost: Decimal = ZERO
    realized_pnl: Decimal = ZERO
    total_fees: Decimal = ZERO
    last_price: Decimal = ZERO


class PMSAnalyticsService:
    """Computes active holdings, moving average cost, 4-currency KPIs, platform drill-downs & PortfolioSnapshot."""

    def __init__(self, repo: LedgerRepo) -> None:
        self.repo = repo

    def compute_positions(
        self, executions: list[ExecutionRecord]
    ) -> dict[tuple[str, str, str], _PositionState]:
        positions: dict[tuple[str, str, str], _PositionState] = {}
        for ex in executions:
            ccy = normalize_currency(ex.currency)
            key = (ex.account, ex.symbol, ccy)
            pos = positions.get(key)
            if pos is None:
                pos = _PositionState(
                    account=ex.account,
                    symbol=ex.symbol,
                    market=ex.market,
                    currency=ccy,
                    asset_name=ex.asset_name,
                )
                positions[key] = pos
            elif ex.asset_name and not pos.asset_name:
                pos.asset_name = ex.asset_name

            pos.last_price = ex.price
            fee_abs = abs(ex.fee)
            fee_ccy = normalize_currency(ex.fee_currency) if ex.fee_currency else ccy
            fee_in_quote = fee_abs if fee_ccy == ccy else ZERO
            pos.total_fees += fee_in_quote

            if ex.side in (ExecutionSide.BUY, ExecutionSide.LONG_OPEN):
                new_qty = pos.qty + ex.qty
                if new_qty > EPSILON:
                    total_cost = pos.qty * pos.avg_cost + ex.qty * ex.price + fee_in_quote
                    pos.avg_cost = total_cost / new_qty
                    pos.qty = new_qty
            elif ex.side in (ExecutionSide.SELL, ExecutionSide.LONG_CLOSE):
                if ex.realized_pnl != ZERO:
                    pos.realized_pnl += ex.realized_pnl - fee_in_quote
                else:
                    pos.realized_pnl += ex.qty * (ex.price - pos.avg_cost) - fee_in_quote
                pos.qty = pos.qty - ex.qty
                if pos.qty <= EPSILON:
                    pos.qty = ZERO
                    pos.avg_cost = ZERO
            elif ex.side == ExecutionSide.SHORT_OPEN:
                short_qty = abs(pos.qty)
                new_short_qty = short_qty + ex.qty
                if new_short_qty > EPSILON:
                    pos.avg_cost = (short_qty * pos.avg_cost + ex.qty * ex.price) / new_short_qty
                    pos.qty = -new_short_qty
            elif ex.side == ExecutionSide.SHORT_CLOSE:
                if ex.realized_pnl != ZERO:
                    pos.realized_pnl += ex.realized_pnl - fee_in_quote
                else:
                    pos.realized_pnl += ex.qty * (pos.avg_cost - ex.price) - fee_in_quote
                short_qty = abs(pos.qty) - ex.qty
                if short_qty <= EPSILON:
                    pos.qty = ZERO
                    pos.avg_cost = ZERO
                else:
                    pos.qty = -short_qty
        return positions

    def _latest_snapshots(
        self, snapshots: list[BalanceSnapshotRecord]
    ) -> dict[tuple[str, str, str], BalanceSnapshotRecord]:
        latest: dict[tuple[str, str, str], BalanceSnapshotRecord] = {}
        for snap in snapshots:
            ccy = normalize_currency(snap.currency)
            key = (snap.account, snap.symbol_or_cash, ccy)
            prev = latest.get(key)
            if prev is None or snap.snapshot_date >= prev.snapshot_date:
                latest[key] = snap
        return latest

    def build_overview(
        self,
        account_filter: Optional[str] = None,
        currency_filter: Optional[str] = None,
        platform_filter: Optional[str] = None,
    ) -> dict:
        all_execs = self.repo.list_executions()
        all_cash = self.repo.list_cash_events()
        all_snaps = self.repo.list_balance_snapshots()

        # Apply optional filters
        def _match_acct(acct: str) -> bool:
            if account_filter and acct != account_filter:
                return False
            if platform_filter and account_to_platform(acct) != platform_filter:
                return False
            return True

        executions = [
            e for e in all_execs
            if _match_acct(e.account) and (not currency_filter or normalize_currency(e.currency) == currency_filter)
        ]
        cash_events = [
            c for c in all_cash
            if _match_acct(c.account) and (not currency_filter or normalize_currency(c.currency) == currency_filter)
        ]
        snapshots = [
            s for s in all_snaps
            if _match_acct(s.account) and (not currency_filter or normalize_currency(s.currency) == currency_filter)
        ]

        positions = self.compute_positions(executions)
        latest_snaps = self._latest_snapshots(snapshots)

        raw_holdings: list[dict] = []
        seen_keys: set[tuple[str, str, str]] = set()
        cash_by_ccy: dict[str, Decimal] = defaultdict(lambda: ZERO)
        accounts_by_ccy: dict[str, set[str]] = defaultdict(set)
        alerts_by_ccy: dict[str, int] = defaultdict(int)

        # Track closed realized PnL even for positions with 0 active qty
        closed_realized_by_ccy: dict[str, Decimal] = defaultdict(lambda: ZERO)
        closed_realized_by_plat_ccy: dict[tuple[str, str], Decimal] = defaultdict(lambda: ZERO)

        for key, snap in latest_snaps.items():
            acct, sym, ccy = key
            accounts_by_ccy[ccy].add(acct)
            if snap.status == SnapshotStatus.ALERT:
                alerts_by_ccy[ccy] += 1
            if sym.upper() in ("CASH", f"CASH_{ccy.upper()}"):
                cash_by_ccy[ccy] += snap.official_qty
                continue
            pos = positions.get(key)
            seen_keys.add(key)
            qty = snap.official_qty
            if abs(qty) <= EPSILON:
                if pos and pos.realized_pnl != ZERO:
                    closed_realized_by_ccy[ccy] += pos.realized_pnl
                    closed_realized_by_plat_ccy[(account_to_platform(acct), ccy)] += pos.realized_pnl
                continue
            ref_price = snap.reference_price if snap.reference_price > ZERO else (pos.last_price if pos else Decimal("1"))
            mv = snap.market_value if snap.market_value != ZERO else (qty * ref_price)
            # Filter tiny dust (< 0.50 in quote currency) from holdings noise
            if mv != ZERO and abs(mv) < Decimal("0.50"):
                continue
            avg_cost = pos.avg_cost if (pos and pos.avg_cost > ZERO) else ZERO
            cost_basis = abs(qty) * avg_cost if avg_cost > ZERO else ZERO
            unrealized = (mv - cost_basis) if (cost_basis > ZERO and abs(qty) > EPSILON) else ZERO
            unrealized_pct = (unrealized / cost_basis * Decimal("100")) if cost_basis > ZERO else ZERO
            market = pos.market if pos else self._infer_market(acct, sym, ccy)
            raw_holdings.append(
                {
                    "platform": account_to_platform(acct),
                    "account": acct,
                    "symbol": sym,
                    "asset_name": resolve_asset_name(sym, snap.asset_name or (pos.asset_name if pos else "")),
                    "market": market,
                    "currency": ccy,
                    "qty": qty,
                    "avg_cost": avg_cost,
                    "reference_price": ref_price,
                    "market_value": mv,
                    "cost_basis": cost_basis,
                    "unrealized_pnl": unrealized,
                    "unrealized_pnl_pct": unrealized_pct,
                    "realized_pnl": pos.realized_pnl if pos else ZERO,
                    "total_fees": pos.total_fees if pos else ZERO,
                    "snapshot_date": snap.snapshot_date,
                    "assertion_status": snap.status.value,
                }
            )

        # Execution-derived positions without an official snapshot
        # Key by (account, currency) so a snapshot in USD on za_bank does not hide HKD holdings on za_bank.
        acct_ccy_with_snaps = {(acct, ccy) for (acct, sym, ccy) in latest_snaps.keys() if sym.upper() != "CASH"}

        for key, pos in positions.items():
            if key in seen_keys:
                continue
            accounts_by_ccy[pos.currency].add(pos.account)
            if abs(pos.qty) <= EPSILON or (pos.account, pos.currency) in acct_ccy_with_snaps:
                if pos.realized_pnl != ZERO:
                    closed_realized_by_ccy[pos.currency] += pos.realized_pnl
                    closed_realized_by_plat_ccy[(account_to_platform(pos.account), pos.currency)] += pos.realized_pnl
                continue
            # Also exclude closed perpetual futures from active holdings (only active spot/fund positions)
            if pos.market == "CRYPTO_PERP":
                if pos.realized_pnl != ZERO:
                    closed_realized_by_ccy[pos.currency] += pos.realized_pnl
                    closed_realized_by_plat_ccy[(account_to_platform(pos.account), pos.currency)] += pos.realized_pnl
                continue
            ref_price = pos.last_price if pos.last_price > ZERO else pos.avg_cost
            mv = pos.qty * ref_price
            if abs(mv) < Decimal("0.50"):
                continue
            cost_basis = abs(pos.qty) * pos.avg_cost
            unrealized = (mv - cost_basis) if cost_basis > ZERO else ZERO
            unrealized_pct = (unrealized / cost_basis * Decimal("100")) if cost_basis > ZERO else ZERO
            raw_holdings.append(
                {
                    "platform": account_to_platform(pos.account),
                    "account": pos.account,
                    "symbol": pos.symbol,
                    "asset_name": resolve_asset_name(pos.symbol, pos.asset_name),
                    "market": pos.market,
                    "currency": pos.currency,
                    "qty": pos.qty,
                    "avg_cost": pos.avg_cost,
                    "reference_price": ref_price,
                    "market_value": mv,
                    "cost_basis": cost_basis,
                    "unrealized_pnl": unrealized,
                    "unrealized_pnl_pct": unrealized_pct,
                    "realized_pnl": pos.realized_pnl,
                    "total_fees": pos.total_fees,
                    "snapshot_date": None,
                    "assertion_status": "OK",
                }
            )

        # Aggregate strictly into the 4 canonical currencies: CNY, HKD, USD, USDT
        group_mv: dict[str, Decimal] = defaultdict(lambda: ZERO)
        group_realized: dict[str, Decimal] = defaultdict(lambda: ZERO)
        group_unrealized: dict[str, Decimal] = defaultdict(lambda: ZERO)
        for ccy, rp in closed_realized_by_ccy.items():
            group_realized[ccy] += rp
        for h in raw_holdings:
            ccy = h["currency"]
            if h["qty"] > ZERO:
                group_mv[ccy] += h["market_value"]
            group_realized[ccy] += h["realized_pnl"]
            group_unrealized[ccy] += h["unrealized_pnl"]

        net_deposit_by_ccy: dict[str, Decimal] = defaultdict(lambda: ZERO)
        yield_funding_by_ccy: dict[str, Decimal] = defaultdict(lambda: ZERO)
        plat_net_dep: dict[tuple[str, str], Decimal] = defaultdict(lambda: ZERO)
        plat_yield: dict[tuple[str, str], Decimal] = defaultdict(lambda: ZERO)
        for ev in cash_events:
            ccy = normalize_currency(ev.currency)
            plat = account_to_platform(ev.account)
            accounts_by_ccy[ccy].add(ev.account)
            if ev.event_type == CashEventType.DEPOSIT:
                net_deposit_by_ccy[ccy] += abs(ev.amount)
                plat_net_dep[(plat, ccy)] += abs(ev.amount)
            elif ev.event_type == CashEventType.WITHDRAW:
                net_deposit_by_ccy[ccy] -= abs(ev.amount)
                plat_net_dep[(plat, ccy)] -= abs(ev.amount)
            elif ev.event_type in (
                CashEventType.FUNDING_FEE,
                CashEventType.DIVIDEND,
                CashEventType.INTEREST,
                CashEventType.STAKING,
            ):
                yield_funding_by_ccy[ccy] += ev.amount
                plat_yield[(plat, ccy)] += ev.amount

        # Build HoldingView list
        holdings_views: list[HoldingView] = []
        for h in sorted(raw_holdings, key=lambda x: (CANONICAL_CURRENCIES.index(x["currency"]) if x["currency"] in CANONICAL_CURRENCIES else 9, -x["market_value"])):
            ccy = h["currency"]
            denom = group_mv[ccy]
            w_pct = (h["market_value"] / denom * Decimal("100")) if (denom > ZERO and h["qty"] > ZERO) else ZERO
            holdings_views.append(
                HoldingView(
                    account=h["account"],
                    symbol=h["symbol"],
                    asset_name=h["asset_name"],
                    market=h["market"],
                    currency=ccy,
                    qty=fmt_dec(h["qty"], 4, strip_trailing=True),
                    avg_cost=fmt_dec(h["avg_cost"], 4, strip_trailing=True),
                    reference_price=fmt_dec(h["reference_price"], 4, strip_trailing=True),
                    market_value=fmt_dec(h["market_value"], 2),
                    cost_basis=fmt_dec(h["cost_basis"], 2),
                    unrealized_pnl=fmt_dec(h["unrealized_pnl"], 2),
                    unrealized_pnl_pct=fmt_dec(h["unrealized_pnl_pct"], 2),
                    realized_pnl=fmt_dec(h["realized_pnl"], 2),
                    total_fees=fmt_dec(h["total_fees"], 4, strip_trailing=True),
                    group_weight_pct=fmt_dec(w_pct, 2),
                    snapshot_date=h["snapshot_date"],
                    assertion_status=h["assertion_status"],
                )
            )

        # Build strictly the 4 canonical currency groups (only show groups with data, or all 4 when empty filter)
        currency_groups: list[CurrencyGroupView] = []
        for ccy in CANONICAL_CURRENCIES:
            if currency_filter and ccy != currency_filter:
                continue
            hmv = group_mv[ccy]
            cash = cash_by_ccy[ccy]
            total_assets = hmv + cash
            net_dep = net_deposit_by_ccy[ccy]
            realized = group_realized[ccy]
            unrealized = group_unrealized[ccy]
            yf = yield_funding_by_ccy[ccy]
            if total_assets == ZERO and net_dep == ZERO and realized == ZERO and not accounts_by_ccy[ccy]:
                continue
            if net_dep > ZERO and total_assets > ZERO:
                cum_pnl = total_assets - net_dep
                cum_ret = (cum_pnl / net_dep) * Decimal("100")
            else:
                cum_pnl = realized + unrealized + yf
                cum_ret = ZERO
            currency_groups.append(
                CurrencyGroupView(
                    currency=ccy,
                    accounts=sorted({account_to_platform(a) for a in accounts_by_ccy[ccy]}),
                    holdings_market_value=fmt_dec(hmv, 2),
                    cash_balance=fmt_dec(cash, 2),
                    total_assets=fmt_dec(total_assets, 2),
                    net_deposit=fmt_dec(net_dep, 2),
                    realized_pnl=fmt_dec(realized, 2),
                    unrealized_pnl=fmt_dec(unrealized, 2),
                    yield_and_funding=fmt_dec(yf, 2),
                    cumulative_pnl=fmt_dec(cum_pnl, 2),
                    cumulative_return_pct=fmt_dec(cum_ret, 2),
                    alert_count=alerts_by_ccy[ccy],
                )
            )

        # Build 5-Platform Drill-Down Summary (inspired by FinanceX Asset page)
        plat_holdings_map: dict[str, list[dict]] = defaultdict(list)
        plat_mv_by_ccy: dict[str, dict[str, Decimal]] = defaultdict(lambda: defaultdict(lambda: ZERO))
        plat_unrealized_by_ccy: dict[str, dict[str, Decimal]] = defaultdict(lambda: defaultdict(lambda: ZERO))
        plat_realized_by_ccy: dict[str, dict[str, Decimal]] = defaultdict(lambda: defaultdict(lambda: ZERO))
        plat_asof: dict[str, str] = {}

        for (p, ccy), rp in closed_realized_by_plat_ccy.items():
            plat_realized_by_ccy[p][ccy] += rp
        for h, hv in zip(raw_holdings, holdings_views):
            p = h["platform"]
            ccy = h["currency"]
            plat_holdings_map[p].append(hv.model_dump())
            plat_mv_by_ccy[p][ccy] += h["market_value"]
            plat_unrealized_by_ccy[p][ccy] += h["unrealized_pnl"]
            plat_realized_by_ccy[p][ccy] += h["realized_pnl"]
            if h["snapshot_date"] and h["snapshot_date"] > plat_asof.get(p, ""):
                plat_asof[p] = h["snapshot_date"]
        for (acct, sym, ccy), snap in latest_snaps.items():
            if sym.upper() == "CASH":
                p = account_to_platform(acct)
                plat_mv_by_ccy[p][ccy] += snap.official_qty
                if snap.snapshot_date > plat_asof.get(p, ""):
                    plat_asof[p] = snap.snapshot_date

        exec_count_by_plat: dict[str, int] = defaultdict(int)
        for e in executions:
            exec_count_by_plat[account_to_platform(e.account)] += 1

        platforms: list[dict] = []
        for pid, meta in PLATFORM_META.items():
            ccy_totals = []
            for ccy in CANONICAL_CURRENCIES:
                mv = plat_mv_by_ccy[pid].get(ccy, ZERO)
                rp = plat_realized_by_ccy[pid].get(ccy, ZERO)
                up = plat_unrealized_by_ccy[pid].get(ccy, ZERO)
                yf = plat_yield.get((pid, ccy), ZERO)
                if mv > ZERO or rp != ZERO or up != ZERO:
                    ccy_totals.append(
                        {
                            "currency": ccy,
                            "total_assets": fmt_dec(mv, 2),
                            "unrealized_pnl": fmt_dec(up, 2),
                            "realized_pnl": fmt_dec(rp, 2),
                            "yield_and_funding": fmt_dec(yf, 2),
                        }
                    )
            has_data = bool(ccy_totals or plat_holdings_map[pid] or exec_count_by_plat[pid] > 0)
            platforms.append(
                {
                    "id": pid,
                    "name": meta["name"],
                    "subtitle": meta["subtitle"],
                    "has_data": has_data,
                    "as_of": plat_asof.get(pid, ""),
                    "holdings_count": len(plat_holdings_map[pid]),
                    "executions_count": exec_count_by_plat[pid],
                    "currency_totals": ccy_totals,
                }
            )

        total_alerts = sum(1 for s in snapshots if s.status == SnapshotStatus.ALERT)
        return {
            "currency_groups": [g.model_dump() for g in currency_groups],
            "platforms": platforms,
            "holdings": [h.model_dump() for h in holdings_views],
            "alert_count": total_alerts,
            "counts": {
                "executions": len(executions),
                "cash_events": len(cash_events),
                "snapshots": len(snapshots),
                "active_holdings": len(holdings_views),
            },
        }

    def get_portfolio_snapshot(self) -> list[PortfolioSnapshotItem]:
        """Strict privacy-by-schema contract for Module 2 (NO PII, NO absolute totals)."""
        overview = self.build_overview()
        items: list[PortfolioSnapshotItem] = []
        for h in overview["holdings"]:
            if Decimal(h["qty"]) == ZERO:
                continue
            items.append(
                PortfolioSnapshotItem(
                    account=h["account"],
                    symbol=h["symbol"],
                    market=h["market"],
                    currency=h["currency"],
                    avg_cost=h["avg_cost"],
                    reference_price=h["reference_price"],
                    unrealized_pnl_pct=h["unrealized_pnl_pct"],
                    group_weight_pct=h["group_weight_pct"],
                )
            )
        return items

    @staticmethod
    def _infer_market(account: str, symbol: str, currency: str) -> str:
        if account.startswith("binance") or account.startswith("okx"):
            return "CRYPTO"
        if account == "eastmoney":
            return "CN_A"
        if account == "ant_fund":
            return "CN_FUND"
        if currency == "HKD":
            return "HK"
        if currency == "USD":
            return "US"
        return "OTHER"
