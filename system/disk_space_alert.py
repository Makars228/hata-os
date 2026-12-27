# -*- coding: utf-8 -*-
"""Алерт при малому вільному місці на диску (окремо від Xbox і від температури)."""
import asyncio
import time

import psutil
from aiogram import Bot

from config import (
    ALARM_COOLDOWN_SEC,
    DISK_ALARM_MESSAGE,
    DISK_CHECK_PATH,
    DISK_FREE_THRESHOLD_GB,
)
from system import alarm_state


async def check_disk_and_notify(bot: Bot, chat_id: int) -> None:
    try:
        disk = await asyncio.to_thread(psutil.disk_usage, DISK_CHECK_PATH)
        free_gb = disk.free / (1024**3)
    except Exception:
        return

    if free_gb > DISK_FREE_THRESHOLD_GB:
        return

    now = time.monotonic()
    should_send = False
    async with alarm_state.state_lock:
        if now - alarm_state.last_disk_alarm_monotonic >= ALARM_COOLDOWN_SEC:
            alarm_state.last_disk_alarm_monotonic = now
            should_send = True
    if not should_send:
        return
    try:
        await bot.send_message(chat_id, DISK_ALARM_MESSAGE)
    except Exception:
        pass
