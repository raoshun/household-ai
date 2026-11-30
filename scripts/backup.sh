#!/usr/bin/env bash
# ワンショットバックアップの薄いラッパ (Phase 5 決定 5.3)。
# 実処理は backend/app/cli/backup.py。api service の volume (運用データ) を
# そのまま読み、バックアップ先へスナップショットを書き出す。
#
# 使い方: scripts/backup.sh [バックアップ先]   (既定: ./backups)
set -euo pipefail
cd "$(dirname "$0")/.."

DEST="${1:-$PWD/backups}"
mkdir -p "$DEST"

docker compose run --rm --no-deps -T \
  --user "$(id -u):$(id -g)" \
  -v "$DEST:/backup" \
  -v "$PWD/backend/app:/app/backend/app:ro" \
  api python -m app.cli.backup --dest /backup
