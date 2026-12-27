#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT_DIR"

HOST="${HATAOS_HOST:-0.0.0.0}"
PORT="${HATAOS_PORT:-8000}"

if [[ ! -x "$ROOT_DIR/venv/bin/python" ]]; then
  echo "Помилка: не знайдено venv python у $ROOT_DIR/venv/bin/python"
  exit 1
fi

if command -v cloudflared >/dev/null 2>&1; then
  CLOUDFLARED_CMD="cloudflared"
elif [[ -x "$ROOT_DIR/cloudflared" ]]; then
  CLOUDFLARED_CMD="$ROOT_DIR/cloudflared"
else
  echo "Помилка: cloudflared не знайдено (ані в PATH, ані в корені проекту)."
  exit 1
fi

if command -v fuser >/dev/null 2>&1; then
  fuser -k "${PORT}/tcp" 2>/dev/null || true
  sleep 1
fi

echo "Запуск HataOS API на ${HOST}:${PORT}..."
"$ROOT_DIR/venv/bin/python" -m uvicorn HataOS.app:app --host "$HOST" --port "$PORT" &
API_PID=$!

cleanup() {
  echo "Завершення процесів..."
  kill "$API_PID" "$TUNNEL_PID" >/dev/null 2>&1 || true
}
trap cleanup EXIT INT TERM

echo "Запуск Cloudflare Tunnel -> http://127.0.0.1:${PORT}"
"$CLOUDFLARED_CMD" tunnel --url "http://127.0.0.1:${PORT}" &
TUNNEL_PID=$!

wait "$API_PID" "$TUNNEL_PID"
