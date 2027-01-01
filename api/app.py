"""FastAPI application serving QuantX Module 1 (PMS), Module 2 (Trade Plan), Module 3 (Quant), and Web UI."""

from __future__ import annotations

import shutil
import tempfile
from decimal import Decimal
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from modules.pms.ledger import SQLiteLedgerRepo
from modules.pms.service import PMSService
from modules.quant.eval_cli import QuantEvaluator
from modules.quant.freqtrade_adapter import FreqtradeRestAdapter
from modules.quant.repo import SQLiteQuantRepo
from modules.quant.risk_guard import DEFAULT_KILL_SWITCH_PCT, RiskGuard
from modules.trade_plan.llm_client import OpenAICompatibleLLMClient
from modules.trade_plan.planner import TradePlanService
from modules.trade_plan.sources import FreeNewsAndQuoteAdapter
from modules.trade_plan.store import SQLiteTradePlanStore
from shared.config import get_settings
from shared.contracts import PlanOutcomeTag, PlanStatus, ZABankPrefillPayload
from shared.decimal_utils import to_decimal
from shared.ports import LLMClientPort, NewsAndQuotePort

PROJECT_ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = PROJECT_ROOT / "web"
DEFAULT_STRATEGIES_DIR = PROJECT_ROOT / "freqtrade_data" / "user_data" / "strategies"
DEFAULT_FT_CONFIG = PROJECT_ROOT / "freqtrade_data" / "config.json"


class SnapshotUpdateRequest(BaseModel):
    official_qty: str


class FolderImportRequest(BaseModel):
    folder_path: str
    pdf_password: Optional[str] = None
    auto_confirm_za_bank: bool = True


class FreqtradeSyncRequest(BaseModel):
    db_path: str = "freqtrade_data/user_data/tradesv3.dryrun.sqlite"
    use_rest_fallback: bool = True


class QuantEvalRequest(BaseModel):
    strategy_name: str
    timerange: Optional[str] = None
    oos_metrics: Optional[dict[str, object]] = None
    run_freqtrade_cli: bool = True
    strict_overfit_check: bool = False
    global_trials_override: Optional[int] = None


class QuantScreenRequest(BaseModel):
    candidates_only: bool = True
    timerange: Optional[str] = None
    run_freqtrade_cli: bool = True
    strict_overfit_check: bool = False


class QuantPromoteRequest(BaseModel):
    target_days: int = 30
    notes: str = ""


class RiskCheckRequest(BaseModel):
    override_equity_usdt: Optional[str] = None
    trade_date_utc: Optional[str] = None


class PlanGenerateRequest(BaseModel):
    symbols: Optional[list[str]] = None
    focus_note: str = ""
    hours: int = 48
    max_plans: int = 3
    use_live_sources: bool = True


class PlanDecisionRequest(BaseModel):
    status: PlanStatus
    decision_note: str = ""


class PlanReviewRequest(BaseModel):
    outcome_tag: Optional[PlanOutcomeTag] = None
    outcome_note: str = ""


def create_app(
    db_path: Optional[str | Path] = None,
    quant_engine: Optional[FreqtradeRestAdapter] = None,
    strategies_dir: Optional[Path] = None,
    news_adapter: Optional[NewsAndQuotePort] = None,
    llm_client: Optional[LLMClientPort] = None,
) -> FastAPI:
    settings = get_settings()
    resolved_db = Path(db_path) if db_path else settings.db_path

    # Strictly isolated module repositories sharing one SQLite file via table prefixes (pms_* | plan_* | quant_*)
    pms_repo = SQLiteLedgerRepo(resolved_db)
    pms = PMSService(pms_repo)

    plan_store = SQLiteTradePlanStore(resolved_db)
    resolved_news = news_adapter or FreeNewsAndQuoteAdapter(tickflow_api_key=settings.tickflow_api_key)
    resolved_llm = llm_client or OpenAICompatibleLLMClient(
        base_url=settings.quantx_llm_base_url,
        api_key=settings.quantx_llm_api_key,
        model=settings.quantx_llm_model,
        enable_web_search=settings.quantx_llm_enable_web_search,
    )
    trade_planner = TradePlanService(
        store=plan_store,
        portfolio_query=pms,
        news_adapter=resolved_news,
        llm_client=resolved_llm,
    )

    quant_repo = SQLiteQuantRepo(resolved_db)
    ft_adapter = quant_engine or FreqtradeRestAdapter(
        base_url=settings.quantx_freqtrade_url,
        username=settings.quantx_freqtrade_user,
        password=settings.quantx_freqtrade_pass,
    )
    strat_root = strategies_dir or DEFAULT_STRATEGIES_DIR
    evaluator = QuantEvaluator(
        repo=quant_repo,
        strategies_root=strat_root,
        freqtrade_config=DEFAULT_FT_CONFIG,
    )
    risk_guard = RiskGuard(
        repo=quant_repo,
        engine=ft_adapter,
        kill_switch_pct=DEFAULT_KILL_SWITCH_PCT,
    )

    app = FastAPI(title="QuantX Terminal", version="0.3.0")
    app.state.repo = pms_repo
    app.state.pms = pms
    app.state.plan_store = plan_store
    app.state.trade_planner = trade_planner
    app.state.quant_repo = quant_repo
    app.state.quant_engine = ft_adapter
    app.state.evaluator = evaluator
    app.state.risk_guard = risk_guard

    if WEB_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")

    @app.get("/", include_in_schema=False)
    def index():
        idx = WEB_DIR / "index.html"
        if not idx.exists():
            raise HTTPException(status_code=404, detail="Terminal UI not found")
        return FileResponse(str(idx))

    @app.get("/api/system/status")
    def system_status():
        overview = pms.get_overview()
        ft_health = ft_adapter.health_check()
        rstate = quant_repo.get_risk_state() or RiskGuard._empty_state("")
        return {
            "pms": {
                "status": "ALERT" if overview["alert_count"] > 0 else "OK",
                "alert_count": overview["alert_count"],
                "counts": overview["counts"],
            },
            "plans": trade_planner.status_summary(),
            "quant": {
                "freqtrade_status": ft_health.get("status", "OFFLINE"),
                "freqtrade_url": settings.quantx_freqtrade_url,
                "strategy": ft_health.get("strategy"),
                "timeframe": ft_health.get("timeframe"),
                "day_start_equity_usdt": rstate.get("day_start_equity_usdt", "0"),
                "current_equity_usdt": rstate.get("current_equity_usdt", "0"),
                "daily_drawdown_pct": rstate.get("daily_drawdown_pct", "0.00"),
                "kill_switch_limit_pct": f"{risk_guard.kill_switch_pct:.2f}",
                "circuit_breaker_active": bool(rstate.get("circuit_breaker_active", False)),
                "triggered_at": rstate.get("triggered_at"),
            },
        }

    # ==================== MODULE 1: PMS ENDPOINTS ====================

    @app.get("/api/pms/overview")
    def pms_overview(
        account: Optional[str] = Query(default=None),
        currency: Optional[str] = Query(default=None),
        platform: Optional[str] = Query(default=None),
    ):
        return pms.get_overview(
            account=account or None,
            currency=currency or None,
            platform=platform or None,
        )

    @app.get("/api/pms/executions")
    def pms_executions(
        account: Optional[str] = Query(default=None),
        currency: Optional[str] = Query(default=None),
        limit: int = Query(default=200, ge=1, le=5000),
    ):
        rows = pms_repo.list_executions(account=account or None, currency=currency or None)
        rows = list(reversed(rows))[:limit]
        return [
            {
                "id": r.id,
                "account": r.account,
                "symbol": r.symbol,
                "market": r.market,
                "currency": r.currency,
                "side": r.side.value,
                "qty": str(r.qty),
                "price": str(r.price),
                "fee": str(r.fee),
                "fee_currency": r.fee_currency,
                "realized_pnl": str(r.realized_pnl),
                "traded_at": r.traded_at,
                "external_id": r.external_id,
            }
            for r in rows
        ]

    @app.get("/api/pms/cash-events")
    def pms_cash_events(
        account: Optional[str] = Query(default=None),
        currency: Optional[str] = Query(default=None),
        limit: int = Query(default=200, ge=1, le=5000),
    ):
        rows = pms_repo.list_cash_events(account=account or None, currency=currency or None)
        rows = list(reversed(rows))[:limit]
        return [
            {
                "id": r.id,
                "account": r.account,
                "currency": r.currency,
                "event_type": r.event_type.value,
                "amount": str(r.amount),
                "occurred_at": r.occurred_at,
                "external_id": r.external_id,
                "note": r.note,
            }
            for r in rows
        ]

    @app.get("/api/pms/snapshots")
    def pms_snapshots(account: Optional[str] = Query(default=None)):
        rows = pms_repo.list_balance_snapshots(account=account or None)
        return [
            {
                "id": r.id,
                "account": r.account,
                "symbol_or_cash": r.symbol_or_cash,
                "currency": r.currency,
                "official_qty": str(r.official_qty),
                "computed_qty": str(r.computed_qty),
                "diff": str(r.diff),
                "reference_price": str(r.reference_price),
                "market_value": str(r.market_value),
                "snapshot_date": r.snapshot_date,
                "status": r.status.value,
            }
            for r in rows
        ]

    @app.patch("/api/pms/snapshots/{snapshot_id}")
    def update_snapshot(snapshot_id: int, body: SnapshotUpdateRequest):
        updated = pms_repo.update_snapshot_official_qty(snapshot_id, body.official_qty)
        if updated is None:
            raise HTTPException(status_code=404, detail="Snapshot not found")
        return {
            "id": updated.id,
            "account": updated.account,
            "symbol_or_cash": updated.symbol_or_cash,
            "currency": updated.currency,
            "official_qty": str(updated.official_qty),
            "computed_qty": str(updated.computed_qty),
            "diff": str(updated.diff),
            "reference_price": str(updated.reference_price),
            "market_value": str(updated.market_value),
            "snapshot_date": updated.snapshot_date,
            "status": updated.status.value,
        }

    @app.get("/api/pms/portfolio-snapshot")
    def pms_portfolio_snapshot():
        """Privacy-by-schema contract exposed to Module 2."""
        return [item.model_dump() for item in pms.get_portfolio_snapshot()]

    @app.post("/api/pms/import/files")
    async def import_files(
        files: list[UploadFile] = File(...),
        pdf_password: Optional[str] = Form(default=None),
        auto_confirm_za_bank: bool = Form(default=True),
    ):
        """Accept multi-file OR browser webkitdirectory folder upload cleanly."""
        saved_paths: list[Path] = []
        with tempfile.TemporaryDirectory(prefix="quantx_imp_") as tmpdir:
            tmp_root = Path(tmpdir)
            for idx, up in enumerate(files):
                raw_name = (up.filename or f"file_{idx}.dat").replace("\\", "/")
                # Preserve relative subpaths safely under tmp_root
                safe_parts = [p for p in Path(raw_name).parts if p not in ("", ".", "..", "/", "\\")]
                rel = Path(*safe_parts) if safe_parts else Path(f"file_{idx}.dat")
                dst = tmp_root / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                with open(dst, "wb") as out:
                    shutil.copyfileobj(up.file, out)
                saved_paths.append(dst)
            return pms.import_file_list(
                saved_paths,
                base_dir=tmp_root,
                password=pdf_password or None,
                auto_confirm_za_bank=auto_confirm_za_bank,
            )

    @app.post("/api/pms/import/folder")
    def import_local_folder(body: FolderImportRequest):
        """Recursively scan a local directory path (e.g. C:\\Users\\...\\Desktop\\账单)."""
        folder = Path(body.folder_path.strip().strip('"').strip("'"))
        try:
            return pms.import_directory(
                folder,
                password=body.pdf_password or None,
                auto_confirm_za_bank=body.auto_confirm_za_bank,
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/pms/import/za-bank/prefill")
    async def prefill_za_bank(file: UploadFile = File(...)):
        fname = Path(file.filename or "za_bank.pdf").name
        with tempfile.TemporaryDirectory(prefix="quantx_za_") as tmpdir:
            dst = Path(tmpdir) / fname
            with open(dst, "wb") as out:
                shutil.copyfileobj(file.file, out)
            try:
                payload = pms.prefill_za_bank(dst)
                return payload.model_dump()
            except Exception as exc:
                raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/pms/import/za-bank/confirm")
    def confirm_za_bank(payload: ZABankPrefillPayload):
        summary = pms.confirm_za_bank(payload)
        return summary.model_dump()

    @app.post("/api/pms/import/freqtrade-sync")
    def sync_freqtrade(body: FreqtradeSyncRequest):
        db_file = Path(body.db_path)
        if db_file.exists():
            try:
                return pms.sync_freqtrade_sqlite(db_file).model_dump()
            except Exception as exc:
                raise HTTPException(status_code=400, detail=str(exc))
        if body.use_rest_fallback:
            try:
                trades = ft_adapter.get_all_trades()
                return pms.sync_freqtrade_trades_payload(trades).model_dump()
            except Exception as exc:
                raise HTTPException(
                    status_code=404,
                    detail=f"本地 Freqtrade 数据库未找到（{body.db_path}），且 REST API 暂不可达（{exc}）",
                )
        raise HTTPException(status_code=404, detail=f"未找到 Freqtrade 本地数据库: {body.db_path}")

    # ==================== MODULE 2: TRADE PLAN ENDPOINTS (P2) ====================

    @app.get("/api/plans")
    def list_trade_plans(
        status: Optional[str] = Query(default=None),
        venue: Optional[str] = Query(default=None),
        symbol: Optional[str] = Query(default=None),
        limit: int = Query(default=100, ge=1, le=500),
    ):
        items = trade_planner.list_plans(
            status=status or None,
            venue=venue or None,
            symbol=symbol or None,
            limit=limit,
        )
        return {
            "summary": trade_planner.status_summary(),
            "items": [it.model_dump() for it in items],
        }

    @app.get("/api/plans/{plan_id}")
    def get_trade_plan(plan_id: str):
        item = trade_planner.get_plan(plan_id)
        if item is None:
            raise HTTPException(status_code=404, detail="Trade plan not found")
        return item.model_dump()

    @app.post("/api/plans/generate")
    def generate_trade_plans(body: PlanGenerateRequest):
        return trade_planner.generate_plans(
            symbols=body.symbols,
            focus_note=body.focus_note,
            hours=body.hours,
            max_plans=body.max_plans,
            use_live_sources=body.use_live_sources,
        )

    @app.patch("/api/plans/{plan_id}/decision")
    def decide_trade_plan(plan_id: str, body: PlanDecisionRequest):
        updated = trade_planner.decide_plan(
            plan_id=plan_id,
            status=body.status,
            decision_note=body.decision_note,
        )
        if updated is None:
            raise HTTPException(status_code=404, detail="Trade plan not found")
        return updated.model_dump()

    @app.patch("/api/plans/{plan_id}/review")
    def review_trade_plan(plan_id: str, body: PlanReviewRequest):
        updated = trade_planner.review_plan(
            plan_id=plan_id,
            outcome_tag=body.outcome_tag,
            outcome_note=body.outcome_note,
        )
        if updated is None:
            raise HTTPException(status_code=404, detail="Trade plan not found")
        return updated.model_dump()

    @app.delete("/api/plans/{plan_id}")
    def delete_trade_plan(plan_id: str):
        if not trade_planner.delete_plan(plan_id):
            raise HTTPException(status_code=404, detail="Trade plan not found")
        return {"deleted": plan_id}

    # ==================== MODULE 3: QUANT ENDPOINTS (P1) ====================

    @app.get("/api/quant/status")
    def quant_status():
        ft_health = ft_adapter.health_check()
        open_positions = ft_adapter.get_open_positions() if ft_health.get("status") != "OFFLINE" else []
        rstate = quant_repo.get_risk_state() or RiskGuard._empty_state("")
        eval_runs = quant_repo.list_eval_runs(limit=30)
        available_strategies = sorted(
            [p.stem for p in strat_root.rglob("*.py") if not p.name.startswith("__")]
        ) if strat_root.exists() else []
        return {
            "freqtrade": ft_health,
            "open_positions": open_positions,
            "risk_state": rstate,
            "kill_switch_limit_pct": f"{risk_guard.kill_switch_pct:.2f}",
            "available_strategies": available_strategies,
            "eval_runs": eval_runs,
        }

    @app.get("/api/quant/eval-runs")
    def quant_eval_runs(limit: int = Query(default=50, ge=1, le=500)):
        return quant_repo.list_eval_runs(limit=limit)

    @app.post("/api/quant/eval")
    def quant_run_eval(body: QuantEvalRequest):
        try:
            return evaluator.evaluate(
                strategy_name=body.strategy_name,
                oos_metrics=body.oos_metrics,
                timerange=body.timerange,
                run_freqtrade_cli=body.run_freqtrade_cli,
                global_trials_override=body.global_trials_override,
                strict_overfit_check=body.strict_overfit_check,
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/quant/registry")
    def quant_registry(
        status: Optional[str] = Query(default=None),
        alpha_family: Optional[str] = Query(default=None),
        sync_disk: bool = Query(default=True),
        limit: int = Query(default=100, ge=1, le=500),
    ):
        if sync_disk:
            evaluator.sync_registry_from_disk(candidates_only=False)
        items = quant_repo.list_strategy_registry(status=status or None, alpha_family=alpha_family or None, limit=limit)
        return {
            "global_trial_count": quant_repo.total_eval_trials(),
            "count": len(items),
            "strategies": items,
        }

    @app.post("/api/quant/screen")
    def quant_batch_screen(body: QuantScreenRequest):
        return evaluator.evaluate_batch(
            candidates_only=body.candidates_only,
            timerange=body.timerange,
            run_freqtrade_cli=body.run_freqtrade_cli,
            strict_overfit_check=body.strict_overfit_check,
        )

    @app.post("/api/quant/registry/{strategy_name}/promote-dryrun")
    def quant_promote_dryrun(strategy_name: str, body: QuantPromoteRequest):
        evaluator.sync_registry_from_disk(candidates_only=False)
        updated = quant_repo.promote_strategy_to_dryrun(
            strategy_name=strategy_name,
            target_days=body.target_days,
            notes=body.notes or None,
        )
        if updated is None:
            raise HTTPException(status_code=404, detail=f"Strategy not found in registry: {strategy_name}")
        return updated

    @app.post("/api/quant/risk/check")
    def quant_risk_check(body: RiskCheckRequest):
        override = to_decimal(body.override_equity_usdt) if body.override_equity_usdt is not None else None
        return risk_guard.check_once(
            override_equity_usdt=override,
            trade_date_utc=body.trade_date_utc,
        )

    @app.post("/api/quant/risk/kill-switch")
    def quant_manual_kill_switch():
        return risk_guard.trigger_manual_breaker()

    @app.post("/api/quant/risk/reset")
    def quant_reset_breaker():
        return risk_guard.reset_breaker()

    return app
