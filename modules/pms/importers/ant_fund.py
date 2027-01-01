"""Ant Fund (蚂蚁基金) PDF importer supporting both 基金交易明细 and 基金资产证明."""

from __future__ import annotations

import re
from decimal import Decimal
from pathlib import Path
from typing import Optional

import pdfplumber

from shared.contracts import (
    BalanceSnapshotRecord,
    ExecutionRecord,
    ExecutionSide,
    ImportBatch,
    SnapshotStatus,
)
from shared.decimal_utils import ZERO, make_dedup_hash, to_decimal


class AntFundPDFImporter:
    institution = "ant_fund"

    def can_handle(self, file_path: Path) -> bool:
        if file_path.suffix.lower() != ".pdf":
            return False
        try:
            with pdfplumber.open(str(file_path)) as pdf:
                if not pdf.pages:
                    return False
                text = pdf.pages[0].extract_text() or ""
                return ("蚂蚁（杭州）基金" in text) or ("蚂蚁(杭州)基金" in text) or ("基金交易明细" in text)
        except Exception:
            return False

    def parse(self, file_path: Path, password: Optional[str] = None) -> ImportBatch:
        batch = ImportBatch(institution=self.institution, source_file=file_path.name)
        with pdfplumber.open(str(file_path)) as pdf:
            p1_text = pdf.pages[0].extract_text() or "" if pdf.pages else ""
            if "资产证明" in p1_text:
                return self._parse_asset_proof(pdf, batch)
            return self._parse_trade_details(pdf, batch)

    def _parse_asset_proof(self, pdf: pdfplumber.PDF, batch: ImportBatch) -> ImportBatch:
        full_text = "\n".join(p.extract_text() or "" for p in pdf.pages)
        m_asof = re.search(r"截止至\s*(\d{4}-\d{2}-\d{2})", full_text)
        default_date = m_asof.group(1) if m_asof else "2027-01-01"

        # Match rows like: "1 82011882769254112 招商中证白酒指数(LOF)A 161725 3589.05 0.630 20261231 2262.54"
        # Also handle wrapped fund names via table extraction first, then regex fallback
        found_codes: set[str] = set()
        for page in pdf.pages:
            for tbl in (page.extract_tables() or []):
                for row in tbl:
                    if not row or len(row) < 8:
                        continue
                    code = re.sub(r"\s+", "", row[3] or "")
                    if not re.fullmatch(r"\d{6}", code):
                        continue
                    fname = re.sub(r"\s+", "", row[2] or "")
                    shares = to_decimal(row[4])
                    nav = to_decimal(row[5])
                    nav_date_raw = re.sub(r"\s+", "", row[6] or "")
                    mv = to_decimal(row[7])
                    snap_date = (
                        f"{nav_date_raw[:4]}-{nav_date_raw[4:6]}-{nav_date_raw[6:8]}"
                        if re.fullmatch(r"\d{8}", nav_date_raw)
                        else default_date
                    )
                    found_codes.add(code)
                    batch.balance_snapshots.append(
                        BalanceSnapshotRecord(
                            account="ant_fund",
                            symbol_or_cash=code,
                            asset_name=fname,
                            currency="CNY",
                            official_qty=shares,
                            computed_qty=shares,
                            diff=ZERO,
                            reference_price=nav,
                            market_value=mv,
                            snapshot_date=snap_date,
                            status=SnapshotStatus.OK,
                        )
                    )

        # Text fallback if borderless table
        if not found_codes:
            for m in re.finditer(
                r"\b(\d{6})\s+([\d,]+\.\d+)\s+([\d,]+\.\d+)\s+(\d{8})\s+([\d,]+\.\d{2})\b",
                full_text,
            ):
                code = m.group(1)
                if code in found_codes:
                    continue
                found_codes.add(code)
                shares = to_decimal(m.group(2))
                nav = to_decimal(m.group(3))
                d = m.group(4)
                mv = to_decimal(m.group(5))
                batch.balance_snapshots.append(
                    BalanceSnapshotRecord(
                        account="ant_fund",
                        symbol_or_cash=code,
                        currency="CNY",
                        official_qty=shares,
                        computed_qty=shares,
                        diff=ZERO,
                        reference_price=nav,
                        market_value=mv,
                        snapshot_date=f"{d[:4]}-{d[4:6]}-{d[6:8]}",
                        status=SnapshotStatus.OK,
                    )
                )

        batch.diagnostics = {"doc_type": "asset_proof", "fund_snapshots": len(batch.balance_snapshots)}
        return batch

    def _parse_trade_details(self, pdf: pdfplumber.PDF, batch: ImportBatch) -> ImportBatch:
        total_fees = ZERO
        for page in pdf.pages:
            for tbl in (page.extract_tables() or []):
                for row in tbl:
                    if not row or len(row) < 12:
                        continue
                    code = (row[5] or "").replace("\n", "").strip()
                    if not re.fullmatch(r"\d{6}", code):
                        continue

                    order_id = re.sub(r"\s+", "", row[0] or "")
                    tx_type = (row[2] or "").replace("\n", "").strip()
                    fund_name = re.sub(r"\s+", "", row[3] or "")
                    confirmed_amt = to_decimal(row[8])
                    confirmed_shares = to_decimal(row[9])
                    fee = abs(to_decimal(row[10]))
                    confirm_date_raw = re.sub(r"\s+", " ", (row[11] or "").replace("\n", "")).strip()

                    m_dt = re.search(r"(\d{4})/(\d{1,2})/(\d{1,2})", confirm_date_raw)
                    if m_dt:
                        traded_at = f"{int(m_dt.group(1)):04d}-{int(m_dt.group(2)):02d}-{int(m_dt.group(3)):02d} 15:00:00"
                    else:
                        raw_t = re.sub(r"\s+", " ", (row[1] or "").replace("\n", "")).strip()
                        traded_at = raw_t.replace("/", "-")

                    if confirmed_shares <= ZERO:
                        continue

                    is_sell = "卖出" in tx_type or "赎回" in tx_type
                    side = ExecutionSide.SELL if is_sell else ExecutionSide.BUY
                    net_amt = (confirmed_amt - fee) if not is_sell else (confirmed_amt + fee)
                    unit_price = (net_amt / confirmed_shares) if confirmed_shares > ZERO else ZERO
                    total_fees += fee

                    batch.executions.append(
                        ExecutionRecord(
                            account="ant_fund",
                            symbol=code,
                            asset_name=fund_name,
                            market="CN_FUND",
                            currency="CNY",
                            side=side,
                            qty=confirmed_shares,
                            price=unit_price,
                            fee=fee,
                            fee_currency="CNY",
                            realized_pnl=ZERO,
                            traded_at=traded_at,
                            dedup_hash=make_dedup_hash("ant_fund", order_id, code, traded_at),
                            external_id=order_id,
                        )
                    )

        batch.diagnostics = {
            "doc_type": "trade_details",
            "fund_trades": len(batch.executions),
            "total_fees_cny": str(total_fees),
        }
        return batch
