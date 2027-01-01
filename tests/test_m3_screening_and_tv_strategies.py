"""Module 3 Tests: TradingView Seed Strategies, Anti-Overfitting Screening (DSR/WFO/Concentration/Stress), Freqtrade Export & Registry."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient

from api.app import DEFAULT_STRATEGIES_DIR, create_app
from modules.quant.eval_cli import QuantEvaluator, StaticStrategyAuditor
from modules.quant.repo import SQLiteQuantRepo
from modules.quant.screening import (
    analyze_trade_returns,
    compute_return_correlation,
    deflated_sharpe_ratio,
    extract_strategy_metadata,
    parse_freqtrade_backtest_export,
)

EXPECTED_TV_STRATEGIES = {
    "TVSupertrendAdx15m": ("15m", "Trend"),
    "TVDonchianTurtle1h": ("1h", "Breakout"),
    "TVTtmSqueeze15m": ("15m", "VolatilitySqueeze"),
    "TVBollingerRsiMeanRev5m": ("5m", "MeanReversion"),
    "TVMacdEma200Trend1h": ("1h", "Momentum"),
    "TVChandelierExit4h": ("4h", "Trend"),
    "TVVwapZscoreMeanRev15m": ("15m", "MeanReversion"),
    "TVKeltnerBreakout5m": ("5m", "Breakout"),
}


def test_all_tradingview_seed_strategies_pass_gate1_and_metadata():
    auditor = StaticStrategyAuditor()
    candidates_dir = DEFAULT_STRATEGIES_DIR / "candidates"
    assert candidates_dir.exists()

    for name, (expected_tf, expected_family) in EXPECTED_TV_STRATEGIES.items():
        fpath = candidates_dir / f"{name}.py"
        assert fpath.exists(), f"Missing TradingView seed strategy: {fpath}"
        audit = auditor.audit_file(fpath)
        assert audit["passed"] is True, f"{name} failed Gate 1: {audit}"
        assert audit["timeframe"] == expected_tf
        assert audit["stoploss"] < 0
        assert audit["lookahead_flags"] == []

        meta = extract_strategy_metadata(fpath)
        assert meta["timeframe"] == expected_tf
        assert meta["alpha_family"] == expected_family
        assert "TradingView" in meta["source"]
        assert len(meta["hypothesis"]) > 15


def test_deflated_sharpe_ratio_penalizes_100_trial_selection_bias():
    # Mediocre strategy looks okay on 1 trial, but fails badly when selected out of 100 trials
    dsr_1 = deflated_sharpe_ratio(observed_sharpe=0.22, n_trials=1, n_observations=80, trials_sharpe_std=0.06)
    dsr_100 = deflated_sharpe_ratio(observed_sharpe=0.22, n_trials=100, n_observations=80, trials_sharpe_std=0.06)
    assert dsr_100.expected_max_sharpe > dsr_1.expected_max_sharpe
    assert dsr_100.dsr_probability < dsr_1.dsr_probability
    assert dsr_1.dsr_probability > 0.95
    assert dsr_100.dsr_probability < 0.80

    # Genuinely robust strategy with large sample size survives N=100 multiple testing
    dsr_strong = deflated_sharpe_ratio(observed_sharpe=0.45, n_trials=100, n_observations=140, trials_sharpe_std=0.06)
    assert dsr_strong.dsr_probability >= 0.95


def test_strict_anti_overfit_rejects_concentration_wfo_and_fee_fragility(tmp_path: Path):
    repo = SQLiteQuantRepo(tmp_path / "m3_overfit.db")
    evaluator = QuantEvaluator(repo=repo, strategies_root=DEFAULT_STRATEGIES_DIR)

    # 1. Profit concentration trap: 1 massive lucky trade (+45%), rest slightly losing
    concentrated_returns = [-0.002] * 79 + [0.45]
    r_conc = evaluator.evaluate(
        strategy_name="TVSupertrendAdx15m",
        oos_metrics={"trade_returns": concentrated_returns},
        run_freqtrade_cli=False,
        global_trials_override=50,
        strict_overfit_check=True,
    )
    assert r_conc["verdict"] == "REJECT"
    reasons = " ".join(r_conc["report"]["gate2"]["reasons"])
    assert "收益过度集中风险" in reasons
    assert "Walk-Forward" in reasons

    # 2. Fee-fragile scalper: positive before extra slippage, collapses under +0.10% roundtrip stress
    fragile_returns = [0.0009, 0.0007, -0.0004, 0.0008] * 25
    r_fee = evaluator.evaluate(
        strategy_name="TVKeltnerBreakout5m",
        oos_metrics={"trade_returns": fragile_returns},
        run_freqtrade_cli=False,
        global_trials_override=10,
        strict_overfit_check=True,
    )
    assert r_fee["verdict"] == "REJECT"
    assert any("手续费/滑点压测" in x for x in r_fee["report"]["gate2"]["reasons"])

    # 3. Genuine robust strategy across all 4 folds, resilient to fees & N=100 trials -> PASS
    robust_returns = [0.014, -0.005, 0.011, 0.009, -0.004, 0.012, 0.008, -0.003] * 15
    r_pass = evaluator.evaluate(
        strategy_name="TVDonchianTurtle1h",
        oos_metrics={"trade_returns": robust_returns},
        run_freqtrade_cli=False,
        global_trials_override=100,
        strict_overfit_check=True,
    )
    assert r_pass["verdict"] == "PASS", f"Expected robust strategy to pass: {r_pass['report']['gate2']}"
    assert r_pass["report"]["gate2"]["dsr_probability"] >= 0.95
    assert r_pass["report"]["gate2"]["anti_overfit"]["wfo"]["positive_fold_ratio"] == 1.0
    assert r_pass["report"]["gate2"]["anti_overfit"]["concentration"]["ex_top_trades_positive"] is True
    assert r_pass["report"]["gate3"]["min_dryrun_days"] == 30


def test_parse_freqtrade_backtest_zip_and_return_correlation(tmp_path: Path):
    trades = []
    pairs = ["BTC/USDT:USDT", "ETH/USDT:USDT", "SOL/USDT:USDT", "BNB/USDT:USDT"]
    pattern = [0.012, -0.004, 0.010, 0.008, -0.003, 0.011]
    for i in range(72):
        day = (i % 28) + 1
        month = 10 + (i // 28)
        trades.append(
            {
                "pair": pairs[i % len(pairs)],
                "profit_ratio": pattern[i % len(pattern)],
                "open_date": f"2026-{month:02d}-{day:02d} 00:00:00+00:00",
                "close_date": f"2026-{month:02d}-{day:02d} 06:00:00+00:00",
                "is_short": bool(i % 2),
            }
        )

    export_payload = {
        "strategy": {
            "TVSupertrendAdx15m": {
                "backtest_start": "2026-10-01 00:00:00",
                "backtest_end": "2026-12-31 00:00:00",
                "sharpe": 2.35,
                "max_drawdown_account": 0.084,
                "trades": trades,
            }
        }
    }
    zip_path = tmp_path / "backtest-result.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("backtest-result.json", json.dumps(export_payload))

    parsed = parse_freqtrade_backtest_export(zip_path, strategy_name="TVSupertrendAdx15m", n_trials=50)
    assert parsed is not None
    assert parsed["trades"] == 72
    assert parsed["sharpe"] == 2.35
    assert parsed["max_dd_pct"] == 8.4
    assert parsed["pair_diversification"]["positive_pair_ratio"] == 1.0
    assert parsed["wfo"]["positive_fold_ratio"] == 1.0
    assert parsed["concentration"]["ex_top_trades_positive"] is True

    # Correlation check: identical daily returns -> 1.0; negated -> -1.0
    dr = parsed["daily_returns"]
    assert compute_return_correlation(dr, dr) == 1.0
    assert compute_return_correlation(dr, {k: -v for k, v in dr.items()}) == -1.0


def test_quant_registry_batch_screen_and_30d_dryrun_promotion_api(tmp_path: Path):
    app = create_app(db_path=tmp_path / "m3_api.db")
    client = TestClient(app)

    # 1. Registry sync discovers all 8 TradingView seed strategies + demo
    r_reg = client.get("/api/quant/registry")
    assert r_reg.status_code == 200
    reg_data = r_reg.json()
    names = {s["strategy_name"] for s in reg_data["strategies"]}
    for expected_name in EXPECTED_TV_STRATEGIES:
        assert expected_name in names

    # 2. Batch screen runs on all 8 TradingView candidates
    r_scr = client.post("/api/quant/screen", json={"candidates_only": True, "run_freqtrade_cli": False})
    assert r_scr.status_code == 200
    scr_data = r_scr.json()
    assert scr_data["screened_count"] == len(EXPECTED_TV_STRATEGIES)
    assert scr_data["global_trial_count"] == len(EXPECTED_TV_STRATEGIES)

    # 3. Promote top candidate to 30-day Dry-run tracking
    r_prom = client.post(
        "/api/quant/registry/TVSupertrendAdx15m/promote-dryrun",
        json={"target_days": 30, "notes": "Cloud GCE Tokyo 30-day dry-run batch 1"},
    )
    assert r_prom.status_code == 200
    prom_data = r_prom.json()
    assert prom_data["status"] == "DRY_RUN"
    assert prom_data["dryrun_target_days"] == 30
    assert prom_data["dryrun_started_at"] is not None
