"""Eastmoney (东方财富) encrypted monthly/annual PDF statement importer."""

from __future__ import annotations

import os
import re
from decimal import Decimal
from pathlib import Path
from typing import Optional

import pdfplumber
from pypdf import PdfReader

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


class EastmoneyPDFImporter:
    institution = "eastmoney"

    def can_handle(self, file_path: Path) -> bool:
        name = file_path.name.lower()
        if file_path.suffix.lower() != ".pdf":
            return False
        if "信用卡" in file_path.name or "investment statement" in name or "accountstatementperiod" in name:
            return False
        if "东方财富" in file_path.name or "eastmoney" in name:
            return True
        if "电子对账单" in file_path.name:
            try:
                reader = PdfReader(str(file_path))
                if reader.is_encrypted:
                    return True
                text = (reader.pages[0].extract_text() or "") if reader.pages else ""
                return ("东方财富" in text) or ("证券代码" in text and "资金余额" in text)
            except Exception:
                return False
        return False

    def parse(self, file_path: Path, password: Optional[str] = None) -> ImportBatch:
        batch = ImportBatch(institution=self.institution, source_file=file_path.name)
        pwd = password or os.getenv("QUANTX_EASTMONEY_PDF_PASSWORD", "")
        if not pwd:
            # Local convenience: check sibling *密码*.txt filename digits without logging password
            for sibling in file_path.parent.glob("*密码*.txt"):
                m_pw = re.search(r"(\d+)", sibling.name)
                if m_pw:
                    pwd = m_pw.group(1)
                    break

        reader = PdfReader(str(file_path))
        if reader.is_encrypted:
            if not pwd:
                raise ValueError("东方财富 PDF 已加密，请提供解密密码（或配置 QUANTX_EASTMONEY_PDF_PASSWORD）")
            if reader.decrypt(pwd) == 0:
                raise ValueError("东方财富 PDF 密码校验失败")

        snapshot_date = "2026-12-31"
        latest_cash_bal: Optional[tuple[str, Decimal]] = None
        holdings_rows = 0
        ledger_rows = 0

        with pdfplumber.open(str(file_path), password=pwd or None) as pdf:
            p1_text = pdf.pages[0].extract_text() or ""
            m_period = re.search(r"(\d{4}[-/年]\d{1,2}[-/月]\d{1,2}).*?(\d{4}[-/年]\d{1,2}[-/月]\d{1,2})", p1_text)
            if m_period:
                d = re.sub(r"[年/]", "-", m_period.group(2)).replace("月", "-").replace("日", "")
                parts = d.split("-")
                if len(parts) == 3:
                    snapshot_date = f"{int(parts[0]):04d}-{int(parts[1]):02d}-{int(parts[2]):02d}"

            row_seq = 0
            for page in pdf.pages:
                for tbl in (page.extract_tables() or []):
                    if not tbl or not tbl[0]:
                        continue
                    hdr = [str(c).replace("\n", "").strip() if c else "" for c in tbl[0]]

                    # Table Type 1: Holdings snapshot table
                    if "证券代码" in hdr and "持仓数量" in hdr and "证券市值" in hdr:
                        for r in tbl[1:]:
                            if not r or len(r) < 7:
                                continue
                            code = str(r[1] or "").replace("\n", "").strip()
                            if not re.match(r"^\d{6}$", code):
                                continue
                            sec_name = re.sub(r"\s+", "", str(r[2] or ""))
                            holdings_rows += 1
                            qty = to_decimal(r[3])
                            ref_price = to_decimal(r[4])
                            mv = to_decimal(r[6])
                            batch.balance_snapshots.append(
                                BalanceSnapshotRecord(
                                    account="eastmoney",
                                    symbol_or_cash=code,
                                    asset_name=sec_name,
                                    currency="CNY",
                                    official_qty=qty,
                                    computed_qty=qty,
                                    diff=ZERO,
                                    reference_price=ref_price,
                                    market_value=mv,
                                    snapshot_date=snapshot_date,
                                    status=SnapshotStatus.OK,
                                )
                            )

                    # Table Type 2: Cash & trade ledger table
                    elif "发生日期" in hdr and "买卖类别" in hdr and "资金余额" in hdr:
                        for r in tbl[1:]:
                            if not r or len(r) < 11:
                                continue
                            raw_date = str(r[0] or "").replace("\n", "").strip()
                            if not re.fullmatch(r"\d{8}", raw_date):
                                continue
                            row_seq += 1
                            ledger_rows += 1
                            iso_date = f"{raw_date[:4]}-{raw_date[4:6]}-{raw_date[6:8]}"
                            biz_type = str(r[1] or "").replace("\n", "").strip()
                            code = str(r[2] or "").replace("\n", "").strip()
                            sec_name = re.sub(r"\s+", "", str(r[3] or ""))
                            qty = abs(to_decimal(r[4]))
                            price = to_decimal(r[5])
                            total_amt = to_decimal(r[6])
                            fee = abs(to_decimal(r[7])) + abs(to_decimal(r[8])) + abs(to_decimal(r[9]))
                            cash_bal = to_decimal(r[10])

                            if latest_cash_bal is None or iso_date >= latest_cash_bal[0]:
                                latest_cash_bal = (iso_date, cash_bal)

                            if biz_type in ("证券买入", "证券卖出") and code and qty > ZERO:
                                side = ExecutionSide.BUY if biz_type == "证券买入" else ExecutionSide.SELL
                                batch.executions.append(
                                    ExecutionRecord(
                                        account="eastmoney",
                                        symbol=code,
                                        asset_name=sec_name,
                                        market="CN_A",
                                        currency="CNY",
                                        side=side,
                                        qty=qty,
                                        price=price,
                                        fee=fee,
                                        fee_currency="CNY",
                                        realized_pnl=ZERO,
                                        traded_at=f"{iso_date} 15:00:00",
                                        dedup_hash=make_dedup_hash("em_exec", iso_date, biz_type, code, str(qty), str(price), str(total_amt), row_seq),
                                        external_id=f"{raw_date}_{row_seq}",
                                    )
                                )
                            else:
                                ev_type = self._map_cash_type(biz_type)
                                batch.cash_events.append(
                                    CashEventRecord(
                                        account="eastmoney",
                                        currency="CNY",
                                        event_type=ev_type,
                                        amount=total_amt,
                                        occurred_at=f"{iso_date} 15:00:00",
                                        dedup_hash=make_dedup_hash("em_cash", iso_date, biz_type, code, str(total_amt), str(cash_bal), row_seq),
                                        external_id=f"{raw_date}_{row_seq}",
                                        note=biz_type,
                                    )
                                )

        if latest_cash_bal is not None:
            batch.balance_snapshots.append(
                BalanceSnapshotRecord(
                    account="eastmoney",
                    symbol_or_cash="CASH",
                    currency="CNY",
                    official_qty=latest_cash_bal[1],
                    computed_qty=latest_cash_bal[1],
                    diff=ZERO,
                    reference_price=Decimal("1"),
                    market_value=latest_cash_bal[1],
                    snapshot_date=latest_cash_bal[0],
                    status=SnapshotStatus.OK,
                )
            )

        batch.diagnostics = {
            "holdings_snapshots": holdings_rows,
            "ledger_rows": ledger_rows,
            "executions": len(batch.executions),
            "cash_events": len(batch.cash_events),
        }
        return batch

    @staticmethod
    def _map_cash_type(biz_type: str) -> CashEventType:
        if "银行转证券" in biz_type:
            return CashEventType.DEPOSIT
        if "证券转银行" in biz_type:
            return CashEventType.WITHDRAW
        if "红利" in biz_type or "股息" in biz_type:
            return CashEventType.DIVIDEND
        if "利息" in biz_type:
            return CashEventType.INTEREST
        return CashEventType.INTERNAL_TRANSFER
