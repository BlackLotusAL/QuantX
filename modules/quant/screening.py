"""Anti-overfitting statistical screening & Freqtrade backtest analytics for Module 3.

Implements multiple-testing & overfitting controls for selecting winners from 100+ candidates:
- Deflated Sharpe Ratio (DSR, Bailey & Lopez de Prado 2014) using global trial count N
- Chronological Walk-Forward fold stability (positive fold ratio)
- Profit Concentration Guard (expectancy excluding top 5% trades)
- Cost & Slippage Stress Test (extra round-trip taker/slippage drag)
- Return-series Pearson correlation check (strategy deduplication)
- Native Freqtrade `--export trades` JSON/ZIP parser
- Safe AST metadata extractor (TV_SOURCE, ALPHA_FAMILY, HYPOTHESIS)
"""

from __future__ import annotations

import ast
import json
import math
import zipfile
from collections import defaultdict
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

EULER_MASCHERONI = 0.5772156649015329


def _norm_cdf(x: float) -> float:
    """Standard normal cumulative distribution function."""
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _norm_ppf(p: float) -> float:
    """Acklam's rational approximation for standard normal inverse CDF (error < 1.15e-9)."""
    if p <= 0.0:
        return -8.0
    if p >= 1.0:
        return 8.0
    if p == 0.5:
        return 0.0

    a = (
        -3.969683028665376e01,
        2.209460984245205e02,
        -2.759285104469687e02,
        1.383577518672690e02,
        -3.066479806614716e01,
        2.506628277459239e00,
    )
    b = (
        -5.447609879822406e01,
        1.615858368580409e02,
        -1.556989798598866e02,
        6.680131188771972e01,
        -1.328068155288572e01,
    )
    c = (
        -7.784894002430293e-03,
        -3.223964580411365e-01,
        -2.400758277161838e00,
        -2.549732539343734e00,
        4.374664141464968e00,
        2.938163982698783e00,
    )
    d = (
        7.784695709041462e-03,
        3.224671290700398e-01,
        2.445134137142996e00,
        3.754408661907416e00,
    )
    plow = 0.02425
    phigh = 1.0 - plow

    if p < plow:
        q = math.sqrt(-2.0 * math.log(p))
        return (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
            (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0
        )
    if p <= phigh:
        q = p - 0.5
        r = q * q
        return (
            (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5])
            * q
            / (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1.0)
        )
    q = math.sqrt(-2.0 * math.log(1.0 - p))
    return -(((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
        (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0
    )


@dataclass
class DSRResult:
    observed_sharpe: float
    expected_max_sharpe: float
    dsr_zscore: float
    dsr_probability: float
    n_trials: int
    n_observations: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def deflated_sharpe_ratio(
    observed_sharpe: float,
    n_trials: int,
    n_observations: int,
    skewness: float = 0.0,
    excess_kurtosis: float = 0.0,
    trials_sharpe_std: float = 0.5,
) -> DSRResult:
    """Compute Deflated Sharpe Ratio (Bailey & Lopez de Prado, 2014).

    Parameters
    ----------
    observed_sharpe : float
        Non-annualized or per-period Sharpe ratio (when n_observations is trade/period count)
        or annualized Sharpe (consistent with `trials_sharpe_std`).
    n_trials : int
        Total number of candidate strategies / parameter combinations tested globally (>= 1).
    n_observations : int
        Number of independent return observations (e.g., OOS trades or daily return points).
    skewness : float
        Sample skewness of returns.
    excess_kurtosis : float
        Sample excess kurtosis (normal distribution = 0.0, full kurtosis = 3.0).
    trials_sharpe_std : float
        Cross-sectional standard deviation of Sharpe across null/candidate trials.
    """
    n_eff = max(1, int(n_trials))
    t_eff = max(3, int(n_observations))

    if n_eff == 1:
        sr0 = 0.0
    else:
        z1 = _norm_ppf(1.0 - 1.0 / n_eff)
        z2 = _norm_ppf(1.0 - 1.0 / (n_eff * math.e))
        sr0 = max(0.0, trials_sharpe_std * ((1.0 - EULER_MASCHERONI) * z1 + EULER_MASCHERONI * z2))

    # Variance of Sharpe estimator under non-normal returns (full kurtosis = 3 + excess_kurtosis)
    kurt = max(1.0, 3.0 + excess_kurtosis)
    var_num = 1.0 - skewness * observed_sharpe + ((kurt - 1.0) / 4.0) * (observed_sharpe**2)
    denom_var = max(var_num, 1e-6) / max(t_eff - 1, 1)
    se_sr = math.sqrt(denom_var)

    z_score = (observed_sharpe - sr0) / max(se_sr, 1e-9)
    prob = _norm_cdf(z_score)

    return DSRResult(
        observed_sharpe=round(observed_sharpe, 4),
        expected_max_sharpe=round(sr0, 4),
        dsr_zscore=round(z_score, 4),
        dsr_probability=round(prob, 4),
        n_trials=n_eff,
        n_observations=t_eff,
    )


def _sample_moments(values: list[float]) -> tuple[float, float, float, float]:
    """Return (mean, std, skewness, excess_kurtosis) for a return series."""
    n = len(values)
    if n < 2:
        return (values[0] if n == 1 else 0.0, 0.0, 0.0, 0.0)
    mean = sum(values) / n
    diffs = [x - mean for x in values]
    m2 = sum(d * d for d in diffs) / (n - 1)
    std = math.sqrt(m2) if m2 > 0 else 0.0
    if std <= 1e-12 or n < 3:
        return (mean, std, 0.0, 0.0)
    m3 = sum(d**3 for d in diffs) / n
    m4 = sum(d**4 for d in diffs) / n
    var_pop = sum(d * d for d in diffs) / n
    skew = m3 / (var_pop**1.5) if var_pop > 1e-18 else 0.0
    ex_kurt = (m4 / (var_pop**2) - 3.0) if var_pop > 1e-18 else 0.0
    return (mean, std, skew, ex_kurt)


def _compute_equity_max_dd_pct(returns: list[float]) -> float:
    equity = 1.0
    peak = 1.0
    max_dd = 0.0
    for r in returns:
        equity *= max(0.01, 1.0 + r)
        if equity > peak:
            peak = equity
        dd = (peak - equity) / peak * 100.0
        if dd > max_dd:
            max_dd = dd
    return max_dd


def analyze_trade_returns(
    trade_returns: list[float],
    n_trials: int = 1,
    n_folds: int = 4,
    fee_stress_extra_roundtrip: float = 0.0010,
    annualization_trades: Optional[float] = None,
) -> dict[str, Any]:
    """Run full anti-overfitting diagnostics on a chronological list of closed trade returns.

    Each element in `trade_returns` is the net fractional return per trade (e.g., 0.015 = +1.5%).
    """
    n = len(trade_returns)
    if n == 0:
        return {
            "trades": 0,
            "sharpe": 0.0,
            "per_trade_sharpe": 0.0,
            "max_dd_pct": 100.0,
            "win_rate_pct": 0.0,
            "profit_factor": 0.0,
            "expectancy_pct": 0.0,
            "total_return_pct": 0.0,
            "skewness": 0.0,
            "excess_kurtosis": 0.0,
            "dsr": deflated_sharpe_ratio(0.0, n_trials=n_trials, n_observations=1).to_dict(),
            "wfo": {"folds": 0, "positive_folds": 0, "positive_fold_ratio": 0.0, "fold_returns_pct": []},
            "concentration": {
                "removed_top_trades": 0,
                "top_trades_pnl_share": 1.0,
                "ex_top_trades_return_pct": 0.0,
                "ex_top_trades_positive": False,
            },
            "fee_stress": {
                "extra_roundtrip_pct": round(fee_stress_extra_roundtrip * 100.0, 3),
                "stressed_sharpe": 0.0,
                "stressed_return_pct": 0.0,
            },
        }

    mean_r, std_r, skew, ex_kurt = _sample_moments(trade_returns)
    per_trade_sr = (mean_r / std_r) if std_r > 1e-12 else 0.0
    ann_factor = math.sqrt(annualization_trades if annualization_trades is not None else max(float(n), 1.0))
    ann_sharpe = per_trade_sr * ann_factor

    wins = [r for r in trade_returns if r > 0]
    losses = [r for r in trade_returns if r < 0]
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    profit_factor = (gross_profit / gross_loss) if gross_loss > 1e-12 else (99.0 if gross_profit > 0 else 0.0)
    win_rate = len(wins) / n * 100.0

    equity = 1.0
    for r in trade_returns:
        equity *= max(0.01, 1.0 + r)
    total_return_pct = (equity - 1.0) * 100.0
    max_dd_pct = _compute_equity_max_dd_pct(trade_returns)

    # 1. Deflated Sharpe Ratio (non-annualized SR vs per-trade variance scaled across N trials)
    # Using per-trade SR with realistic cross-trial null std ~ 0.12 (equiv to ~1.0 annualized std at 70 trades)
    null_std_per_trade = 0.5 / max(ann_factor, 1.0)
    dsr = deflated_sharpe_ratio(
        observed_sharpe=per_trade_sr,
        n_trials=n_trials,
        n_observations=n,
        skewness=skew,
        excess_kurtosis=ex_kurt,
        trials_sharpe_std=max(null_std_per_trade, 0.03),
    )

    # 2. Walk-Forward Chronological Folds
    eff_folds = min(max(1, n_folds), n)
    fold_size = n // eff_folds
    fold_returns_pct: list[float] = []
    positive_folds = 0
    for idx in range(eff_folds):
        start = idx * fold_size
        end = n if idx == eff_folds - 1 else (idx + 1) * fold_size
        chunk = trade_returns[start:end]
        feq = 1.0
        for r in chunk:
            feq *= max(0.01, 1.0 + r)
        f_ret = (feq - 1.0) * 100.0
        fold_returns_pct.append(round(f_ret, 2))
        if f_ret > 0:
            positive_folds += 1
    pos_fold_ratio = positive_folds / eff_folds

    # 3. Profit Concentration Guard (exclude top 5% trades)
    k_top = max(1, math.ceil(n * 0.05))
    sorted_desc = sorted(trade_returns, reverse=True)
    top_sum = sum(sorted_desc[:k_top])
    sum_all = sum(trade_returns)
    ex_top = sorted_desc[k_top:]
    ex_top_eq = 1.0
    for r in ex_top:
        ex_top_eq *= max(0.01, 1.0 + r)
    ex_top_return_pct = (ex_top_eq - 1.0) * 100.0
    top_share = (top_sum / sum_all) if sum_all > 1e-12 else 1.0

    # 4. Cost & Slippage Stress Test (+0.10% extra round-trip drag)
    stressed = [r - fee_stress_extra_roundtrip for r in trade_returns]
    s_mean, s_std, _, _ = _sample_moments(stressed)
    stressed_sharpe = ((s_mean / s_std) * ann_factor) if s_std > 1e-12 else 0.0
    s_eq = 1.0
    for r in stressed:
        s_eq *= max(0.01, 1.0 + r)
    stressed_return_pct = (s_eq - 1.0) * 100.0

    return {
        "trades": n,
        "sharpe": round(ann_sharpe, 3),
        "per_trade_sharpe": round(per_trade_sr, 4),
        "max_dd_pct": round(max_dd_pct, 2),
        "win_rate_pct": round(win_rate, 2),
        "profit_factor": round(profit_factor, 3),
        "expectancy_pct": round(mean_r * 100.0, 4),
        "total_return_pct": round(total_return_pct, 2),
        "skewness": round(skew, 3),
        "excess_kurtosis": round(ex_kurt, 3),
        "dsr": dsr.to_dict(),
        "wfo": {
            "folds": eff_folds,
            "positive_folds": positive_folds,
            "positive_fold_ratio": round(pos_fold_ratio, 3),
            "fold_returns_pct": fold_returns_pct,
        },
        "concentration": {
            "removed_top_trades": k_top,
            "top_trades_pnl_share": round(top_share, 3),
            "ex_top_trades_return_pct": round(ex_top_return_pct, 2),
            "ex_top_trades_positive": ex_top_return_pct > 0.0,
        },
        "fee_stress": {
            "extra_roundtrip_pct": round(fee_stress_extra_roundtrip * 100.0, 3),
            "stressed_sharpe": round(stressed_sharpe, 3),
            "stressed_return_pct": round(stressed_return_pct, 2),
        },
    }


def compute_return_correlation(
    daily_returns_a: dict[str, float],
    daily_returns_b: dict[str, float],
) -> Optional[float]:
    """Compute Pearson correlation between two strategies' aligned daily return dicts."""
    common_dates = sorted(set(daily_returns_a.keys()) & set(daily_returns_b.keys()))
    if len(common_dates) < 5:
        return None
    xs = [daily_returns_a[d] for d in common_dates]
    ys = [daily_returns_b[d] for d in common_dates]
    mx = sum(xs) / len(xs)
    my = sum(ys) / len(ys)
    cov = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    vx = sum((x - mx) ** 2 for x in xs)
    vy = sum((y - my) ** 2 for y in ys)
    if vx <= 1e-18 or vy <= 1e-18:
        return 0.0
    return round(cov / math.sqrt(vx * vy), 4)


def aggregate_daily_returns(trades: list[dict[str, Any]]) -> dict[str, float]:
    """Aggregate closed Freqtrade trades into UTC daily return series."""
    daily: dict[str, float] = defaultdict(float)
    for t in trades:
        close_dt = str(t.get("close_date") or t.get("close_timestamp") or "")
        day = close_dt[:10] if len(close_dt) >= 10 else "unknown"
        ratio = float(t.get("profit_ratio") or 0.0)
        daily[day] += ratio
    return dict(sorted(daily.items()))


def parse_freqtrade_backtest_export(
    export_path: Path,
    strategy_name: str,
    n_trials: int = 1,
) -> Optional[dict[str, Any]]:
    """Parse Freqtrade `--export trades` JSON or ZIP output into rich anti-overfitting metrics."""
    if not export_path.exists():
        return None

    payload: Optional[dict[str, Any]] = None
    if export_path.suffix.lower() == ".zip":
        with zipfile.ZipFile(export_path, "r") as zf:
            json_names = [
                n for n in zf.namelist() if n.endswith(".json") and not n.endswith("_config.json") and not n.endswith(".meta.json")
            ]
            if not json_names:
                return None
            with zf.open(json_names[0]) as fh:
                payload = json.loads(fh.read().decode("utf-8"))
    else:
        payload = json.loads(export_path.read_text(encoding="utf-8"))

    if not isinstance(payload, dict):
        return None
    strat_block = (payload.get("strategy") or {}).get(strategy_name)
    if not isinstance(strat_block, dict):
        # Fallback to first strategy in export
        strategies = payload.get("strategy") or {}
        if not strategies:
            return None
        strat_block = next(iter(strategies.values()))

    trades = strat_block.get("trades") or []
    # Sort chronologically by close_date
    trades_sorted = sorted(trades, key=lambda t: str(t.get("close_date") or ""))
    trade_returns = [float(t.get("profit_ratio") or 0.0) for t in trades_sorted]

    # Estimate annualization from backtest span if dates exist
    ann_trades: Optional[float] = None
    start_str = strat_block.get("backtest_start")
    end_str = strat_block.get("backtest_end")
    if start_str and end_str and len(trade_returns) > 0:
        try:
            dt0 = datetime.fromisoformat(str(start_str).replace("Z", "+00:00"))
            dt1 = datetime.fromisoformat(str(end_str).replace("Z", "+00:00"))
            days = max(1.0, (dt1 - dt0).total_seconds() / 86400.0)
            ann_trades = len(trade_returns) * (365.0 / days)
        except Exception:
            ann_trades = None

    diag = analyze_trade_returns(
        trade_returns=trade_returns,
        n_trials=n_trials,
        annualization_trades=ann_trades,
    )

    # Prefer official Freqtrade Sharpe / MaxDD when present and finite
    ft_sharpe = strat_block.get("sharpe")
    ft_dd = strat_block.get("max_drawdown_account")
    if isinstance(ft_sharpe, (int, float)) and math.isfinite(ft_sharpe):
        diag["freqtrade_sharpe"] = round(float(ft_sharpe), 3)
        diag["sharpe"] = round(float(ft_sharpe), 3)
    if isinstance(ft_dd, (int, float)) and math.isfinite(ft_dd):
        # Freqtrade stores max_drawdown_account as ratio (e.g. 0.12 = 12%)
        dd_pct = abs(float(ft_dd)) * (100.0 if abs(float(ft_dd)) <= 1.0 else 1.0)
        diag["max_dd_pct"] = round(dd_pct, 2)

    # Per-pair diversification breakdown
    pair_pnl: dict[str, list[float]] = defaultdict(list)
    for t in trades_sorted:
        pair_pnl[str(t.get("pair") or "UNKNOWN")].append(float(t.get("profit_ratio") or 0.0))
    positive_pairs = sum(1 for rs in pair_pnl.values() if sum(rs) > 0)
    diag["pair_diversification"] = {
        "total_pairs_traded": len(pair_pnl),
        "positive_pairs": positive_pairs,
        "positive_pair_ratio": round(positive_pairs / max(len(pair_pnl), 1), 3),
    }
    diag["daily_returns"] = aggregate_daily_returns(trades_sorted)
    diag["trade_returns"] = trade_returns
    diag["mode"] = "freqtrade_export"
    return diag


def extract_strategy_metadata(strategy_path: Path) -> dict[str, Any]:
    """Safely extract strategy metadata via AST without importing or executing strategy code."""
    source = strategy_path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(strategy_path))
    meta: dict[str, Any] = {
        "strategy_name": strategy_path.stem,
        "source": "TradingView" if strategy_path.stem.startswith("TV") else "Custom",
        "alpha_family": "Unknown",
        "timeframe": "5m",
        "hypothesis": (ast.get_docstring(tree) or "").splitlines()[0] if ast.get_docstring(tree) else "",
    }
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            for item in node.body:
                target_name: Optional[str] = None
                val_node: Optional[ast.AST] = None
                if isinstance(item, ast.Assign) and len(item.targets) == 1 and isinstance(item.targets[0], ast.Name):
                    target_name = item.targets[0].id
                    val_node = item.value
                elif isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
                    target_name = item.target.id
                    val_node = item.value
                if target_name and isinstance(val_node, ast.Constant) and isinstance(val_node.value, str):
                    if target_name == "TV_SOURCE":
                        meta["source"] = val_node.value
                    elif target_name == "ALPHA_FAMILY":
                        meta["alpha_family"] = val_node.value
                    elif target_name == "HYPOTHESIS":
                        meta["hypothesis"] = val_node.value
                    elif target_name == "timeframe":
                        meta["timeframe"] = val_node.value
    return meta
