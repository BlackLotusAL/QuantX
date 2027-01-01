"""CLI entrypoint (`uv run quantx serve | eval | riskguard`)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import uvicorn

from api.app import DEFAULT_FT_CONFIG, DEFAULT_STRATEGIES_DIR, create_app
from modules.pms.ledger import SQLiteLedgerRepo
from modules.pms.service import PMSService
from modules.quant.eval_cli import QuantEvaluator
from modules.quant.freqtrade_adapter import FreqtradeRestAdapter
from modules.quant.repo import SQLiteQuantRepo
from modules.quant.risk_guard import RiskGuard
from modules.trade_plan.llm_client import OpenAICompatibleLLMClient
from modules.trade_plan.planner import TradePlanService
from modules.trade_plan.sources import FreeNewsAndQuoteAdapter
from modules.trade_plan.store import SQLiteTradePlanStore
from shared.config import get_settings


def cli(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="quantx", description="QuantX Personal Investment & Quant Terminal")
    sub = parser.add_subparsers(dest="command")

    # 1. serve
    serve_p = sub.add_parser("serve", help="Run local QuantX Web Terminal")
    serve_p.add_argument("--host", default=None)
    serve_p.add_argument("--port", type=int, default=None)

    # 2. eval (3-gate strategy harness with anti-overfitting checks)
    eval_p = sub.add_parser("eval", help="Run 3-Gate strategy evaluation (Gate 1/2/3 + Anti-Overfit)")
    eval_p.add_argument("strategy", help="Strategy name (e.g. TVSupertrendAdx15m)")
    eval_p.add_argument("--timerange", default=None, help="Freqtrade OOS timerange (e.g. 20260701-20261231)")
    eval_p.add_argument("--oos-json", default=None, help="Optional JSON string or file with {sharpe, max_dd_pct, trades, trade_returns}")
    eval_p.add_argument("--ft-export", default=None, help="Optional Freqtrade --export trades JSON/ZIP path")
    eval_p.add_argument("--strict-overfit", action="store_true", help="Enforce DSR, WFO, Concentration, and Fee Stress gates")
    eval_p.add_argument("--global-trials", type=int, default=None, help="Override global trial count N for DSR calculation")
    eval_p.add_argument("--no-ft-cli", action="store_true", help="Skip external freqtrade CLI invocation")

    # 2b. screen (batch candidate screening)
    screen_p = sub.add_parser("screen", help="Batch-screen candidate strategies and rank by DSR/Sharpe")
    screen_p.add_argument("--all", dest="include_all", action="store_true", help="Screen all strategies, not only candidates/")
    screen_p.add_argument("--timerange", default=None, help="Freqtrade OOS timerange")
    screen_p.add_argument("--strict-overfit", action="store_true", help="Enforce strict DSR/WFO/Concentration/Fee Stress checks")
    screen_p.add_argument("--no-ft-cli", action="store_true", help="Skip external freqtrade CLI invocation")

    # 2c. leaderboard (view anti-overfitting strategy registry)
    lb_p = sub.add_parser("leaderboard", help="Display ranked strategy registry and global trial count")
    lb_p.add_argument("--limit", type=int, default=30)
    lb_p.add_argument("--sync-disk", action="store_true", help="Sync strategy metadata from disk before printing")

    # 2d. promote (mark screened strategy as active 30-day Dry-run)
    prom_p = sub.add_parser("promote", help="Promote a screened strategy to 30-day cloud Dry-run tracking")
    prom_p.add_argument("strategy", help="Strategy name to promote")
    prom_p.add_argument("--days", type=int, default=30, help="Target Dry-run observation days (default: 30)")
    prom_p.add_argument("--notes", default="", help="Optional promotion notes")

    # 3. riskguard (5% daily drawdown Kill Switch daemon)
    rg_p = sub.add_parser("riskguard", help="Run RiskGuard 5% daily drawdown Kill Switch daemon")
    rg_p.add_argument("--interval", type=float, default=5.0, help="Polling interval in seconds")
    rg_p.add_argument("--once", action="store_true", help="Run a single check tick and exit")

    # 4. plan (Module 2 on-demand or scheduled daily Trade Plan brief)
    plan_p = sub.add_parser("plan", help="Generate structured TradePlan items from desensitized PortfolioSnapshot")
    plan_p.add_argument("--symbols", default="", help="Optional comma-separated symbols (e.g. QQQ,BTC,159941)")
    plan_p.add_argument("--focus", default="", help="Optional focus note for the planner")
    plan_p.add_argument("--max-plans", type=int, default=3)
    plan_p.add_argument("--offline", action="store_true", help="Skip live free news/quote fetch")

    args = parser.parse_args(argv)
    settings = get_settings()

    if args.command == "plan":
        pms_svc = PMSService(SQLiteLedgerRepo(settings.db_path))
        planner = TradePlanService(
            store=SQLiteTradePlanStore(settings.db_path),
            portfolio_query=pms_svc,
            news_adapter=FreeNewsAndQuoteAdapter(tickflow_api_key=settings.tickflow_api_key),
            llm_client=OpenAICompatibleLLMClient(
                base_url=settings.quantx_llm_base_url,
                api_key=settings.quantx_llm_api_key,
                model=settings.quantx_llm_model,
                enable_web_search=settings.quantx_llm_enable_web_search,
            ),
        )
        syms = [s.strip() for s in args.symbols.split(",") if s.strip()] if args.symbols else None
        res = planner.generate_plans(
            symbols=syms,
            focus_note=args.focus,
            max_plans=args.max_plans,
            use_live_sources=not args.offline,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return

    if args.command == "eval":
        from modules.quant.screening import parse_freqtrade_backtest_export

        q_repo = SQLiteQuantRepo(settings.db_path)
        evaluator = QuantEvaluator(q_repo, DEFAULT_STRATEGIES_DIR, DEFAULT_FT_CONFIG)
        oos_metrics = None
        if args.ft_export:
            n_trials = args.global_trials if args.global_trials is not None else (q_repo.total_eval_trials() + 1)
            oos_metrics = parse_freqtrade_backtest_export(
                Path(args.ft_export),
                strategy_name=args.strategy,
                n_trials=n_trials,
            )
            if oos_metrics is None:
                print(f"ERROR: Could not parse Freqtrade export: {args.ft_export}", file=sys.stderr)
                sys.exit(1)
        elif args.oos_json:
            p = Path(args.oos_json)
            oos_metrics = json.loads(p.read_text(encoding="utf-8")) if p.exists() else json.loads(args.oos_json)
        res = evaluator.evaluate(
            strategy_name=args.strategy,
            oos_metrics=oos_metrics,
            timerange=args.timerange,
            run_freqtrade_cli=not args.no_ft_cli,
            global_trials_override=args.global_trials,
            strict_overfit_check=args.strict_overfit,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        sys.exit(0 if res["verdict"] == "PASS" else 2)

    if args.command == "screen":
        q_repo = SQLiteQuantRepo(settings.db_path)
        evaluator = QuantEvaluator(q_repo, DEFAULT_STRATEGIES_DIR, DEFAULT_FT_CONFIG)
        res = evaluator.evaluate_batch(
            candidates_only=not args.include_all,
            timerange=args.timerange,
            run_freqtrade_cli=not args.no_ft_cli,
            strict_overfit_check=args.strict_overfit,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return

    if args.command == "leaderboard":
        q_repo = SQLiteQuantRepo(settings.db_path)
        evaluator = QuantEvaluator(q_repo, DEFAULT_STRATEGIES_DIR, DEFAULT_FT_CONFIG)
        if args.sync_disk:
            evaluator.sync_registry_from_disk(candidates_only=False)
        res = q_repo.get_screening_leaderboard(limit=args.limit)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return

    if args.command == "promote":
        q_repo = SQLiteQuantRepo(settings.db_path)
        evaluator = QuantEvaluator(q_repo, DEFAULT_STRATEGIES_DIR, DEFAULT_FT_CONFIG)
        evaluator.sync_registry_from_disk(candidates_only=False)
        updated = q_repo.promote_strategy_to_dryrun(
            strategy_name=args.strategy,
            target_days=args.days,
            notes=args.notes or None,
        )
        if updated is None:
            print(f"ERROR: Strategy not found in registry: {args.strategy}", file=sys.stderr)
            sys.exit(1)
        print(json.dumps(updated, ensure_ascii=False, indent=2))
        return

    if args.command == "riskguard":
        q_repo = SQLiteQuantRepo(settings.db_path)
        adapter = FreqtradeRestAdapter(
            base_url=settings.quantx_freqtrade_url,
            username=settings.quantx_freqtrade_user,
            password=settings.quantx_freqtrade_pass,
        )
        guard = RiskGuard(q_repo, adapter)
        if args.once:
            print(json.dumps(guard.check_once(), ensure_ascii=False, indent=2))
            return
        guard.run_forever(interval_seconds=args.interval)
        return

    host = getattr(args, "host", None) or settings.quantx_host
    port = getattr(args, "port", None) or settings.quantx_port
    app = create_app()
    uvicorn.run(app, host=host, port=port, log_level="info")


if __name__ == "__main__":
    cli(sys.argv[1:])
