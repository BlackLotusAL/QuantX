#!/usr/bin/env bash
# Idempotent VM bootstrap script for QuantX Module 3 (Ubuntu 24.04 on GCP GCE Tokyo).
# Installs Docker + Compose, initializes secure random FreqUI credentials, downloads
# 180 days of Binance Futures OHLCV (5m/15m/1h/4h) + funding data, and starts Dry-run + RiskGuard.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "${REPO_ROOT}"

echo "==> [1/5] Ensuring Docker Engine & Compose plugin are installed"
if ! command -v docker >/dev/null 2>&1; then
  sudo apt-get update -y
  sudo apt-get install -y ca-certificates curl gnupg jq
  curl -fsSL https://get.docker.com | sudo sh
  sudo usermod -aG docker "${USER}" || true
fi

if ! docker compose version >/dev/null 2>&1; then
  sudo apt-get update -y
  sudo apt-get install -y docker-compose-plugin
fi

echo "==> [2/5] Initializing local secrets (.env and freqtrade_data/config.json)"
mkdir -p data freqtrade_data/user_data/logs freqtrade_data/user_data/backtest_results freqtrade_data/user_data/data

if [[ ! -f freqtrade_data/config.json ]]; then
  FT_PASS="$(openssl rand -hex 16)"
  FT_JWT="$(openssl rand -hex 32)"
  FT_WS="$(openssl rand -hex 24)"
  python3 - "${FT_PASS}" "${FT_JWT}" "${FT_WS}" <<'EOF'
import json, pathlib, sys
pw, jwt, ws = sys.argv[1], sys.argv[2], sys.argv[3]
src = pathlib.Path("freqtrade_data/config.futures.dryrun.example.json")
cfg = json.loads(src.read_text(encoding="utf-8"))
cfg["api_server"]["password"] = pw
cfg["api_server"]["jwt_secret_key"] = jwt
cfg["api_server"]["ws_token"] = ws
pathlib.Path("freqtrade_data/config.json").write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
EOF
  chmod 600 freqtrade_data/config.json

  if [[ ! -f .env ]]; then
    cat > .env <<ENVEOF
QUANTX_DB_PATH=data/quantx.db
QUANTX_HOST=127.0.0.1
QUANTX_PORT=8000
QUANTX_FREQTRADE_URL=http://freqtrade:8080
QUANTX_FREQTRADE_USER=quantx
QUANTX_FREQTRADE_PASS=${FT_PASS}
FREQTRADE_STRATEGY=TVSupertrendAdx15m
ENVEOF
    chmod 600 .env
  fi
  echo "Generated fresh random FreqUI credentials in .env and freqtrade_data/config.json (chmod 600)."
fi

echo "==> [3/5] Pulling Freqtrade stable image & building QuantX image"
docker compose -f deploy/gcp/docker-compose.cloud.yml pull freqtrade
docker compose -f deploy/gcp/docker-compose.cloud.yml build quantx-web quantx-riskguard

echo "==> [4/5] Downloading 180 days of Binance USD-M Futures data (5m/15m/1h/4h + funding/mark)"
DAYS="${DOWNLOAD_DAYS:-180}"
docker compose -f deploy/gcp/docker-compose.cloud.yml run --rm freqtrade-research \
  download-data \
  --config /freqtrade/config.json \
  --exchange binance \
  --trading-mode futures \
  --timeframes 5m 15m 1h 4h \
  --days "${DAYS}" \
  --data-format-ohlcv feather

echo "==> [5/5] Starting Freqtrade Dry-run + RiskGuard + QuantX Terminal"
docker compose -f deploy/gcp/docker-compose.cloud.yml up -d freqtrade quantx-web quantx-riskguard
docker compose -f deploy/gcp/docker-compose.cloud.yml ps

echo ""
echo "==> Bootstrap complete! Run initial batch screening with:"
echo "    bash deploy/gcp/cloud_screen.sh"
