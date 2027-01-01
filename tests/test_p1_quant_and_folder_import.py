"""P1 Acceptance & Unit Tests: QuantXBaseStrategy, 3-Gate Eval, RiskGuard 5% Kill Switch, Freqtrade Sync & Folder Import."""

from __future__ import annotations

import glob
import re
import sqlite3
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from modules.quant.base_strategy import QuantXBaseStrategy, compute_max_stake_for_risk

import os

REAL_BILLS_ROOT = Path(os.environ.get("QUANTX_BILLS_DIR") or (Path.home() / "Desktop" / "账单"))


def _has_real_bills() -> bool:
    try:
        return REAL_BILLS_ROOT.exists()
    except OSError:
        return False


class MockFreqtradeEngine:
    """Deterministic mock implementing QuantEnginePort for RiskGuard & REST sync tests."""

    def __init__(self, equity_usdt: Decimal = Decimal("10000")) -> None:
        self.equity = equity_usdt
        self.stop_buy_calls = 0
        self.force_exit_calls = 0
        self.mock_trades: list[dict] = []

    def health_check(self) -> dict:
        return {"status": "DRY-RUN", "url": "http://127.0.0.1:8080", "strategy": "QuantXDemoMomentum5m", "timeframe": "5m"}

    def get_balance_usdt(self) -> Decimal:
        return self.equity

    def get_open_positions(self) -> list[dict]:
        return [
            {
                "trade_id": 1,
                "pair": "BTC/USDT:USDT",
                "is_short": False,
                "leverage": 10.0,
                "stake_amount": "400.00",
                "open_rate": "95000.00",
                "current_rate": "94000.00",
                "liquidation_price": "86000.00",
                "liquidation_buffer_pct": "8.51",
                "profit_abs": "-42.10",
                "profit_pct": "-10.52",
            }
        ]

    def get_all_trades(self, limit: int = 500) -> list[dict]:
        return self.mock_trades

    def stop_buy(self) -> bool:
        self.stop_buy_calls += 1
        return True

    def force_exit_all(self) -> bool:
        self.force_exit_calls += 1
        return True


def test_base_strategy_single_trade_2pct_risk_cap_without_leverage_cap():
    # Equity = 10,000 USDT, stoploss = -5%, leverage = 10x -> max loss = 200 USDT
    # Notional cap = 200 / 0.05 = 4,000 USDT -> margin stake cap = 4,000 / 10 = 400 USDT
    cap_10x = compute_max_stake_for_risk(Decimal("10000"), Decimal("-0.05"), Decimal("10"))
    assert cap_10x == Decimal("400")

    # High leverage (25x allowed — no leverage cap), margin stake scales down to keep max loss == 200 USDT
    cap_25x = compute_max_stake_for_risk(Decimal("10000"), Decimal("-0.05"), Decimal("25"))
    assert cap_25x == Decimal("160")

    class _Wallets:
        def get_total_stake_amount(self) -> float:
            return 10000.0

    strat = QuantXBaseStrategy()
    strat.stoploss = -0.05
    strat.wallets = _Wallets()

    clamped = strat.custom_stake_amount(
        pair="BTC/USDT:USDT",
        current_time=datetime.now(timezone.utc),
        current_rate=95000.0,
        proposed_stake=2000.0,
        min_stake=10.0,
        max_stake=5000.0,
        leverage=10.0,
        entry_tag=None,
        side="long",
    )
    assert clamped == pytest.approx(400.0)

    # Reject trade if cap falls below exchange min_stake
    rejected = strat.custom_stake_amount(
        pair="BTC/USDT:USDT",
        current_time=datetime.now(timezone.utc),
        current_rate=95000.0,
        proposed_stake=2000.0,
        min_stake=500.0,
        max_stake=5000.0,
        leverage=10.0,
        entry_tag=None,
        side="long",
    )
    assert rejected == 0.0


def test_p1_three_gate_eval_rejects_lookahead_and_accepts_clean_strategy(tmp_path: Path):
    engine = MockFreqtradeEngine()
    # 1. BadLookaheadDemo (located in tests/fixtures) MUST be intercepted at Gate 1
    bad_app = create_app(
        db_path=tmp_path / "p1_eval_bad.db",
        quant_engine=engine,
        strategies_dir=Path(__file__).resolve().parent / "fixtures",
    )
    bad_client = TestClient(bad_app)
    r_bad = bad_client.post(
        "/api/quant/eval",
        json={
            "strategy_name": "BadLookaheadDemo",
            "oos_metrics": {"sharpe": 3.5, "max_dd_pct": 5.0, "trades": 120},
            "run_freqtrade_cli": False,
        },
    )
    assert r_bad.status_code == 200
    bad_data = r_bad.json()
    assert bad_data["gate1_passed"] is False
    assert bad_data["verdict"] == "REJECT"
    assert any("shift(-1)" in f for f in bad_data["report"]["gate1"]["lookahead_flags"])

    # Production strategies folder must NOT expose BadLookaheadDemo in UI dropdown
    app = create_app(db_path=tmp_path / "p1_eval.db", quant_engine=engine)
    client = TestClient(app)
    avail = client.get("/api/quant/status").json()["available_strategies"]
    assert "BadLookaheadDemo" not in avail
    assert "QuantXDemoMomentum5m" in avail

    # 2. Clean strategy with weak OOS MUST be rejected at Gate 2
    r_weak = client.post(
        "/api/quant/eval",
        json={
            "strategy_name": "QuantXDemoMomentum5m",
            "oos_metrics": {"sharpe": 0.7, "max_dd_pct": 25.0, "trades": 25},
            "run_freqtrade_cli": False,
        },
    )
    assert r_weak.status_code == 200
    assert r_weak.json()["gate1_passed"] is True
    assert r_weak.json()["verdict"] == "REJECT"
    assert r_weak.json()["trial_index"] == 1

    # 3. Clean strategy passing Gate 1 + Gate 2 -> PASS & READY_FOR_DRY_RUN
    r_pass = client.post(
        "/api/quant/eval",
        json={
            "strategy_name": "QuantXDemoMomentum5m",
            "oos_metrics": {"sharpe": 1.65, "max_dd_pct": 11.2, "trades": 84},
            "run_freqtrade_cli": False,
        },
    )
    assert r_pass.status_code == 200
    pass_data = r_pass.json()
    assert pass_data["gate1_passed"] is True
    assert pass_data["verdict"] == "PASS"
    assert pass_data["trial_index"] == 2
    assert pass_data["report"]["gate3"]["status"] == "READY_FOR_DRY_RUN"

    # 4. Built-in causal OOS simulation runs end-to-end when no oos_metrics supplied
    r_auto = client.post(
        "/api/quant/eval",
        json={"strategy_name": "QuantXDemoMomentum5m", "run_freqtrade_cli": False},
    )
    assert r_auto.status_code == 200
    auto_data = r_auto.json()
    assert auto_data["gate1_passed"] is True
    assert auto_data["oos_trades"] is not None

    runs = client.get("/api/quant/eval-runs").json()
    assert len(runs) == 3


def test_p1_riskguard_5pct_daily_drawdown_kill_switch(tmp_path: Path):
    engine = MockFreqtradeEngine(equity_usdt=Decimal("10000"))
    app = create_app(db_path=tmp_path / "p1_risk.db", quant_engine=engine)
    client = TestClient(app)

    # Tick 1: Day start baseline = 10,000 USDT -> 0% DD
    r1 = client.post("/api/quant/risk/check", json={"trade_date_utc": "2027-01-02"}).json()
    assert r1["state"]["daily_drawdown_pct"] == "0.00"
    assert r1["state"]["circuit_breaker_active"] is False
    assert engine.stop_buy_calls == 0

    # Tick 2: Drop to 9,600 USDT (4.00% DD < 5.00%) -> No kill switch
    engine.equity = Decimal("9600")
    r2 = client.post("/api/quant/risk/check", json={"trade_date_utc": "2027-01-02"}).json()
    assert r2["state"]["daily_drawdown_pct"] == "4.00"
    assert r2["state"]["circuit_breaker_active"] is False
    assert engine.stop_buy_calls == 0

    # Tick 3: Drop to 9,490 USDT (5.10% DD >= 5.00%) -> MUST trigger /stopbuy + /forceexit all
    engine.equity = Decimal("9490")
    r3 = client.post("/api/quant/risk/check", json={"trade_date_utc": "2027-01-02"}).json()
    assert r3["state"]["daily_drawdown_pct"] == "5.10"
    assert r3["state"]["circuit_breaker_active"] is True
    assert engine.stop_buy_calls == 1
    assert engine.force_exit_calls == 1
    assert "stopbuy:True" in r3["actions_taken"]
    assert "forceexit_all:True" in r3["actions_taken"]

    # Manual reset unlocks circuit breaker
    r_reset = client.post("/api/quant/risk/reset").json()
    assert r_reset["state"]["circuit_breaker_active"] is False


def test_p1_freqtrade_sqlite_and_rest_sync_idempotency(tmp_path: Path):
    # Create synthetic Freqtrade SQLite DB
    ft_db = tmp_path / "tradesv3.dryrun.sqlite"
    conn = sqlite3.connect(str(ft_db))
    conn.execute(
        """
        CREATE TABLE trades (
            id INTEGER PRIMARY KEY,
            pair TEXT,
            is_open INTEGER,
            is_short INTEGER,
            stake_currency TEXT,
            amount REAL,
            open_rate REAL,
            open_date TEXT,
            close_rate REAL,
            close_date TEXT,
            close_profit_abs REAL,
            fee_open_cost REAL,
            fee_close_cost REAL
        )
        """
    )
    conn.execute(
        """
        INSERT INTO trades VALUES
        (1, 'BTC/USDT:USDT', 0, 0, 'USDT', 0.01, 95000.0, '2027-01-02 01:00:00', 96500.0, '2027-01-02 02:00:00', 14.05, 0.475, 0.4825),
        (2, 'ETH/USDT:USDT', 1, 1, 'USDT', 0.2, 3400.0, '2027-01-02 02:10:00', NULL, NULL, 0.0, 0.34, 0.0)
        """
    )
    conn.commit()
    conn.close()

    app = create_app(db_path=tmp_path / "p1_sync.db", quant_engine=MockFreqtradeEngine())
    client = TestClient(app)

    # Sync #1 -> inserts 3 executions (trade 1 open + close, trade 2 open)
    r1 = client.post("/api/pms/import/freqtrade-sync", json={"db_path": str(ft_db)}).json()
    assert r1["executions_parsed"] == 3
    assert r1["executions_inserted"] == 3

    # Sync #2 -> 0 duplicates
    r2 = client.post("/api/pms/import/freqtrade-sync", json={"db_path": str(ft_db)}).json()
    assert r2["executions_inserted"] == 0


@pytest.mark.skipif(not _has_real_bills(), reason="Local real bills directory not accessible")
def test_folder_import_on_real_bills_directory(tmp_path: Path):
    """Directly import local bills directory via POST /api/pms/import/folder."""
    app = create_app(db_path=tmp_path / "folder_real.db", quant_engine=MockFreqtradeEngine())
    client = TestClient(app)

    pw_files = glob.glob(str(REAL_BILLS_ROOT / "东方财富" / "*密码*.txt"))
    em_pwd = re.search(r"(\d+)", Path(pw_files[0]).name).group(1) if pw_files else None

    r = client.post(
        "/api/pms/import/folder",
        json={
            "folder_path": str(REAL_BILLS_ROOT),
            "pdf_password": em_pwd,
            "auto_confirm_za_bank": True,
        },
    )
    assert r.status_code == 200
    data = r.json()
    assert len(data["errors"]) == 0
    # Must import all 5 investment institutions cleanly
    insts = {item["institution"] for item in data["results"]}
    assert {"binance", "okx", "eastmoney", "ant_fund", "za_bank"}.issubset(insts)
    # Credit card PDFs MUST NOT be misclassified as eastmoney!
    imported_files = [item["source_file"] for item in data["results"]]
    assert not any("信用卡" in f for f in imported_files)
    # Must cleanly skip consumer bills (credit card / alipay csv / bank statements) without error
    assert len(data["skipped"]) >= 4

    # Strictly ONLY the 4 canonical currencies (CNY, HKD, USD, USDT) — no ALPHA_903 / altcoin currency groups!
    overview = client.get("/api/pms/overview").json()
    ccys = {g["currency"] for g in overview["currency_groups"]}
    assert ccys.issubset({"CNY", "HKD", "USD", "USDT"})
    assert ccys == {"CNY", "HKD", "USD", "USDT"}
    # All 5 platforms present with data
    plat_with_data = {p["id"] for p in overview["platforms"] if p["has_data"]}
    assert plat_with_data == {"eastmoney", "ant_fund", "za_bank", "binance", "okx"}

    # Running folder import a 2nd time must be 100% idempotent (0 new executions)
    r2 = client.post(
        "/api/pms/import/folder",
        json={
            "folder_path": str(REAL_BILLS_ROOT),
            "pdf_password": em_pwd,
            "auto_confirm_za_bank": True,
        },
    ).json()
    assert sum(item["executions_inserted"] for item in r2["results"]) == 0
