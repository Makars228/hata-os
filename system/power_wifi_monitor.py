# -*- coding: utf-8 -*-
"""Моніторинг інтернету (8.8.8.8) з обліком простою.

Світло (220V) тут більше НЕ перевіряється: це робить dess_hataos_telegram.py через дані інвертора.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import time
from datetime import datetime
from pathlib import Path

from aiogram import Bot

from config import (
    POWER_INTERNET_PING_HOST,
    POWER_PING_MISS_THRESHOLD,
    POWER_WIFI_CHECK_INTERVAL_SEC,
    POWER_WIFI_STATE_FILE,
    DESS_ENERGY_JSON_FILE,
)
from system import alarm_state

logger = logging.getLogger(__name__)

# Доставка в Telegram йде через той самий Bot (сесія в main.py — локальний API 127.0.0.1),
# окремого HTTP-зв'язку монітор↔бот немає; LAN IP сервера на ping роутера не впливає.
_reported_internet_ok: bool | None = None  # інтернет через 8.8.8.8
_internet_miss_streak: int = 0
_state_file = Path(POWER_WIFI_STATE_FILE)
_durability_state: dict[str, str | None] = {
    "power_lost_at": None,
    "internet_lost_at": None,
}
_PING_BIN = "/usr/bin/ping"
_startup_status_sent: bool = False
# Сторож DESS-монітора: якщо dess_energy.json давно не оновлювався — процес dess_hataos_telegram
# впав/завис і сповіщення про світло НЕ прийдуть. Попереджаємо з бота (інший процес).
_DESS_WATCHDOG_MIN = int(os.getenv("DESS_WATCHDOG_MIN", "15"))
_dess_watchdog_alerted: bool = False


def _dess_json_age_min() -> float | None:
    try:
        return (time.time() - Path(DESS_ENERGY_JSON_FILE).stat().st_mtime) / 60.0
    except OSError:
        return None


async def _check_dess_watchdog(bot: Bot, chat_id: int) -> None:
    global _dess_watchdog_alerted
    age = _dess_json_age_min()
    if age is None:
        return
    if age >= _DESS_WATCHDOG_MIN and not _dess_watchdog_alerted:
        text = (
            f"⚠️ Монітор інвертора (DESS) не оновлював дані вже {int(age)} хв.\n"
            "Сповіщення про світло зараз НЕ прийдуть. "
            "Перевір контейнер: docker logs --tail 50 hata-dess"
        )
        try:
            await _send_notification(bot, chat_id, text)
            _dess_watchdog_alerted = True
        except Exception:
            logger.exception("Не вдалося надіслати попередження сторожа DESS")
    elif age < _DESS_WATCHDOG_MIN and _dess_watchdog_alerted:
        try:
            await _send_notification(bot, chat_id, "✅ Монітор інвертора (DESS) знову працює.")
            _dess_watchdog_alerted = False
        except Exception:
            logger.exception("Не вдалося надіслати відновлення сторожа DESS")


def _flush_stdout() -> None:
    sys.stdout.flush()


def _debug_print(message: str) -> None:
    """Лише для глибокої діагностики."""
    logger.debug("%s", message)


async def _send_notification(bot: Bot, chat_id: int, text: str) -> None:
    logger.debug("Відправка сповіщення моніторингу в Telegram")
    await bot.send_message(chat_id, text)


def _load_state() -> None:
    global _durability_state
    try:
        if not _state_file.is_file():
            _save_state()
            return
        raw = _state_file.read_text(encoding="utf-8")
        if not raw.strip():
            # Порожній файл після ручного створення/збою: відновлюємо дефолтний JSON.
            _save_state()
            return
        data = json.loads(raw)
        if not isinstance(data, dict):
            _save_state()
            return
        if isinstance(data, dict):
            _durability_state["power_lost_at"] = data.get("power_lost_at")
            _durability_state["internet_lost_at"] = data.get("internet_lost_at")
    except Exception as e:
        logger.warning(
            "Не вдалося зчитати стан power/internet monitor; відновлюю дефолт: %s",
            e,
        )
        _flush_stdout()
        _durability_state = {"power_lost_at": None, "internet_lost_at": None}
        _save_state()


def _save_state() -> None:
    try:
        _state_file.parent.mkdir(parents=True, exist_ok=True)
        _state_file.write_text(
            json.dumps(_durability_state, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception as e:
        logger.warning("Не вдалося зберегти стан power/internet monitor: %s", e)
        _flush_stdout()


def _fmt_hms(dt: datetime) -> str:
    return dt.strftime("%H:%M:%S")


def _fmt_duration(start: datetime, end: datetime) -> str:
    total = max(0, int((end - start).total_seconds()))
    hh = total // 3600
    mm = (total % 3600) // 60
    ss = total % 60
    return f"{hh:02d}:{mm:02d}:{ss:02d}"


def _fmt_duration_ua(start: datetime, end: datetime) -> str:
    total = max(0, int((end - start).total_seconds()))
    hh = total // 3600
    mm = (total % 3600) // 60
    if hh > 0:
        return f"{hh}г {mm}хв"
    return f"{mm}хв"


def _parse_iso_dt(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        return None


async def _ping_host_reachable(host: str) -> bool:
    proc = await asyncio.create_subprocess_exec(
        _PING_BIN,
        "-c",
        "1",
        "-W",
        "1",
        host,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        await asyncio.wait_for(proc.wait(), timeout=1.5)
    except asyncio.TimeoutError:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        return False
    return proc.returncode == 0


async def power_wifi_monitor_loop(bot: Bot) -> None:
    global _reported_internet_ok, _internet_miss_streak, _startup_status_sent
    logger.info("Цикл моніторингу інтернету запущено")
    _load_state()
    # Світло тепер відстежує DESS-монітор; старий power_lost_at із Wi‑Fi-скану скидаємо.
    if _durability_state.get("power_lost_at") is not None:
        _durability_state["power_lost_at"] = None
        _save_state()
    while True:
        async with alarm_state.state_lock:
            chat_id = alarm_state.alarm_chat_id
        if chat_id is None:
            await asyncio.sleep(POWER_WIFI_CHECK_INTERVAL_SEC)
            continue

        await _check_dess_watchdog(bot, chat_id)

        internet_ping_ok = await _ping_host_reachable(POWER_INTERNET_PING_HOST)
        _debug_print(f"DEBUG Monitoring: Internet check result is {internet_ping_ok}")

        if internet_ping_ok:
            _internet_miss_streak = 0
            internet_ok = True
        else:
            _internet_miss_streak += 1
            if _internet_miss_streak >= POWER_PING_MISS_THRESHOLD:
                internet_ok = False
            else:
                internet_ok = _reported_internet_ok

        prev_internet = _reported_internet_ok
        _reported_internet_ok = internet_ok

        if not _startup_status_sent:
            try:
                internet_status = "Online" if internet_ok else "Offline"
                await _send_notification(
                    bot,
                    chat_id,
                    (
                        "Система моніторингу запущена.\n"
                        f"Інтернет: {internet_status}\n"
                        "Світло: відстежується через інвертор (DESS)"
                    ),
                )
                _startup_status_sent = True
            except Exception:
                logger.exception("Не вдалося надіслати стартове сповіщення моніторингу")
                _flush_stdout()

        if (
            prev_internet is None
            and internet_ok is False
            and _durability_state["internet_lost_at"] is None
        ):
            _durability_state["internet_lost_at"] = datetime.now().isoformat(timespec="seconds")
            _save_state()

        if (
            prev_internet is not None
            and internet_ok is not None
            and prev_internet != internet_ok
        ):
            try:
                now = datetime.now()
                if internet_ok is False:
                    _durability_state["internet_lost_at"] = now.isoformat(timespec="seconds")
                    _save_state()
                    await _send_notification(
                        bot,
                        chat_id,
                        "🌐 Інтернет недоступний: 8.8.8.8 не відповідає.",
                    )
                else:
                    restore_time = now
                    lost_time = _parse_iso_dt(_durability_state.get("internet_lost_at"))
                    _durability_state["internet_lost_at"] = None
                    _save_state()
                    if lost_time:
                        text = (
                            "🌐 Інтернет відновлено!\n"
                            f"• Пропав о: {_fmt_hms(lost_time)}\n"
                            f"• Відновився о: {_fmt_hms(restore_time)}\n"
                            f"• Інтернету не було: {_fmt_duration_ua(lost_time, restore_time)} "
                            f"([{_fmt_duration(lost_time, restore_time)}])"
                        )
                    else:
                        text = "🌐 Інтернет відновлено!"
                    await _send_notification(bot, chat_id, text)
            except Exception:
                logger.exception("Не вдалося надіслати сповіщення про інтернет")
                _flush_stdout()

        await asyncio.sleep(POWER_WIFI_CHECK_INTERVAL_SEC)


async def get_power_network_status_line() -> str:
    """Повертає компактний рядок статусу 220V (інвертор DESS) + інтернет для панелі адміна."""
    from dess_hataos_telegram import fetch_grid_voltage_status_line_sync

    power_line = await asyncio.to_thread(fetch_grid_voltage_status_line_sync)
    internet_ok = _reported_internet_ok
    if internet_ok is None:
        internet_ok = await _ping_host_reachable(POWER_INTERNET_PING_HOST)

    internet_line = "🌐 Internet: Online" if internet_ok else "📡 Internet: Offline"
    return f"{power_line} | {internet_line}"


async def get_power_network_status_line_live() -> str:
    """Live-перевірка 220V (інвертор) + інтернету для екрану «Статус»."""
    from dess_hataos_telegram import fetch_grid_voltage_status_line_sync

    power_line = await asyncio.to_thread(fetch_grid_voltage_status_line_sync)
    internet_ok = await _ping_host_reachable(POWER_INTERNET_PING_HOST)
    internet_line = "🌐 Internet: Online" if internet_ok else "📡 Internet: Offline"
    return f"{power_line} | {internet_line}"
