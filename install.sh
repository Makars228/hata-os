#!/usr/bin/env bash
# Встановлення Hata Bot + HataOS на Debian/Ubuntu однією командою:
#   sudo ./install.sh
# Повторний запуск безпечний: наявні .env і data/ не змінюються.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"
SYSTEMD_DIR="/etc/systemd/system"
SERVICES=(hata-bot dess-hataos-telegram hata-os)

say() { printf '\n\033[1m%s\033[0m\n' "$*"; }
die() { printf 'Помилка: %s\n' "$*" >&2; exit 1; }

check_system() {
  [[ $EUID -eq 0 ]] || die "запусти з sudo: sudo ./install.sh"
  command -v apt-get >/dev/null || die "підтримуються лише Debian/Ubuntu (потрібен apt)."
  command -v systemctl >/dev/null || die "потрібен systemd."
  # systemd і sed нижче не дружать зі спецсимволами у шляху.
  [[ "$ROOT" =~ ^[A-Za-z0-9/_.-]+$ ]] || die "у шляху $ROOT є пробіли або нелатинські літери. Перенеси теку, напр. у /opt/hata_bot."
}

check_not_in_docker() {
  command -v docker >/dev/null || return 0
  local name
  for name in $(docker ps --format '{{.Names}}' 2>/dev/null || true); do
    case "$name" in
      hata-bot|hata-hataos) die "контейнер $name вже працює, буде друга копія. Спершу: docker stop $name" ;;
      hata-dess)
        echo "Монітор інвертора вже працює у Docker (hata-dess) — сервіс systemd для нього не ставлю."
        SERVICES=(hata-bot hata-os) ;;
    esac
  done
}

install_packages() {
  say "1/4 Системні пакети"
  apt-get update -qq
  DEBIAN_FRONTEND=noninteractive apt-get install -y -qq \
    python3 python3-venv python3-pip ffmpeg curl psmisc iputils-ping speedtest-cli \
    tesseract-ocr tesseract-ocr-ukr
  python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' || die "потрібен Python 3.10 або новіший."
}

install_python() {
  say "2/4 Python-бібліотеки (кілька хвилин)"
  [[ -x venv/bin/python ]] || python3 -m venv venv
  venv/bin/pip install -q --upgrade pip
  venv/bin/pip install -q -r requirements.txt
}

write_env() {
  say "3/4 Конфігурація"
  mkdir -p data/journals logs temp_convert docs/manuals
  if [[ -f .env ]]; then
    echo ".env вже є — не чіпаю."
    return
  fi
  local password data_root
  password="${HATA_PASSWORD:-$(python3 -c 'import secrets; print(secrets.token_urlsafe(12))')}"
  data_root="${DATA_ROOT:-$([[ -d /DATA ]] && echo /DATA || echo "$ROOT/mnt_DATA")}"
  mkdir -p "$data_root"/{Torrents/{Movies,Shows,Trash,Apps},notes,reminders,cloud}
  (
    umask 077
    cat > .env <<EOF
# Створено install.sh. Решта налаштувань — у HataOS → Налаштування → Система.
# Усі можливі змінні описані в .env.example.
HATA_PASSWORD=$password
DATA_ROOT=$data_root
HATAOS_PORT=${HATAOS_PORT:-8000}
# Звичайний хмарний Telegram API (файли до 20 МБ). Локальний сервер — див. README.
USE_LOCAL_TELEGRAM_BOT_API=0
EOF
  )
  NEW_PASSWORD="$password"
}

render_units() {
  local target="$1" port unit
  port="$(sed -n 's/^HATAOS_PORT=\([0-9]\+\).*/\1/p' .env | tail -n1)"
  for unit in "${SERVICES[@]}"; do
    sed -e "s|@ROOT@|$ROOT|g" -e "s|@PORT@|${port:-8000}|g" "systemd/$unit.service" > "$target/$unit.service"
  done
}

start_services() {
  say "4/4 Автозапуск"
  render_units "$SYSTEMD_DIR"
  systemctl daemon-reload
  systemctl enable -q "${SERVICES[@]}"
  systemctl restart "${SERVICES[@]}"
}

finish() {
  local port ip
  port="$(sed -n 's/^HATAOS_PORT=\([0-9]\+\).*/\1/p' .env | tail -n1)"
  ip="$(hostname -I 2>/dev/null | awk '{print $1}')"
  say "Готово!"
  echo "Відкрий у браузері:  http://${ip:-localhost}:${port:-8000}"
  if [[ -n "${NEW_PASSWORD:-}" ]]; then
    echo "Пароль для входу:    $NEW_PASSWORD"
  fi
  echo "Далі: Налаштування → Система (токен бота, qBittorrent, інвертор, батареї)."
}

main() {
  check_system
  check_not_in_docker
  install_packages
  install_python
  write_env
  start_services
  finish
}

# Дозволяє тестам підключити функції без запуску встановлення.
if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  main "$@"
fi
