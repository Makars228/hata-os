#!/bin/bash
# Сервер-ноутбук: якщо зникло живлення (інвертор відключився) — не чекати, поки сяде батарея,
# а заснути і прокидатися за таймером, щоб перевірити, чи живлення повернулось.
# Без роутера сервер однаково без мережі, а в сні батареї вистачає на добу+.
#
# Запуск: systemd-сервіс sleep-on-battery.service (від root).

AC=/sys/class/power_supply/ACAD/online
BAT=/sys/class/power_supply/BAT1/capacity
OFF_BEFORE_SLEEP_SEC=${OFF_BEFORE_SLEEP_SEC:-300}   # скільки без живлення, перш ніж заснути
WAKE_EVERY_SEC=${WAKE_EVERY_SEC:-1200}              # прокидатись для перевірки кожні 20 хв
LOG="$(cd "$(dirname "$0")/.." && pwd)/logs/sleep_on_battery.log"

mkdir -p "$(dirname "$LOG")"
log() { echo "$(date '+%F %T') $*" >> "$LOG"; }

ac_online() { [ "$(cat "$AC" 2>/dev/null)" = "1" ]; }
bat() { cat "$BAT" 2>/dev/null || echo "?"; }

set_wake_alarm() {
    if command -v rtcwake >/dev/null 2>&1; then
        rtcwake -m no -s "$1" >/dev/null 2>&1 && return 0
    fi
    echo 0 > /sys/class/rtc/rtc0/wakealarm 2>/dev/null
    echo "+$1" > /sys/class/rtc/rtc0/wakealarm
}

log "started (sleep after ${OFF_BEFORE_SLEEP_SEC}s without power, wake every ${WAKE_EVERY_SEC}s)"
off_since=""
while true; do
    if ac_online; then
        if [ -n "$off_since" ]; then
            log "power is back, battery $(bat)%"
        fi
        off_since=""
        sleep 20
        continue
    fi

    now=$(date +%s)
    [ -z "$off_since" ] && { off_since=$now; log "no power, battery $(bat)% — waiting ${OFF_BEFORE_SLEEP_SEC}s"; }

    if [ $((now - off_since)) -ge "$OFF_BEFORE_SLEEP_SEC" ]; then
        log "sleeping ${WAKE_EVERY_SEC}s, battery $(bat)%"
        sync
        if set_wake_alarm "$WAKE_EVERY_SEC"; then
            systemctl suspend
            # sleep не рахує час у сні: ці 90 с пройдуть уже після пробудження
            sleep 90
            log "woke up: power=$(cat "$AC" 2>/dev/null) battery $(bat)%"
            # якщо живлення так і немає — одразу знову спати
            ac_online || off_since=$((now - OFF_BEFORE_SLEEP_SEC))
        else
            log "could not set wake alarm — NOT sleeping"
            sleep 60
        fi
    else
        sleep 20
    fi
done
