# -*- coding: utf-8 -*-
import asyncio
import logging
import time

from aiogram import Bot
import psutil

from config import (
    ALARM_COOLDOWN_SEC,
    CHECK_INTERVAL_SEC,
    DISK_CHECK_PATH,
    DISK_FREE_THRESHOLD_GB,
    WATCHDOG_DISK_CHECK_INTERVAL_SEC,
    WATCHDOG_TEMP_THRESHOLD_C,
)
from system import alarm_state
from system.metrics import get_cpu_temp_celsius
from storage.notifications import add_notification

logger = logging.getLogger(__name__)


async def temperature_monitor_loop(bot: Bot):
    while True:
        async with alarm_state.state_lock:
            chat_id = alarm_state.alarm_chat_id
        if chat_id is None:
            await asyncio.sleep(CHECK_INTERVAL_SEC)
            continue

        temp = await asyncio.to_thread(get_cpu_temp_celsius)
        if temp is None:
            logger.warning(
                "Температура CPU недоступна. Перевір доступ до sensors/права (можливо потрібен sudo)."
            )
        if temp is not None and temp > WATCHDOG_TEMP_THRESHOLD_C:
            now = time.monotonic()
            should_send_temp_alarm = False
            async with alarm_state.state_lock:
                if now - alarm_state.last_alarm_monotonic >= ALARM_COOLDOWN_SEC:
                    alarm_state.last_alarm_monotonic = now
                    should_send_temp_alarm = True
            if should_send_temp_alarm:
                try:
                    await bot.send_message(
                        chat_id,
                        f"🚨 ПЕРЕГРІВ! Сервер: {temp:.1f}°C (поріг {WATCHDOG_TEMP_THRESHOLD_C:.1f}°C)",
                    )
                except Exception:
                    logger.exception("Не вдалося надіслати alarm про перегрів")

        now = time.monotonic()
        should_check_disk = False
        async with alarm_state.state_lock:
            if now - alarm_state.last_disk_check_monotonic >= WATCHDOG_DISK_CHECK_INTERVAL_SEC:
                alarm_state.last_disk_check_monotonic = now
                should_check_disk = True
        if not should_check_disk:
            # Не крутимо busy-loop, якщо цього разу перевірка диска не потрібна, але перевіримо мережу.
            pass
        else:
            try:
                disk = await asyncio.to_thread(psutil.disk_usage, DISK_CHECK_PATH)
                free_gb = disk.free / (1024**3)
            except Exception:
                logger.exception(
                    "Не вдалося прочитати вільний диск для %s. Перевір права доступу до системних шляхів.",
                    DISK_CHECK_PATH,
                )
                free_gb = None
            if free_gb is not None and free_gb < DISK_FREE_THRESHOLD_GB:
                try:
                    await bot.send_message(
                        chat_id,
                        f"🚨 Мало місця на диску! Залишилось: {free_gb:.1f} ГБ",
                    )
                except Exception:
                    logger.exception("Не вдалося надіслати alarm про диск")

        # Network speed check (/sys/class/net/enp2s0f1/speed)
        now = time.monotonic()
        should_check_net = False
        async with alarm_state.state_lock:
            if now - alarm_state.last_net_speed_check_monotonic >= CHECK_INTERVAL_SEC:
                alarm_state.last_net_speed_check_monotonic = now
                should_check_net = True
        
        if should_check_net:
            speed_val = None
            try:
                def _read_speed():
                    path = "/sys/class/net/enp2s0f1/speed"
                    try:
                        with open(path, "r", encoding="utf-8") as f:
                            return int(f.read().strip())
                    except Exception:
                        return None
                speed_val = await asyncio.to_thread(_read_speed)
            except Exception:
                pass

            if speed_val is not None:
                async with alarm_state.state_lock:
                    was_low = alarm_state.network_speed_low_active
                    if speed_val < 1000:
                        if not was_low:
                            alarm_state.network_speed_low_active = True
                            alert_msg = f"🚨 ПРОСІДАННЯ МЕРЕЖІ! Сервер: {speed_val} Мбіт/с (поріг 1000 Мбіт/с). Інтерфейс: enp2s0f1"
                            try:
                                await bot.send_message(chat_id, alert_msg)
                            except Exception:
                                logger.exception("Не вдалося надіслати alarm про просідання мережі в Telegram")
                            try:
                                await asyncio.to_thread(add_notification, "system", alert_msg)
                            except Exception:
                                logger.exception("Не вдалося записати alarm про просідання мережі у HataOS notifications")
                    else:
                        if was_low:
                            alarm_state.network_speed_low_active = False
                            recovery_msg = f"🟢 МЕРЕЖА ВІДНОВЛЕНА! Поточна швидкість: {speed_val} Мбіт/с (1 Гбіт/с). Інтерфейс: enp2s0f1"
                            try:
                                await bot.send_message(chat_id, recovery_msg)
                            except Exception:
                                logger.exception("Не вдалося надіслати відновлення мережі в Telegram")
                            try:
                                await asyncio.to_thread(add_notification, "system", recovery_msg)
                            except Exception:
                                logger.exception("Не вдалося записати відновлення мережі у HataOS notifications")

        await asyncio.sleep(CHECK_INTERVAL_SEC)
