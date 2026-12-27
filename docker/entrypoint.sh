#!/bin/sh
set -e
# NSS: файли з telegram-bot-api (uid 101) — getpwuid(101) без запису в passwd давав би помилки в деяких утилітах.
if command -v getent >/dev/null 2>&1; then
  if ! getent passwd 101 >/dev/null 2>&1; then
    getent group 101 >/dev/null 2>&1 || groupadd -g 101 telegram-bot-api 2>/dev/null || true
    useradd -u 101 -g 101 --system --no-create-home --shell /usr/sbin/nologin telegram-bot-api 2>/dev/null || true
  fi
fi
# Мінімальна структура каталогів у контейнері (код змонтовано в /app)
mkdir -p /app/data/journals /app/logs /app/temp_convert
chmod 0777 /app/temp_convert || true
exec "$@"
