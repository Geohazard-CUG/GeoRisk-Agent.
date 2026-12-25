#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DSH_HOME_DIR="${GEORISK_DSH_HOME:-$REPO_ROOT/.dsh}"
DSH_RUNTIME_DIR="${GEORISK_DSH_RUNTIME:-$HOME/.config/goku/runtime/dsh-0.2.1-rc.5}"
PROFILE_NM="$DSH_HOME_DIR/profiles/georisk/node_modules"

# Ensure dsh-auth-gate peer packages resolve for standalone CLI calls
mkdir -p "$PROFILE_NM/@deepseek-ai"
for pkg in cordis dsh-storage-domain dsh-storage dsh-storage-json; do
  if [ ! -e "$PROFILE_NM/@deepseek-ai/$pkg" ] && [ -d "$DSH_RUNTIME_DIR/node_modules/@deepseek-ai/$pkg" ]; then
    ln -s "$DSH_RUNTIME_DIR/node_modules/@deepseek-ai/$pkg" "$PROFILE_NM/@deepseek-ai/$pkg"
  fi
done

export DSH_HOME="$DSH_HOME_DIR"
exec "$PROFILE_NM/.bin/dsh-auth" "$@"
