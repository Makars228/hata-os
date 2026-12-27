#!/usr/bin/env bash
# «Команда порятунку»: повний перезапуск стеку Hata (після змін compose / зависань).
set -euo pipefail
cd "$(dirname "$0")"

log() { printf '[restart_all] %s\n' "$*"; }

stop_conflicting_local_tg_api() {
  local units=(
    "tg-api.service"
    "tg-api.servi"
  )
  for unit in "${units[@]}"; do
    if systemctl cat "$unit" >/dev/null 2>&1; then
      if systemctl is-enabled "$unit" >/dev/null 2>&1; then
        log "disable local unit: $unit"
        sudo systemctl disable "$unit" >/dev/null 2>&1 || true
      fi
      if systemctl is-active "$unit" >/dev/null 2>&1; then
        log "stop local unit: $unit"
        sudo systemctl stop "$unit" >/dev/null 2>&1 || true
      fi
    fi
  done

  if docker ps -a --format '{{.Names}}' | awk '$0=="telegram-bot-api"{found=1} END{exit found?0:1}'; then
    log "remove legacy container: telegram-bot-api"
    docker rm -f telegram-bot-api >/dev/null 2>&1 || true
  fi
}

check_local_conflicts() {
  local patterns=(
    "telegram-bot-api"
    "uvicorn HataOS.app:app"
    "python .*main.py"
    "python .*bot.py"
    "dess_hataos_telegram.py"
  )
  log "scan local processes that may conflict with containers"
  for p in "${patterns[@]}"; do
    if pgrep -af "$p" >/dev/null 2>&1; then
      log "detected process pattern: $p"
      pgrep -af "$p" || true
    fi
  done
}

log "force release port 8081"
sudo fuser -k 8081/tcp >/dev/null 2>&1 || true

stop_conflicting_local_tg_api
check_local_conflicts

log "restart compose stack"
docker compose up -d --force-recreate

log "post-check: port 8081 owner"
ss -ltnp | awk 'NR==1 || /:8081[[:space:]]/' || true
