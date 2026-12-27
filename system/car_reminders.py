# -*- coding: utf-8 -*-
"""Щотижневе нагадування вписати пробіг.

П'ятниця 12:00 — якщо пробіг не вписували останні 3 дні.
Субота 12:00 — повтор, якщо в п'ятницю нагадування було і пробіг відтоді не вписано
(не відповів або натиснув «Потім»).
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from aiogram import Bot
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from config import ADMIN_ID
from storage import car
from storage.outbound_send_guard import claim_send_slot

logger = logging.getLogger(__name__)
KYIV_TZ = ZoneInfo("Europe/Kyiv")
SKIP_IF_ENTERED_WITHIN_DAYS = 3

_scheduler: AsyncIOScheduler | None = None
_bot: Bot | None = None


def _prompt_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="⏰ Потім", callback_data="car:later"),
    ]])


def _prompt_text(repeat: bool) -> str:
    last = car.last_mileage()
    head = "🚗 Нагадую ще раз: який зараз пробіг?" if repeat else "🚗 Який зараз пробіг?"
    tail = (f"\nОстанній: {car.fmt_km(last['km'])} ({car.fmt_date(last['created_at'])})" if last else "")
    return f"{head}{tail}\n\nПросто напиши число у відповідь."


async def _send_prompt(repeat: bool) -> None:
    if _bot is None or not ADMIN_ID:
        return
    key = f"car:prompt:{date.today().isoformat()}"
    if not claim_send_slot(key, window_sec=6 * 3600):
        return
    await _bot.send_message(ADMIN_ID, _prompt_text(repeat), reply_markup=_prompt_kb())
    car.kv_set("prompt_pending", "1")


async def friday_job() -> None:
    try:
        if car.mileage_entered_within(SKIP_IF_ENTERED_WITHIN_DAYS):
            car.kv_set("prompt_fri_sent", None)
            logger.info("car: п'ятничне нагадування пропущено (пробіг свіжий)")
            return
        await _send_prompt(repeat=False)
        car.kv_set("prompt_fri_sent", datetime.now().replace(microsecond=0).isoformat(sep=" "))
    except Exception:
        logger.exception("car friday_job failed")


async def saturday_job() -> None:
    try:
        sent_raw = car.kv_get("prompt_fri_sent")
        if not sent_raw:
            return
        sent = datetime.fromisoformat(sent_raw)
        if datetime.now() - sent > timedelta(days=2):
            return  # старе — не цього тижня
        last = car.last_mileage()
        if last and datetime.fromisoformat(last["created_at"]) >= sent:
            return  # відповів після п'ятниці
        await _send_prompt(repeat=True)
        car.kv_set("prompt_fri_sent", None)
    except Exception:
        logger.exception("car saturday_job failed")


async def init_car_scheduler(bot: Bot) -> None:
    global _scheduler, _bot
    _bot = bot
    car.ensure_db()
    if _scheduler is not None:
        return
    _scheduler = AsyncIOScheduler(timezone=KYIV_TZ)
    _scheduler.add_job(friday_job, CronTrigger(day_of_week="fri", hour=12, minute=0, timezone=KYIV_TZ),
                       id="car:fri", misfire_grace_time=3 * 3600, coalesce=True, replace_existing=True)
    _scheduler.add_job(saturday_job, CronTrigger(day_of_week="sat", hour=12, minute=0, timezone=KYIV_TZ),
                       id="car:sat", misfire_grace_time=3 * 3600, coalesce=True, replace_existing=True)
    _scheduler.start()


async def shutdown_car_scheduler() -> None:
    global _scheduler, _bot
    if _scheduler is not None:
        _scheduler.shutdown(wait=False)
        _scheduler = None
    _bot = None
