#!/usr/bin/env bash
# Локальний Telegram Bot API одним контейнером (альтернатива docker compose).
# TELEGRAM_API_ID / TELEGRAM_API_HASH беруться з telegram-api.env або .env.
set -euo pipefail
cd "$(dirname "$0")"
set -a
[[ -f .env ]] && source .env
[[ -f telegram-api.env ]] && source telegram-api.env
set +a
: "${TELEGRAM_API_ID:?не задано}" "${TELEGRAM_API_HASH:?не задано}"
DATA="${TELEGRAM_API_DIR:-$HOME/telegram-bot-data}"

sudo docker rm -f telegram-bot-api 2>/dev/null || true
mkdir -p "$DATA"
# У контейнері процес працює від 101:101.
sudo chown -R 101:101 "$DATA"
sudo docker run -d \
  --name telegram-bot-api \
  --restart always \
  -p "${TELEGRAM_HTTP_PORT:-8081}:8081" \
  -v "$DATA:/var/lib/telegram-bot-api" \
  -e "TELEGRAM_API_ID=$TELEGRAM_API_ID" \
  -e "TELEGRAM_API_HASH=$TELEGRAM_API_HASH" \
  -e TELEGRAM_LOCAL=1 \
  aiogram/telegram-bot-api
