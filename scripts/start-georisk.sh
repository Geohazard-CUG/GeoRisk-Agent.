#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DSH_HOME_DIR="${GEORISK_DSH_HOME:-$REPO_ROOT/.dsh}"
DSH_RUNTIME_DIR="${GEORISK_DSH_RUNTIME:-$HOME/.config/goku/runtime/dsh-0.2.1-rc.5}"
DSH_BIN="${GEORISK_DSH_BIN:-$DSH_RUNTIME_DIR/node_modules/.bin/dsh}"
WEB_HOST="${GEORISK_WEB_HOST:-127.0.0.1}"
WEB_PORT="${GEORISK_WEB_PORT:-18780}"
TILE_PORT="${GEORISK_TILE_PORT:-18765}"

# Load optional local .env (e.g. DEEPSEEK_API_KEY, GEORISK_VLM_API_KEY)
if [ -f "$REPO_ROOT/.env" ]; then
  set -a
  # shellcheck disable=SC1091
  source "$REPO_ROOT/.env"
  set +a
fi

if [ ! -x "$DSH_BIN" ]; then
  DSH_BIN="$(command -v dsh)"
fi

echo "[GeoRisk-Agent v0.1.0] Repo: $REPO_ROOT"
echo "[GeoRisk-Agent v0.1.0] DSH_BIN: $DSH_BIN ($("$DSH_BIN" --version))"
echo "[GeoRisk-Agent v0.1.0] DSH_HOME: $DSH_HOME_DIR"

# 1. Ensure runtime directories & PostgreSQL schema exist (no synthetic demo auto-seeding)
"$REPO_ROOT/.venv/bin/python" -c "from georisk_core.config import GeoRiskSettings; GeoRiskSettings.from_env().ensure_dirs()" >/dev/null

# 2. Initialize isolated georisk profile from shipped web template if needed
export DSH_HOME="$DSH_HOME_DIR"
export GEORISK_REPO_ROOT="$REPO_ROOT"
export GEORISK_TILE_PORT="$TILE_PORT"

if [ ! -d "$DSH_HOME/profiles/georisk" ]; then
  echo "[GeoRisk-Agent v0.1.0] Initializing isolated dsh profile 'georisk'..."
  "$DSH_BIN" --profile georisk --from-default-profile web --dump-config >/dev/null
  "$DSH_BIN" plugin --profile georisk add "$REPO_ROOT/dsh-plugin-georisk"
  "$DSH_BIN" plugin --profile georisk add dsh-auth-gate@0.27.0
fi

EXTRA_ARGS=()
if [ -n "${GEORISK_PUBLIC_URL:-}" ]; then
  PUB_HOST="${GEORISK_PUBLIC_URL#https://}"
  PUB_HOST="${PUB_HOST#http://}"
  PUB_HOST="${PUB_HOST%%/*}"
  EXTRA_ARGS+=(--public-url "$GEORISK_PUBLIC_URL" --trusted-host "$PUB_HOST")
fi

echo "[GeoRisk-Agent v0.1.0] Starting Web UI at http://$WEB_HOST:$WEB_PORT (Public: ${GEORISK_PUBLIC_URL:-local-only})"
exec "$DSH_BIN" --profile georisk \
  --patch "$REPO_ROOT/profiles/georisk.patch.yml" \
  --host "$WEB_HOST" \
  --port "$WEB_PORT" \
  --no-open "${EXTRA_ARGS[@]}" "$@"
