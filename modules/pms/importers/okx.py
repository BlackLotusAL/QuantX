"""OKX Unified Trading & Funding CSV importers (strict numeric-ID chronological sorting)."""

from __future__ import annotations

import csv
from collections import defaultdict
from decimal import Decimal
from pathlib import Path
from typing import Optional

from shared.contracts import (
    BalanceSnapshotRecord,
    CashEventRecord,
    CashEventType,
    ExecutionRecord,
    ExecutionSide,
    ImportBatch,
    SnapshotStatus,
)
from shared.decimal_utils import ZERO, make_dedup_hash, to_decimal


def _read_okx_csv(file_path: Path) -> list[dict[str, str]]:
    with open(file_path, "r", encoding="utf-8-sig", newline="") as f:
        first_line = f.readline()
        # OKX exports prepend a metadata row ("用户ID:...,账户类型:...,时区:...")
        if "用户ID" not in first_line:
            f.seek(0)
        reader = csv.DictReader(f)
        rows: list[dict[str, str]] = []
        for r in reader:
            cleaned = {
                (k.lstrip("\ufeff").strip() if k else ""): (v.lstrip("\ufeff").strip() if isinstance(v, str) else "")
                for k, v in r.items()
            }
            if cleaned.get("id"):
                rows.append(cleaned)
        return rows


class OKXUnifiedTradeCSVImporter:
    institution = "okx"

    def can_handle(self, file_path: Path) -> bool:
        return file_path.suffix.lower() == ".csv" and ("欧易统一交易账单" in file_path.name or "okx" in file_path.name.lower() and "统一" in file_path.name)

    def parse(self, file_path: Path, password: Optional[str] = None) -> ImportBatch:
        batch = ImportBatch(institution=self.institution, source_file=file_path.name)
        rows = _read_okx_csv(file_path)
        # Mandatory: sort ascending by numeric `id` to resolve same-second ordering
        rows.sort(key=lambda r: int(r["id"]))

        # Verify running balance continuity per currency (expect 0 mismatches)
        last_bal_by_ccy: dict[str, tuple[Decimal, str]] = {}
        continuity_checks = 0
        continuity_mismatches = 0

        # Group spot multi-leg fills sharing `关联订单id`
        spot_order_legs: dict[str, list[dict[str, str]]] = defaultdict(list)

        for r in rows:
            ccy = r.get("交易账户余额单位", "")
            delta = to_decimal(r.get("交易账户余额变动"))
            bal = to_decimal(r.get("交易账户余额"))
            ts = r.get("时间", "")
            bill_type = r.get("账单类型", "")
            tx_type = r.get("交易类型", "")
            inst = r.get("交易品种", "")
            row_id = r["id"]
            order_id = r.get("关联订单id", "")

            if ccy:
                if ccy in last_bal_by_ccy:
                    continuity_checks += 1
                    prev_bal = last_bal_by_ccy[ccy][0]
                    if abs((prev_bal + delta) - bal) > Decimal("0.000001"):
                        continuity_mismatches += 1
                last_bal_by_ccy[ccy] = (bal, ts)

            if bill_type == "划转":
                is_stable = ccy.upper() in ("USDT", "USDC", "USD")
                batch.cash_events.append(
                    CashEventRecord(
                        account="okx",
                        currency="USDT",
                        event_type=CashEventType.INTERNAL_TRANSFER,
                        amount=delta if is_stable else ZERO,
                        occurred_at=ts,
                        dedup_hash=make_dedup_hash("okx_unified_xfer", row_id),
                        external_id=row_id,
                        note=f"划转:{tx_type} ({ccy})",
                    )
                )
            elif bill_type == "永续合约":
                if tx_type in ("资金费支出", "资金费收入"):
                    batch.cash_events.append(
                        CashEventRecord(
                            account="okx_futures",
                            currency="USDT",
                            event_type=CashEventType.FUNDING_FEE,
                            amount=delta,
                            occurred_at=ts,
                            dedup_hash=make_dedup_hash("okx_funding_fee", row_id),
                            external_id=row_id,
                            note=f"{inst}:{tx_type}",
                        )
                    )
                else:
                    qty = abs(to_decimal(r.get("数量")))
                    price = to_decimal(r.get("成交价"))
                    pnl = to_decimal(r.get("收益"))
                    fee = abs(to_decimal(r.get("手续费")))
                    fee_ccy = "USDT"
                    side = self._map_perp_side(tx_type)
                    if qty > ZERO:
                        batch.executions.append(
                            ExecutionRecord(
                                account="okx_futures",
                                symbol=inst,
                                market="CRYPTO_PERP",
                                currency="USDT",
                                side=side,
                                qty=qty,
                                price=price,
                                fee=fee,
                                fee_currency=fee_ccy,
                                realized_pnl=pnl,
                                traded_at=ts,
                                dedup_hash=make_dedup_hash("okx_perp_fill", row_id),
                                external_id=row_id,
                            )
                        )
            elif bill_type == "币币":
                if order_id:
                    spot_order_legs[order_id].append(r)
                else:
                    spot_order_legs[row_id].append(r)

        # Merge multi-leg spot orders into single ExecutionRecord per order
        for oid, legs in spot_order_legs.items():
            # Pick the base-asset leg (non-USDT leg if present)
            base_leg = next((l for l in legs if l.get("交易账户余额单位") not in ("USDT", "USDC")), legs[0])
            ts = base_leg.get("时间", "")
            inst = base_leg.get("交易品种", "")
            # Extract base/quote from e.g. 'BTC-USDT' or 'GRAM-USDT-CONVERT'
            parts = inst.split("-")
            base_sym = parts[0] if len(parts) >= 2 else (base_leg.get("交易单位") or inst)
            quote_ccy = parts[1] if len(parts) >= 2 else "USDT"
            tx_type = base_leg.get("交易类型", "")
            delta = to_decimal(base_leg.get("交易账户余额变动"))
            qty = abs(to_decimal(base_leg.get("数量")))
            price = to_decimal(base_leg.get("成交价"))
            fee = sum((abs(to_decimal(l.get("手续费"))) for l in legs), ZERO)
            fee_ccy = next((l.get("手续费单位", "") for l in legs if to_decimal(l.get("手续费")) != ZERO), quote_ccy)

            if tx_type == "买入" or (tx_type == "" and delta > ZERO):
                side = ExecutionSide.BUY
            else:
                side = ExecutionSide.SELL

            if qty > ZERO and price > ZERO:
                batch.executions.append(
                    ExecutionRecord(
                        account="okx",
                        symbol=base_sym,
                        market="CRYPTO_SPOT",
                        currency="USDT",
                        side=side,
                        qty=qty,
                        price=price,
                        fee=fee,
                        fee_currency="USDT",
                        realized_pnl=ZERO,
                        traded_at=ts,
                        dedup_hash=make_dedup_hash("okx_spot_order", oid, inst, side.value),
                        external_id=oid,
                    )
                )

        # Record final verified balances under canonical USDT group (using USD ref price from OKX CSV)
        last_usd_price_by_ccy: dict[str, Decimal] = {}
        for r in rows:
            c = r.get("交易账户余额单位", "")
            b = to_decimal(r.get("交易账户余额"))
            b_usd = to_decimal(r.get("交易账户余额-USD"))
            if c and b > ZERO and b_usd > ZERO:
                last_usd_price_by_ccy[c] = b_usd / b

        for ccy, (bal, ts) in last_bal_by_ccy.items():
            snap_date = ts[:10] if len(ts) >= 10 else "2026-12-30"
            if bal == ZERO:
                continue
            ref_price = Decimal("1") if ccy in ("USDT", "USDC") else last_usd_price_by_ccy.get(ccy, ZERO)
            batch.balance_snapshots.append(
                BalanceSnapshotRecord(
                    account="okx",
                    symbol_or_cash=ccy,
                    currency="USDT",
                    official_qty=bal,
                    computed_qty=bal,
                    diff=ZERO,
                    reference_price=ref_price,
                    market_value=bal * ref_price if ref_price > ZERO else ZERO,
                    snapshot_date=snap_date,
                    status=SnapshotStatus.OK,
                )
            )

        batch.diagnostics = {
            "rows_read": len(rows),
            "balance_continuity_checks": continuity_checks,
            "balance_continuity_mismatches": continuity_mismatches,
            "spot_orders_merged": len(spot_order_legs),
        }
        return batch

    @staticmethod
    def _map_perp_side(tx_type: str) -> ExecutionSide:
        if "开多" in tx_type or tx_type == "买入":
            return ExecutionSide.LONG_OPEN
        if "平多" in tx_type or "强平多" in tx_type:
            return ExecutionSide.LONG_CLOSE
        if "开空" in tx_type or tx_type == "卖出":
            return ExecutionSide.SHORT_OPEN
        if "平空" in tx_type or "强平空" in tx_type:
            return ExecutionSide.SHORT_CLOSE
        return ExecutionSide.LONG_CLOSE


class OKXFundingCSVImporter:
    institution = "okx"

    def can_handle(self, file_path: Path) -> bool:
        return file_path.suffix.lower() == ".csv" and ("欧易资金账单" in file_path.name or ("okx" in file_path.name.lower() and "资金" in file_path.name))

    def parse(self, file_path: Path, password: Optional[str] = None) -> ImportBatch:
        batch = ImportBatch(institution=self.institution, source_file=file_path.name)
        rows = _read_okx_csv(file_path)
        rows.sort(key=lambda r: int(r["id"]))

        mismatches = 0
        latest_by_ccy: dict[str, tuple[Decimal, str, Decimal]] = {}

        for r in rows:
            row_id = r["id"]
            ts = r.get("时间", "")
            ftype = r.get("类型", "")
            amt = to_decimal(r.get("数量"))
            amt_usd = to_decimal(r.get("数量-USD"))
            before = to_decimal(r.get("转账前余额"))
            after = to_decimal(r.get("转账后余额"))
            ccy = r.get("币种", "")

            if abs((before + amt) - after) > Decimal("0.000001"):
                mismatches += 1
            if ccy:
                px = abs(amt_usd / amt) if (amt != ZERO and amt_usd != ZERO) else (Decimal("1") if ccy in ("USDT", "USDC") else ZERO)
                prev_px = latest_by_ccy[ccy][2] if ccy in latest_by_ccy else ZERO
                latest_by_ccy[ccy] = (after, ts, px if px > ZERO else prev_px)

            ev_type = self._map_type(ftype)
            batch.cash_events.append(
                CashEventRecord(
                    account="okx_funding",
                    currency="USDT",
                    event_type=ev_type,
                    amount=amt_usd if amt_usd != ZERO else (amt if ccy in ("USDT", "USDC") else ZERO),
                    occurred_at=ts,
                    dedup_hash=make_dedup_hash("okx_funding", row_id),
                    external_id=row_id,
                    note=f"{ftype} ({ccy})",
                )
            )

        for ccy, (bal, ts, ref_px) in latest_by_ccy.items():
            if bal == ZERO:
                continue
            snap_date = ts[:10] if len(ts) >= 10 else "2026-12-30"
            px = Decimal("1") if ccy in ("USDT", "USDC") else ref_px
            batch.balance_snapshots.append(
                BalanceSnapshotRecord(
                    account="okx_funding",
                    symbol_or_cash=ccy,
                    currency="USDT",
                    official_qty=bal,
                    computed_qty=bal,
                    diff=ZERO,
                    reference_price=px,
                    market_value=bal * px if px > ZERO else ZERO,
                    snapshot_date=snap_date,
                    status=SnapshotStatus.OK,
                )
            )

        batch.diagnostics = {
            "rows_read": len(rows),
            "balance_equation_mismatches": mismatches,
        }
        return batch

    @staticmethod
    def _map_type(ftype: str) -> CashEventType:
        if "充币" in ftype:
            return CashEventType.DEPOSIT
        if "提币" in ftype:
            return CashEventType.WITHDRAW
        if "质押收益" in ftype or "挖矿" in ftype:
            return CashEventType.STAKING
        if "收益" in ftype:
            return CashEventType.INTEREST
        return CashEventType.INTERNAL_TRANSFER
