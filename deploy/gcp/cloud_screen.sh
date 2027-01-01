#!/usr/bin/env bash
# Cloud batch screening script for QuantX Module 3 (runs on the GCE Tokyo VM).
# For every candidate strategy in freqtrade_data/user_data/strategies/candidates/:
#   1. Incremental Binance Futures OHLCV + funding data update (5m/15m/1h/4h)
#   2. Gate 1: Freqtrade lookahead-analysis + recursive-analysis
#   3. Gate 2: Real OOS Freqtrade backtesting (--export trades) with 0.05% taker fee + real funding
#   4. Anti-Overfitting scoring: Global-trial DSR, 4-fold WFO, Ex-Top-5% Concentration, +0.10% Fee Stress
#
# Usage:
#   OOS_TIMERANGE="20260901-20270101" bash deploy/gcp/cloud_screen.sh

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "${REPO_ROOT}"

COMPOSE="docker compose -f deploy/gcp/docker-compose.cloud.yml"
OOS_TIMERANGE="${OOS_TIMERANGE:-}"
EXPORT_DIR="freqtrade_data/user_data/backtest_results/quantx_screen"
mkdir -p "${EXPORT_DIR}"

echo "==> [1/3] Updating Binance Futures OHLCV + Funding Rate data (5m/15m/1h/4h)"
${COMPOSE} run --rm freqtrade-research \
  download-data \
  --config /freqtrade/config.json \
  --exchange binance \
  --trading-mode futures \
  --timeframes 5m 15m 1h 4h \
  --days 7 \
  --data-format-ohlcv feather || true

echo "==> [2/3] Running Gate 1 (lookahead + recursive) & Gate 2 (OOS backtest export) across candidates"
for strat_file in freqtrade_data/user_data/strategies/candidates/*.py; do
  [[ -e "${strat_file}" ]] || continue
  strat_name="$(basename "${strat_file}" .py)"
  echo "--------------------------------------------------------------------"
  echo "Screening candidate: ${strat_name}"

  TIMERANGE_ARGS=()
  if [[ -n "${OOS_TIMERANGE}" ]]; then
    TIMERANGE_ARGS=(--timerange "${OOS_TIMERANGE}")
  fi

  # Gate 1a: Freqtrade lookahead-analysis
  if ! ${COMPOSE} run --rm freqtrade-research \
    lookahead-analysis \
    --config /freqtrade/config.json \
    --strategy-path /freqtrade/user_data/strategies/candidates \
    --strategy "${strat_name}" \
    "${TIMERANGE_ARGS[@]}"; then
    echo "  [REJECT] ${strat_name} failed lookahead-analysis"
    continue
  fi

  # Gate 1b: Freqtrade recursive-analysis (non-fatal warning log)
  ${COMPOSE} run --rm freqtrade-research \
    recursive-analysis \
    --config /freqtrade/config.json \
    --strategy-path /freqtrade/user_data/strategies/candidates \
    --strategy "${strat_name}" \
    "${TIMERANGE_ARGS[@]}" || true

  # Gate 2: Real OOS backtest exporting trades JSON/ZIP
  OUT_PREFIX="/freqtrade/user_data/backtest_results/quantx_screen/${strat_name}_oos"
  if ${COMPOSE} run --rm freqtrade-research \
    backtesting \
    --config /freqtrade/config.json \
    --strategy-path /freqtrade/user_data/strategies/candidates \
    --strategy "${strat_name}" \
    --export trades \
    --export-filename "${OUT_PREFIX}.json" \
    --cache none \
    "${TIMERANGE_ARGS[@]}"; then
    LATEST_EXPORT="$(ls -t "${EXPORT_DIR}/${strat_name}_oos"*.zip "${EXPORT_DIR}/${strat_name}_oos"*.json 2>/dev/null | grep -v '\.meta\.json$' | head -n 1 || true)"
    if [[ -n "${LATEST_EXPORT}" ]]; then
      echo "  -> Ingesting real Freqtrade trade export into QuantX Anti-Overfit Evaluator: ${LATEST_EXPORT}"
      ${COMPOSE} exec -T quantx-web \
        quantx eval "${strat_name}" \
        --ft-export "/app/${LATEST_EXPORT}" \
        --strict-overfit \
        --no-ft-cli || true
    fi
  else
    echo "  [WARN] Backtest failed for ${strat_name}"
  fi
done

echo "==> [3/3] Current Anti-Overfitting Strategy Leaderboard"
${COMPOSE} exec -T quantx-web quantx leaderboard --limit 30
