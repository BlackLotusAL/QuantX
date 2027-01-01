"""PMS Service: orchestrates statement importing, Freqtrade local sync, and analytics."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Optional

from modules.pms.importers.ant_fund import AntFundPDFImporter
from modules.pms.importers.binance import (
    BinanceFuturesCSVImporter,
    BinanceLedgerCSVImporter,
    BinanceSpotCSVImporter,
    BinanceStatementPDFImporter,
)
from modules.pms.importers.eastmoney import EastmoneyPDFImporter
from modules.pms.importers.okx import OKXFundingCSVImporter, OKXUnifiedTradeCSVImporter
from modules.pms.importers.za_bank import build_za_bank_batch, extract_za_bank_prefill
from modules.pms.metrics import PMSAnalyticsService
from shared.contracts import (
    ExecutionRecord,
    ExecutionSide,
    ImportBatch,
    ImportSummary,
    PortfolioSnapshotItem,
    SnapshotStatus,
    ZABankPrefillPayload,
)
from shared.decimal_utils import ZERO, make_dedup_hash, to_decimal
from shared.ports import LedgerRepo, StatementImporter


class PMSService:
    """Module 1 Application Service (owns PMS business workflows)."""

    def __init__(self, repo: LedgerRepo) -> None:
        self.repo = repo
        self.analytics = PMSAnalyticsService(repo)
        self.importers: list[StatementImporter] = [
            BinanceLedgerCSVImporter(),
            BinanceFuturesCSVImporter(),
            BinanceSpotCSVImporter(),
            BinanceStatementPDFImporter(),
            OKXUnifiedTradeCSVImporter(),
            OKXFundingCSVImporter(),
            EastmoneyPDFImporter(),
            AntFundPDFImporter(),
        ]

    def resolve_importer(self, file_path: Path) -> Optional[StatementImporter]:
        for imp in self.importers:
            if imp.can_handle(file_path):
                return imp
        return None

    def commit_batch(self, batch: ImportBatch) -> ImportSummary:
        ex_ins = self.repo.insert_executions(batch.executions)
        cash_ins = self.repo.insert_cash_events(batch.cash_events)
        snap_cnt = self.repo.upsert_balance_snapshots(batch.balance_snapshots)
        alerts = sum(1 for s in batch.balance_snapshots if s.status == SnapshotStatus.ALERT)
        return ImportSummary(
            institution=batch.institution,
            source_file=batch.source_file,
            executions_parsed=len(batch.executions),
            executions_inserted=ex_ins,
            cash_events_parsed=len(batch.cash_events),
            cash_events_inserted=cash_ins,
            snapshots_upserted=snap_cnt,
            snapshot_alerts=alerts,
            warnings=batch.warnings,
            diagnostics=batch.diagnostics,
        )

    def import_file(self, file_path: Path, password: Optional[str] = None) -> ImportSummary:
        importer = self.resolve_importer(file_path)
        if importer is None:
            raise ValueError(f"无法识别的账单文件格式: {file_path.name}（ZA Bank 请使用半自动核对导入）")
        batch = importer.parse(file_path, password=password)
        return self.commit_batch(batch)

    @staticmethod
    def _is_za_bank_investment_pdf(file_path: Path) -> bool:
        name = file_path.name.lower()
        return file_path.suffix.lower() == ".pdf" and "investment statement" in name

    def import_directory(
        self,
        dir_path: Path,
        password: Optional[str] = None,
        auto_confirm_za_bank: bool = True,
    ) -> dict:
        """Recursively scan a local folder and import all supported investment statements.

        Non-investment files (e.g. consumer bills, credit cards, bank cash statements)
        are cleanly recorded under `skipped` rather than treated as errors.
        """
        if not dir_path.exists() or not dir_path.is_dir():
            raise FileNotFoundError(f"目录不存在或不是文件夹: {dir_path}")

        candidates = sorted(
            [p for p in dir_path.rglob("*") if p.is_file() and p.suffix.lower() in (".csv", ".pdf")],
            key=lambda p: str(p).lower(),
        )
        return self.import_file_list(
            candidates,
            base_dir=dir_path,
            password=password,
            auto_confirm_za_bank=auto_confirm_za_bank,
        )

    def import_file_list(
        self,
        files: list[Path],
        base_dir: Optional[Path] = None,
        password: Optional[str] = None,
        auto_confirm_za_bank: bool = True,
    ) -> dict:
        """Import a mixed batch of files (used by both local folder scan and browser folder upload)."""
        results: list[dict] = []
        skipped: list[dict] = []
        errors: list[dict] = []
        za_bank_review: list[dict] = []

        for fp in files:
            rel_label = str(fp.relative_to(base_dir)) if (base_dir and fp.is_relative_to(base_dir)) else fp.name
            if fp.suffix.lower() not in (".csv", ".pdf"):
                skipped.append({"file": rel_label, "reason": "非 CSV/PDF 文件，已忽略"})
                continue

            importer = self.resolve_importer(fp)
            if importer is not None:
                try:
                    batch = importer.parse(fp, password=password)
                    summary = self.commit_batch(batch)
                    results.append(summary.model_dump())
                except Exception as exc:
                    errors.append({"file": rel_label, "error": str(exc)})
                continue

            if self._is_za_bank_investment_pdf(fp):
                try:
                    prefill = self.prefill_za_bank(fp)
                    if prefill.holdings or prefill.trades:
                        summary = self.confirm_za_bank(prefill)
                        results.append(summary.model_dump())
                    else:
                        skipped.append({"file": rel_label, "reason": "当月 ZA Bank 无持仓与交易记录，已跳过"})
                except Exception as exc:
                    errors.append({"file": rel_label, "error": str(exc)})
                continue

            skipped.append({"file": rel_label, "reason": "非五大投资机构标准账单，已按纯投资边界跳过"})

        return {
            "scanned": len(files),
            "results": results,
            "za_bank_review": za_bank_review,
            "skipped": skipped,
            "errors": errors,
        }

    def prefill_za_bank(self, file_path: Path) -> ZABankPrefillPayload:
        return extract_za_bank_prefill(file_path)

    def confirm_za_bank(self, payload: ZABankPrefillPayload) -> ImportSummary:
        batch = build_za_bank_batch(payload)
        return self.commit_batch(batch)

    def sync_freqtrade_sqlite(self, freqtrade_db_path: Path) -> ImportSummary:
        """One-click idempotent sync of closed & open trades from local Freqtrade SQLite DB."""
        if not freqtrade_db_path.exists():
            raise FileNotFoundError(f"未找到 Freqtrade 本地数据库: {freqtrade_db_path}")

        batch = ImportBatch(institution="binance_quant", source_file=freqtrade_db_path.name)
        conn = sqlite3.connect(str(freqtrade_db_path))
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute("SELECT * FROM trades").fetchall()
            for r in rows:
                tid = str(r["id"])
                pair = str(r["pair"])
                is_short = bool(r["is_short"]) if "is_short" in r.keys() else False
                quote = str(r["stake_currency"]) if "stake_currency" in r.keys() else "USDT"
                amt = to_decimal(r["amount"])
                open_rate = to_decimal(r["open_rate"])
                open_date = str(r["open_date"])
                fee_open = to_decimal(r["fee_open_cost"]) if "fee_open_cost" in r.keys() else ZERO

                batch.executions.append(
                    ExecutionRecord(
                        account="binance_quant",
                        symbol=pair,
                        market="CRYPTO_PERP" if ":" in pair else "CRYPTO_SPOT",
                        currency=quote,
                        side=ExecutionSide.SHORT_OPEN if is_short else ExecutionSide.LONG_OPEN,
                        qty=amt,
                        price=open_rate,
                        fee=abs(fee_open),
                        fee_currency=quote,
                        realized_pnl=ZERO,
                        traded_at=open_date,
                        dedup_hash=make_dedup_hash("ft_open", tid, pair, open_date),
                        external_id=f"ft_{tid}_open",
                    )
                )

                if not r["is_open"] and r["close_rate"]:
                    close_rate = to_decimal(r["close_rate"])
                    close_date = str(r["close_date"])
                    close_profit = to_decimal(r["close_profit_abs"]) if "close_profit_abs" in r.keys() else ZERO
                    fee_close = to_decimal(r["fee_close_cost"]) if "fee_close_cost" in r.keys() else ZERO
                    batch.executions.append(
                        ExecutionRecord(
                            account="binance_quant",
                            symbol=pair,
                            market="CRYPTO_PERP" if ":" in pair else "CRYPTO_SPOT",
                            currency=quote,
                            side=ExecutionSide.SHORT_CLOSE if is_short else ExecutionSide.LONG_CLOSE,
                            qty=amt,
                            price=close_rate,
                            fee=abs(fee_close),
                            fee_currency=quote,
                            realized_pnl=close_profit,
                            traded_at=close_date,
                            dedup_hash=make_dedup_hash("ft_close", tid, pair, close_date),
                            external_id=f"ft_{tid}_close",
                        )
                    )
        finally:
            conn.close()

        return self.commit_batch(batch)

    def sync_freqtrade_trades_payload(self, trades: list[dict], source_label: str = "freqtrade_api") -> ImportSummary:
        """Idempotently sync trades returned by Freqtrade REST API `/api/v1/trades`."""
        batch = ImportBatch(institution="binance_quant", source_file=source_label)
        for r in trades:
            tid = str(r.get("trade_id") or r.get("id") or "")
            pair = str(r.get("pair") or "")
            if not tid or not pair:
                continue
            is_short = bool(r.get("is_short", False))
            quote = str(r.get("stake_currency") or "USDT")
            amt = to_decimal(r.get("amount"))
            open_rate = to_decimal(r.get("open_rate"))
            open_date = str(r.get("open_date") or "")
            fee_open = to_decimal(r.get("fee_open_cost"))

            batch.executions.append(
                ExecutionRecord(
                    account="binance_quant",
                    symbol=pair,
                    market="CRYPTO_PERP" if ":" in pair else "CRYPTO_SPOT",
                    currency=quote,
                    side=ExecutionSide.SHORT_OPEN if is_short else ExecutionSide.LONG_OPEN,
                    qty=amt,
                    price=open_rate,
                    fee=abs(fee_open),
                    fee_currency=quote,
                    realized_pnl=ZERO,
                    traded_at=open_date,
                    dedup_hash=make_dedup_hash("ft_open", tid, pair, open_date),
                    external_id=f"ft_{tid}_open",
                )
            )
            if not r.get("is_open", True) and r.get("close_rate"):
                close_rate = to_decimal(r.get("close_rate"))
                close_date = str(r.get("close_date") or "")
                close_profit = to_decimal(r.get("close_profit_abs"))
                fee_close = to_decimal(r.get("fee_close_cost"))
                batch.executions.append(
                    ExecutionRecord(
                        account="binance_quant",
                        symbol=pair,
                        market="CRYPTO_PERP" if ":" in pair else "CRYPTO_SPOT",
                        currency=quote,
                        side=ExecutionSide.SHORT_CLOSE if is_short else ExecutionSide.LONG_CLOSE,
                        qty=amt,
                        price=close_rate,
                        fee=abs(fee_close),
                        fee_currency=quote,
                        realized_pnl=close_profit,
                        traded_at=close_date,
                        dedup_hash=make_dedup_hash("ft_close", tid, pair, close_date),
                        external_id=f"ft_{tid}_close",
                    )
                )
        return self.commit_batch(batch)

    def get_overview(
        self,
        account: Optional[str] = None,
        currency: Optional[str] = None,
        platform: Optional[str] = None,
    ) -> dict:
        return self.analytics.build_overview(
            account_filter=account,
            currency_filter=currency,
            platform_filter=platform,
        )

    def get_portfolio_snapshot(self) -> list[PortfolioSnapshotItem]:
        return self.analytics.get_portfolio_snapshot()
