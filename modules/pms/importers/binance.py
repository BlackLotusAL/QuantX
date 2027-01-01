"""Binance CSV (Ledger, Futures, Spot) & AccountStatement PDF importers."""

from __future__ import annotations

import csv
import re
from decimal import Decimal
from pathlib import Path
from typing import Optional

import pdfplumber

from shared.contracts import (
    BalanceSnapshotRecord,
    CashEventRecord,
    CashEventType,
    ExecutionRecord,
    ExecutionSide,
    ImportBatch,
    SnapshotStatus,
)
from shared.decimal_utils import ZERO, make_dedup_hash, split_qty_and_asset, to_decimal


class BinanceLedgerCSVImporter:
    institution = "binance"

    def can_handle(self, file_path: Path) -> bool:
        name = file_path.name.lower()
        return name.endswith(".csv") and ("binance" in name) and ("交易流水" in file_path.name)

    def parse(self, file_path: Path, password: Optional[str] = None) -> ImportBatch:
        batch = ImportBatch(institution=self.institution, source_file=file_path.name)
        futures_rpnl = ZERO
        funding_sum = ZERO
        skipped_overlap_trade_rows = 0
        row_idx = 0

        with open(file_path, "r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            for row in reader:
                row_idx += 1
                ts = (row.get("时间") or "").strip()
                acct_raw = (row.get("账户") or "").strip()
                op = (row.get("操作") or "").strip()
                coin = (row.get("币种") or "").strip()
                chg = to_decimal(row.get("变更"))
                remark = (row.get("备注") or "").strip()
                if not ts or not coin:
                    continue

                account = "binance_futures" if "Futures" in acct_raw else "binance"
                tid_match = re.search(r"TradeID\s*-\s*(\d+)", remark)
                ext_id = tid_match.group(1) if tid_match else f"row_{row_idx}"

                if acct_raw == "USD-M Futures" and op == "Realized Profit and Loss" and coin == "USDT":
                    futures_rpnl += chg
                if acct_raw == "USD-M Futures" and op == "Funding Fee" and coin == "USDT":
                    funding_sum += chg

                # Avoid double-counting Futures TradeID Realized PnL / Fee already in Futures History CSV
                if acct_raw == "USD-M Futures" and tid_match and op in ("Realized Profit and Loss", "Fee"):
                    skipped_overlap_trade_rows += 1
                    continue

                ev_type = self._map_op(op, chg)
                if ev_type is None:
                    continue

                # Normalize all Binance crypto cash events under canonical USDT group (coin ticker kept in note)
                dedup = make_dedup_hash("binance_ledger", ts, acct_raw, op, coin, str(chg), ext_id, row_idx)
                is_stable = coin.upper() in ("USDT", "USDC", "U", "USD1", "FDUSD", "BUSD")
                if not is_stable and ev_type in (CashEventType.DEPOSIT, CashEventType.WITHDRAW, CashEventType.INTERNAL_TRANSFER):
                    # Non-stablecoin transfers are tracked as crypto asset movements, not USDT cashflow
                    continue
                batch.cash_events.append(
                    CashEventRecord(
                        account=account,
                        currency="USDT",
                        event_type=ev_type,
                        amount=chg if is_stable else ZERO,
                        occurred_at=ts,
                        dedup_hash=dedup,
                        external_id=ext_id,
                        note=f"{acct_raw}:{op} ({coin})",
                    )
                )

        batch.diagnostics = {
            "rows_read": row_idx,
            "skipped_futures_tradeid_overlap": skipped_overlap_trade_rows,
            "futures_realized_pnl_usdt": str(futures_rpnl),
            "futures_funding_fee_usdt": str(funding_sum),
        }
        return batch

    @staticmethod
    def _map_op(op: str, chg: Decimal) -> Optional[CashEventType]:
        low = op.lower()
        if op == "Funding Fee":
            return CashEventType.FUNDING_FEE
        if "deposit" in low:
            return CashEventType.DEPOSIT
        if "withdraw" in low:
            return CashEventType.WITHDRAW
        if "interest" in low or "staking" in low or "distribution" in low or "reward" in low:
            return CashEventType.INTEREST
        if (
            "transfer" in low
            or "subscription" in low
            or "redemption" in low
            or "small assets" in low
        ):
            return CashEventType.INTERNAL_TRANSFER
        if op == "Fee":
            return CashEventType.FEE
        if op == "Realized Profit and Loss" or "insurance" in low:
            return CashEventType.REALIZED_PNL
        return None


class BinanceFuturesCSVImporter:
    institution = "binance"

    def can_handle(self, file_path: Path) -> bool:
        name = file_path.name.lower()
        return name.endswith(".csv") and ("binance" in name) and ("合约交易历史" in file_path.name)

    def parse(self, file_path: Path, password: Optional[str] = None) -> ImportBatch:
        batch = ImportBatch(institution=self.institution, source_file=file_path.name)
        rpnl_sum = ZERO
        maker_cnt = 0
        taker_cnt = 0

        with open(file_path, "r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            for row in reader:
                ts = (row.get("时间") or "").strip()
                symbol = (row.get("代币名称/币种名称/币对") or "").strip()
                direction = (row.get("方向") or "").strip().upper()
                price = to_decimal(row.get("价格"))
                qty = to_decimal(row.get("数量"))
                fee_amt, fee_ccy = split_qty_and_asset(row.get("手续费") or "0")
                rpnl = to_decimal(row.get("已实现利润"))
                trade_id = (row.get("交易 ID") or "").strip()
                order_id = (row.get("订单编号") or "").strip()
                is_maker = (row.get("做市商") or "").strip().lower() == "true"

                if not ts or not symbol:
                    continue

                if is_maker:
                    maker_cnt += 1
                else:
                    taker_cnt += 1
                rpnl_sum += rpnl

                # All Binance perpetuals normalize to canonical USDT group
                quote = "USDT"
                if direction == "BUY":
                    side = ExecutionSide.SHORT_CLOSE if rpnl != ZERO else ExecutionSide.LONG_OPEN
                else:
                    side = ExecutionSide.LONG_CLOSE if rpnl != ZERO else ExecutionSide.SHORT_OPEN

                dedup = make_dedup_hash("binance_futures_fill", symbol, trade_id, order_id, ts)
                batch.executions.append(
                    ExecutionRecord(
                        account="binance_futures",
                        symbol=symbol,
                        market="CRYPTO_PERP",
                        currency=quote,
                        side=side,
                        qty=qty,
                        price=price,
                        fee=abs(fee_amt),
                        fee_currency=fee_ccy or quote,
                        realized_pnl=rpnl,
                        traded_at=ts,
                        dedup_hash=dedup,
                        external_id=trade_id,
                    )
                )

        batch.diagnostics = {
            "fills": len(batch.executions),
            "maker_fills": maker_cnt,
            "taker_fills": taker_cnt,
            "realized_pnl_usdt": str(rpnl_sum),
        }
        return batch


class BinanceSpotCSVImporter:
    institution = "binance"

    def can_handle(self, file_path: Path) -> bool:
        name = file_path.name.lower()
        return name.endswith(".csv") and ("binance" in name) and ("现货交易历史" in file_path.name)

    def parse(self, file_path: Path, password: Optional[str] = None) -> ImportBatch:
        batch = ImportBatch(institution=self.institution, source_file=file_path.name)
        idx = 0
        with open(file_path, "r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            for row in reader:
                idx += 1
                order_id = (row.get("订单编号") or "").strip()
                ts = (row.get("时间") or "").strip()
                pair = (row.get("交易对") or "").strip()
                direction = (row.get("方向") or "").strip().upper()
                price = to_decimal(row.get("价格"))
                qty, base_asset = split_qty_and_asset(row.get("已执行") or "0")
                _, quote_asset = split_qty_and_asset(row.get("金额") or "0")
                fee_amt, fee_ccy = split_qty_and_asset(row.get("手续费") or "0")
                if not ts or not pair:
                    continue

                side = ExecutionSide.BUY if direction == "BUY" else ExecutionSide.SELL
                symbol = base_asset or pair
                # All Binance spot trades normalize to canonical USDT group
                currency = "USDT"
                dedup = make_dedup_hash("binance_spot_fill", order_id, ts, pair, direction, str(qty), str(price), idx)
                batch.executions.append(
                    ExecutionRecord(
                        account="binance",
                        symbol=symbol,
                        market="CRYPTO_SPOT",
                        currency=currency,
                        side=side,
                        qty=qty,
                        price=price,
                        fee=abs(fee_amt),
                        fee_currency=fee_ccy or currency,
                        realized_pnl=ZERO,
                        traded_at=ts,
                        dedup_hash=dedup,
                        external_id=order_id,
                    )
                )
        batch.diagnostics = {"spot_fills": len(batch.executions)}
        return batch


class BinanceStatementPDFImporter:
    institution = "binance"

    def can_handle(self, file_path: Path) -> bool:
        return file_path.suffix.lower() == ".pdf" and "accountstatementperiod" in file_path.name.lower()

    def parse(self, file_path: Path, password: Optional[str] = None) -> ImportBatch:
        batch = ImportBatch(institution=self.institution, source_file=file_path.name)
        with pdfplumber.open(str(file_path)) as pdf:
            p1 = pdf.pages[0].extract_text() or ""
            p2 = pdf.pages[1].extract_text() or "" if len(pdf.pages) > 1 else ""

        # Extract end date from filename or page 1
        snap_date = "2026-12-30"
        m_fn = re.search(r"(\d{8})-(\d{8})", file_path.name)
        if m_fn:
            d = m_fn.group(2)
            snap_date = f"{d[:4]}-{d[4:6]}-{d[6:8]}"

        # Parse Top Assets block on page 2.
        # Note: pdfplumber may omit whitespace between adjacent 6-decimal columns (e.g. '8,222.5550220.000000').
        lines = [ln.strip() for ln in p2.splitlines() if ln.strip()]
        in_assets = False
        num_pattern = re.compile(
            r"([\d,]+\.\d{6})\s*([\d,]+\.\d{6})\s*/\s*([+-]?[\d,]+\.\d{6})\s+"
            r"\$([\d,]+\.\d{6})\s*\$([\d,]+\.\d{6})\s*/\s*\$([+-]?[\d,]+\.\d{6})\s+"
            r"\$([\d,]+\.\d{2})"
        )
        i = 0
        while i < len(lines):
            ln = lines[i]
            if "Symbol Quantity" in ln:
                in_assets = True
                i += 1
                continue
            if in_assets and ln.startswith("Page "):
                break
            if in_assets and re.fullmatch(r"[A-Z0-9]{1,12}", ln) and i + 1 < len(lines):
                m_next = num_pattern.search(lines[i + 1])
                if m_next:
                    sym = ln
                    end_qty = to_decimal(m_next.group(1))
                    ref_price = to_decimal(m_next.group(4))
                    mv_usd = to_decimal(m_next.group(7))
                    # Line i+2 typically carries the full asset name (e.g. 'United Stables', 'TetherUS', 'Bitcoin')
                    name_ln = lines[i + 2] if (i + 2 < len(lines) and not lines[i + 2].startswith("Page ")) else ""
                    batch.balance_snapshots.append(
                        BalanceSnapshotRecord(
                            account="binance",
                            symbol_or_cash=sym,
                            asset_name=name_ln,
                            currency="USDT",
                            official_qty=end_qty,
                            computed_qty=end_qty,
                            diff=ZERO,
                            reference_price=ref_price,
                            market_value=mv_usd,
                            snapshot_date=snap_date,
                            status=SnapshotStatus.OK,
                        )
                    )
                    i += 2
                    continue
            i += 1

        batch.diagnostics = {"snapshot_date": snap_date, "assets_extracted": len(batch.balance_snapshots)}
        return batch
