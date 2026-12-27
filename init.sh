#!/usr/bin/env bash
# Підготовка каталогів при першому запуску (хост або перед docker compose).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"

# Опційно підхопити DATA_ROOT з .env
if [[ -f "$ROOT/.env" ]]; then
  set -a
  # shellcheck source=/dev/null
  source "$ROOT/.env" || true
  set +a
fi

DATA_ROOT="${DATA_ROOT:-$ROOT/mnt_DATA}"
NC_DATA="${NEXTCLOUD_DATA_DIR:-$ROOT/nextcloud_data}"

echo "Корінь проєкту: $ROOT"
echo "DATA_ROOT (користувацькі дані / торренти / нотатки): $DATA_ROOT"
echo "Nextcloud data placeholder: $NC_DATA"

mkdir -p \
  "$ROOT/data" \
  "$ROOT/data/journals" \
  "$ROOT/logs" \
  "$ROOT/temp_convert" \
  "$NC_DATA" \
  "$DATA_ROOT/Torrents/Movies" \
  "$DATA_ROOT/Torrents/Shows" \
  "$DATA_ROOT/Torrents/Trash" \
  "$DATA_ROOT/Torrents/Apps" \
  "$DATA_ROOT/notes" \
  "$DATA_ROOT/reminders" \
  "$DATA_ROOT/AppData" \
  "$ROOT/docs/manuals"

if [[ ! -f "$ROOT/data/dashboard_tiles.json" ]]; then
  printf '%s\n' '{"tiles":[],"updated":""}' > "$ROOT/data/dashboard_tiles.json"
fi

echo "Готово. Далі: скопіюйте .env.example → .env, заповніть секрети, потім ./init.sh (вже зроблено) і docker compose up -d"
