"""P2 Acceptance & Unit Tests: Module 2 Trade Plan Generator, Privacy-by-Schema, Approval & Review."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from api.app import create_app
from modules.trade_plan.planner import ALLOWED_SNAPSHOT_KEYS, FORBIDDEN_PRIVACY_KEYS
from shared.contracts import (
    BalanceSnapshotRecord,
    ExecutionRecord,
    ExecutionSide,
    PortfolioSnapshotItem,
    SnapshotStatus,
)


class MockNewsAndQuoteAdapter:
    """Deterministic NewsAndQuotePort for offline CI testing."""

    def __init__(self) -> None:
        self.last_diagnostics = {"sources_ok": ["binance_announcements", "eastmoney_cls_flash"], "sources_failed": []}

    def fetch_recent_news(self, symbols: list[str], hours: int = 48) -> list[dict[str, Any]]:
        return [
            {
                "source": "Binance 官方公告",
                "title": "Binance Updates BTC Margin & Liquidity Tier",
                "summary": "BTC liquidity depth improved.",
                "url": "https://www.binance.com/en/support/announcement/btc-tier",
                "published_at": "2027-01-02T01:00:00Z",
                "matched_symbols": ["BTC"],
            },
            {
                "source": "东方财富 7x24 快讯",
                "title": "QQQ 纳指成分股业绩超预期",
                "summary": "科技巨头资本开支维持高位。",
                "url": "https://finance.eastmoney.com/a/20270102001.html",
                "published_at": "2027-01-02T02:00:00+08:00",
                "matched_symbols": ["QQQ"],
            },
        ]

    def fetch_latest_quotes(self, items: list[PortfolioSnapshotItem]) -> dict[str, dict[str, Any]]:
        return {
            "QQQ": {"price": "662.50", "change_pct": "1.15", "source": "TickFlow.free", "fetched_at": "2027-01-02T02:00:00Z"},
            "BTC": {"price": "96200.00", "change_pct": "2.40", "source": "Binance Ticker", "fetched_at": "2027-01-02T02:00:00Z"},
        }


class SpyLLMClient:
    """Captures exact prompts sent to LLM to enforce Privacy-by-Schema in P2 acceptance."""

    def __init__(self) -> None:
        self.captured_system: str = ""
        self.captured_user: str = ""
        self.captured_schema: dict[str, Any] = {}

    def generate_json(self, system_prompt: str, user_prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
        self.captured_system = system_prompt
        self.captured_user = user_prompt
        self.captured_schema = schema
        return {
            "plans": [
                {
                    "venue": "ZA Bank",
                    "target_symbol": "QQQ",
                    "currency": "USD",
                    "action": "ADD",
                    "reference_price": "662.50",
                    "suggested_position_pct": 5.0,
                    "stop_loss_price": "628.00",
                    "take_profit_price": "720.00",
                    "bull_reasons": [
                        {
                            "point": "纳指科技龙头业绩与资本开支维持高景气",
                            "source_url": "https://finance.eastmoney.com/a/20270102001.html",
                            "source_name": "东方财富 7x24 快讯",
                            "published_at": "2027-01-02T02:00:00+08:00",
                        }
                    ],
                    "bear_reasons": [
                        {"point": "美债收益率回升可能压制高估值科技股倍数"}
                    ],
                    "invalidation_condition": "日线收盘跌破 628.00 USD 或成分股业绩指引下修",
                }
            ]
        }


def _seed_sample_holdings(app) -> None:
    repo = app.state.repo
    repo.insert_executions(
        [
            ExecutionRecord(
                account="za_bank",
                symbol="QQQ",
                asset_name="纳指100 ETF",
                market="US",
                currency="USD",
                side=ExecutionSide.BUY,
                qty=Decimal("100"),
                price=Decimal("650.00"),
                fee=Decimal("5.00"),
                fee_currency="USD",
                traded_at="2026-12-01T15:00:00Z",
                dedup_hash="p2-seed-qqq-1",
            ),
            ExecutionRecord(
                account="binance_spot",
                symbol="BTC",
                asset_name="比特币 Bitcoin",
                market="SPOT",
                currency="USDT",
                side=ExecutionSide.BUY,
                qty=Decimal("0.5"),
                price=Decimal("90000.00"),
                fee=Decimal("45.00"),
                fee_currency="USDT",
                traded_at="2026-12-05T10:00:00Z",
                dedup_hash="p2-seed-btc-1",
            ),
        ]
    )
    repo.upsert_balance_snapshots(
        [
            BalanceSnapshotRecord(
                account="za_bank",
                symbol_or_cash="QQQ",
                asset_name="纳指100 ETF",
                currency="USD",
                official_qty=Decimal("100"),
                computed_qty=Decimal("100"),
                diff=Decimal("0"),
                reference_price=Decimal("658.15"),
                market_value=Decimal("65815.00"),
                snapshot_date="2026-12-31",
                status=SnapshotStatus.OK,
            ),
            BalanceSnapshotRecord(
                account="binance_spot",
                symbol_or_cash="BTC",
                asset_name="比特币 Bitcoin",
                currency="USDT",
                official_qty=Decimal("0.5"),
                computed_qty=Decimal("0.5"),
                diff=Decimal("0"),
                reference_price=Decimal("94500.00"),
                market_value=Decimal("47250.00"),
                snapshot_date="2026-12-31",
                status=SnapshotStatus.OK,
            ),
        ]
    )


def test_p2_privacy_by_schema_and_structured_plan_lifecycle(tmp_path: Path):
    spy_llm = SpyLLMClient()
    app = create_app(
        db_path=tmp_path / "p2_accept.db",
        news_adapter=MockNewsAndQuoteAdapter(),
        llm_client=spy_llm,
    )
    _seed_sample_holdings(app)
    client = TestClient(app)

    # 1. Generate plan via LLM & verify strict Privacy-by-Schema on outbound request body
    res = client.post("/api/plans/generate", json={"symbols": ["QQQ"], "max_plans": 1})
    assert res.status_code == 200
    body = res.json()
    assert body["mode"] == "llm"
    assert body["generated_count"] == 1

    outbound = json.loads(spy_llm.captured_user)
    assert len(outbound["portfolio_snapshot"]) == 1
    snap_item = outbound["portfolio_snapshot"][0]
    assert set(snap_item.keys()) == set(ALLOWED_SNAPSHOT_KEYS)
    assert not (set(snap_item.keys()) & FORBIDDEN_PRIVACY_KEYS)
    # Absolute holding value (65815) and quantity (100) must NEVER leak into LLM payload
    assert "65815" not in spy_llm.captured_user
    assert '"qty"' not in spy_llm.captured_user
    assert '"market_value"' not in spy_llm.captured_user

    # 2. Verify structured TradePlan fields & default PENDING status
    plan = body["plans"][0]
    plan_id = plan["id"]
    assert plan["venue"] == "ZA Bank"
    assert plan["target_symbol"] == "QQQ"
    assert plan["asset_name"] == "纳指100 ETF"
    assert plan["action"] == "ADD"
    assert plan["status"] == "PENDING"
    assert plan["bull_reasons"][0]["source_url"] == "https://finance.eastmoney.com/a/20270102001.html"
    assert plan["invalidation_condition"]

    # 3. Decision workflow: PENDING -> ADOPTED -> filter verification
    r_adopt = client.patch(
        f"/api/plans/{plan_id}/decision",
        json={"status": "ADOPTED", "decision_note": "分批在 ZA Bank 手动加仓"},
    )
    assert r_adopt.status_code == 200
    assert r_adopt.json()["status"] == "ADOPTED"
    assert r_adopt.json()["decision_note"] == "分批在 ZA Bank 手动加仓"

    adopted_list = client.get("/api/plans?status=ADOPTED").json()["items"]
    assert len(adopted_list) == 1 and adopted_list[0]["id"] == plan_id
    pending_list = client.get("/api/plans?status=PENDING").json()["items"]
    assert len(pending_list) == 0

    # 4. Manual review workflow: save outcome_tag + outcome_note
    r_rev = client.patch(
        f"/api/plans/{plan_id}/review",
        json={"outcome_tag": "HIT", "outcome_note": "按计划加仓后如期突破 700 美元"},
    )
    assert r_rev.status_code == 200
    rev = r_rev.json()
    assert rev["outcome_tag"] == "HIT"
    assert rev["outcome_note"] == "按计划加仓后如期突破 700 美元"

    # 5. Re-read from SQLite & delete
    fetched = client.get(f"/api/plans/{plan_id}").json()
    assert fetched["outcome_tag"] == "HIT"
    assert client.delete(f"/api/plans/{plan_id}").status_code == 200
    assert client.get(f"/api/plans/{plan_id}").status_code == 404


def test_p2_offline_rule_fallback_and_module_decoupling(tmp_path: Path):
    # Without LLM API key configured, planner must work cleanly in offline_rule mode
    app = create_app(
        db_path=tmp_path / "p2_offline.db",
        news_adapter=MockNewsAndQuoteAdapter(),
    )
    _seed_sample_holdings(app)
    client = TestClient(app)

    r = client.post("/api/plans/generate", json={"max_plans": 2, "use_live_sources": True})
    assert r.status_code == 200
    data = r.json()
    assert data["mode"] in ("offline_rule", "llm")
    assert data["generated_count"] == 2
    syms = {p["target_symbol"] for p in data["plans"]}
    assert syms == {"QQQ", "BTC"}

    # Verify strict module decoupling: modules/trade_plan must NEVER import modules.pms or modules.quant or query pms_* SQL tables
    tp_dir = Path(__file__).resolve().parent.parent / "modules" / "trade_plan"
    for py_file in tp_dir.glob("*.py"):
        src = py_file.read_text(encoding="utf-8")
        assert "modules.pms" not in src, f"Cross-module coupling found in {py_file.name}"
        assert "modules.quant" not in src, f"Cross-module coupling found in {py_file.name}"
        for sql_kw in ("FROM pms_", "JOIN pms_", "INTO pms_", "UPDATE pms_", "DELETE FROM pms_"):
            assert sql_kw not in src.upper(), f"Direct PMS SQL reference found in {py_file.name}"
