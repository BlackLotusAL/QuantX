"""P0 Acceptance & Unit Test Suite for QuantX Module 1 (PMS) & Terminal API."""

from __future__ import annotations

import glob
import os
import re
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from modules.pms.ledger import SQLiteLedgerRepo
from modules.pms.metrics import PMSAnalyticsService
from modules.pms.service import PMSService
from shared.contracts import (
    BalanceSnapshotRecord,
    CashEventRecord,
    CashEventType,
    ExecutionRecord,
    ExecutionSide,
    SnapshotStatus,
    ZABankHoldingDraft,
    ZABankPrefillPayload,
    ZABankTradeDraft,
)
from shared.decimal_utils import make_dedup_hash

import os

REAL_BILLS_ROOT = Path(os.environ.get("QUANTX_BILLS_DIR") or (Path.home() / "Desktop" / "账单"))


def _has_real_bills() -> bool:
    try:
        return REAL_BILLS_ROOT.exists()
    except OSError:
        return False


def test_moving_weighted_average_cost_and_native_isolation(tmp_path: Path):
    repo = SQLiteLedgerRepo(tmp_path / "test.db")
    svc = PMSService(repo)

    execs = [
        # Buy 10 @ 100, fee 2 => total cost 1002, avg = 100.2
        ExecutionRecord(
            account="za_bank",
            symbol="QQQ",
            market="US",
            currency="USD",
            side=ExecutionSide.BUY,
            qty=Decimal("10"),
            price=Decimal("100"),
            fee=Decimal("2"),
            fee_currency="USD",
            traded_at="2026-01-01 10:00:00",
            dedup_hash=make_dedup_hash("t1"),
        ),
        # Buy 10 @ 120, fee 2 => total cost 2204, qty 20, avg = 110.2
        ExecutionRecord(
            account="za_bank",
            symbol="QQQ",
            market="US",
            currency="USD",
            side=ExecutionSide.BUY,
            qty=Decimal("10"),
            price=Decimal("120"),
            fee=Decimal("2"),
            fee_currency="USD",
            traded_at="2026-01-02 10:00:00",
            dedup_hash=make_dedup_hash("t2"),
        ),
        # Partial sell 5 @ 130, fee 1 => remaining qty 15, avg stays 110.2, realized = 5*(130-110.2)-1 = 98
        ExecutionRecord(
            account="za_bank",
            symbol="QQQ",
            market="US",
            currency="USD",
            side=ExecutionSide.SELL,
            qty=Decimal("5"),
            price=Decimal("130"),
            fee=Decimal("1"),
            fee_currency="USD",
            traded_at="2026-01-03 10:00:00",
            dedup_hash=make_dedup_hash("t3"),
        ),
        # HKD holding (isolated native currency)
        ExecutionRecord(
            account="za_bank",
            symbol="09988.HK",
            market="HK",
            currency="HKD",
            side=ExecutionSide.BUY,
            qty=Decimal("200"),
            price=Decimal("80"),
            fee=Decimal("0"),
            fee_currency="HKD",
            traded_at="2026-01-04 10:00:00",
            dedup_hash=make_dedup_hash("t4"),
        ),
    ]
    assert repo.insert_executions(execs) == 4
    # Idempotency check: inserting same records again inserts 0
    assert repo.insert_executions(execs) == 0
    assert repo.insert_executions(execs) == 0

    repo.upsert_balance_snapshots(
        [
            BalanceSnapshotRecord(
                account="za_bank",
                symbol_or_cash="QQQ",
                currency="USD",
                official_qty=Decimal("15"),
                computed_qty=Decimal("15"),
                reference_price=Decimal("140"),
                market_value=Decimal("2100"),
                snapshot_date="2026-01-31",
            )
        ]
    )

    overview = svc.get_overview()
    ccy_map = {g["currency"]: g for g in overview["currency_groups"]}
    assert "USD" in ccy_map and "HKD" in ccy_map

    qqq = next(h for h in overview["holdings"] if h["symbol"] == "QQQ")
    assert Decimal(qqq["qty"]) == Decimal("15")
    assert Decimal(qqq["avg_cost"]) == Decimal("110.2")
    assert Decimal(qqq["realized_pnl"]) == Decimal("98.00")
    assert qqq["assertion_status"] == "OK"
    assert Decimal(qqq["group_weight_pct"]) == Decimal("100.00")

    # Privacy-by-schema contract verification
    ps = svc.get_portfolio_snapshot()
    assert len(ps) == 2
    for item in ps:
        dumped = item.model_dump()
        assert set(dumped.keys()) == {
            "account",
            "symbol",
            "market",
            "currency",
            "avg_cost",
            "reference_price",
            "unrealized_pnl_pct",
            "group_weight_pct",
        }


def test_api_ui_and_balance_assertion_tamper_alert(tmp_path: Path):
    app = create_app(db_path=tmp_path / "api_test.db")
    client = TestClient(app)

    # Dark financial terminal HTML served at /
    r_home = client.get("/")
    assert r_home.status_code == 200
    assert "quantx" in r_home.text.lower()

    # Confirm a synthetic ZA Bank statement via API
    payload = ZABankPrefillPayload(
        source_file="Investment Statement_202612.pdf",
        period_start="2026-11-01",
        period_end="2026-11-30",
        statement_date="2026-12-02",
        official_total_hkd="5158.38",
        computed_total_hkd="5158.38",
        total_hkd_diff="0.00",
        holdings=[
            ZABankHoldingDraft(
                symbol="QQQ",
                name="QQQ ETF",
                market="US",
                currency="USD",
                opening_qty="0",
                closing_qty="1",
                reference_price="658.15",
                market_value="658.15",
                hkd_equivalent="5158.38",
            )
        ],
        trades=[
            ZABankTradeDraft(
                trade_date="2026-11-23",
                settlement_date="2026-11-24",
                symbol="QQQ",
                market="US",
                currency="USD",
                side="BUY",
                qty="1",
                price="650.00",
                fee="1.99",
                amount="651.99",
            )
        ],
    )
    r_conf = client.post("/api/pms/import/za-bank/confirm", json=payload.model_dump())
    assert r_conf.status_code == 200
    assert r_conf.json()["snapshot_alerts"] == 0

    snaps = client.get("/api/pms/snapshots").json()
    assert len(snaps) == 1
    assert snaps[0]["status"] == "OK"
    snap_id = snaps[0]["id"]

    # Acceptance Criterion 3: Tamper snapshot official_qty by +1.00 -> MUST trigger ALERT
    r_tamper = client.patch(f"/api/pms/snapshots/{snap_id}", json={"official_qty": "2"})
    assert r_tamper.status_code == 200
    tampered = r_tamper.json()
    assert tampered["status"] == "ALERT"
    assert Decimal(tampered["diff"]) == Decimal("1")

    sys_status = client.get("/api/system/status").json()
    assert sys_status["pms"]["status"] == "ALERT"
    assert sys_status["pms"]["alert_count"] == 1


@pytest.mark.skipif(not _has_real_bills(), reason="Local real bills directory not accessible")
def test_p0_real_five_institutions_acceptance(tmp_path: Path):
    """End-to-end P0 acceptance verification against all 5 real investment institutions."""
    app = create_app(db_path=tmp_path / "real_bills.db")
    pms: PMSService = app.state.pms
    repo: SQLiteLedgerRepo = app.state.repo
    client = TestClient(app)

    # Locate real files
    bn_ledger = Path(glob.glob(str(REAL_BILLS_ROOT / "Binance" / "*交易流水*.csv"))[0])
    bn_fut = Path(glob.glob(str(REAL_BILLS_ROOT / "Binance" / "*合约交易历史*.csv"))[0])
    bn_spot = Path(glob.glob(str(REAL_BILLS_ROOT / "Binance" / "*现货交易历史*.csv"))[0])
    bn_pdf = Path(glob.glob(str(REAL_BILLS_ROOT / "Binance" / "AccountStatementPeriod*.pdf"))[0])
    okx_uni = Path(glob.glob(str(REAL_BILLS_ROOT / "OKX" / "*统一交易账单*.csv"))[0])
    okx_fund = Path(glob.glob(str(REAL_BILLS_ROOT / "OKX" / "*资金账单*.csv"))[0])
    em_pdf = REAL_BILLS_ROOT / "东方财富" / "电子对账单.pdf"
    ant_pdf = Path(glob.glob(str(REAL_BILLS_ROOT / "支付宝" / "*.pdf"))[0])
    za_pdf = REAL_BILLS_ROOT / "ZA Bank" / "Investment Statement_202612.pdf"

    # Read Eastmoney password dynamically without printing it
    pw_files = glob.glob(str(REAL_BILLS_ROOT / "东方财富" / "*密码*.txt"))
    em_pwd = re.search(r"(\d+)", Path(pw_files[0]).name).group(1) if pw_files else None

    # 1. Run imports (Round 1)
    r_bn_led = pms.import_file(bn_ledger)
    r_bn_fut = pms.import_file(bn_fut)
    r_bn_spot = pms.import_file(bn_spot)
    r_bn_pdf = pms.import_file(bn_pdf)
    r_okx_uni = pms.import_file(okx_uni)
    r_okx_fund = pms.import_file(okx_fund)
    r_em = pms.import_file(em_pdf, password=em_pwd)
    r_ant = pms.import_file(ant_pdf)

    # Assert Acceptance Criterion 1: Accuracy across all 5 institutions
    # (a) OKX 0 continuity mismatches
    assert r_okx_uni.diagnostics["balance_continuity_mismatches"] == 0
    assert r_okx_fund.diagnostics["balance_equation_mismatches"] == 0

    # (b) Binance Futures Realized PnL diff == 0.00
    bn_led_rpnl = Decimal(str(r_bn_led.diagnostics["futures_realized_pnl_usdt"]))
    bn_fut_rpnl = Decimal(str(r_bn_fut.diagnostics["realized_pnl_usdt"]))
    assert bn_led_rpnl - bn_fut_rpnl == Decimal("0")
    assert r_bn_spot.executions_parsed == 34
    assert r_bn_pdf.snapshots_upserted >= 4

    # (c) Eastmoney encrypted PDF + Ant Fund 188 trades
    assert r_em.diagnostics["holdings_snapshots"] >= 1
    assert r_em.diagnostics["ledger_rows"] == 373
    assert r_ant.executions_parsed == 188

    # (d) ZA Bank prefill period != filename month, HKD diff <= 0.01, confirm -> 0 alerts
    za_prefill = pms.prefill_za_bank(za_pdf)
    assert za_prefill.period_start == "2026-11-01"
    assert za_prefill.period_end == "2026-11-30"
    assert abs(Decimal(za_prefill.total_hkd_diff)) <= Decimal("0.01")
    r_za = pms.confirm_za_bank(za_prefill)
    assert r_za.snapshot_alerts == 0

    counts_after_run1 = repo.count_rows()
    assert counts_after_run1["executions"] > 1000
    assert counts_after_run1["balance_snapshots"] >= 10

    # 2. Assert Acceptance Criterion 2: Importing same files 3 times yields 0 new rows on runs 2 & 3
    for _ in range(2):
        assert pms.import_file(bn_ledger).cash_events_inserted == 0
        assert pms.import_file(bn_fut).executions_inserted == 0
        assert pms.import_file(bn_spot).executions_inserted == 0
        assert pms.import_file(okx_uni).executions_inserted == 0
        assert pms.import_file(okx_fund).cash_events_inserted == 0
        assert pms.import_file(em_pdf, password=em_pwd).executions_inserted == 0
        assert pms.import_file(ant_pdf).executions_inserted == 0
        assert pms.confirm_za_bank(za_prefill).executions_inserted == 0
    assert repo.count_rows() == counts_after_run1

    # 3. Assert Acceptance Criterion 3: Tampering snapshot balance by +1.00 triggers ALERT
    snaps = client.get("/api/pms/snapshots").json()
    target = snaps[0]
    new_qty = str(Decimal(target["official_qty"]) + Decimal("1.00"))
    resp = client.patch(f"/api/pms/snapshots/{target['id']}", json={"official_qty": new_qty})
    assert resp.status_code == 200
    assert resp.json()["status"] == "ALERT"
    assert client.get("/api/pms/overview").json()["alert_count"] >= 1
