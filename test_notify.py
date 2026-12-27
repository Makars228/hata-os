#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Тестові сповіщення з усіх каналів; у консолі — очікуваний розклад і час відправки."""
from __future__ import annotations

import asyncio
import json
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

try:
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parent / ".env")
except ImportError:
    pass

KYIV = ZoneInfo("Europe/Kyiv")


def _print_row(module: str, scheduled_note: str, sent_at: datetime) -> None:
    print(
        f"[{module}] очікування / розклад: {scheduled_note}\n"
        f"           факт відправки (Europe/Kyiv): {sent_at.isoformat(timespec='seconds')}\n"
    )


async def main() -> int:
    from aiogram import Bot

    from config import ADMIN_ID, USER2_ID, TOKEN

    if not TOKEN or not ADMIN_ID:
        print("Потрібні TELEGRAM_BOT_TOKEN (або BOT_TOKEN) і ADMIN_TELEGRAM_ID у .env", file=sys.stderr)
        return 1

    print(
        f"Час процесу: datetime.now()={datetime.now().isoformat(timespec='seconds')} "
        f"| Europe/Kyiv={datetime.now(KYIV).isoformat(timespec='seconds')}\n"
    )

    bot = Bot(token=TOKEN)
    repo = Path(__file__).resolve().parent

    sched_rm = "немає активних щоденних у reminders.json (лише тестове повідомлення)"
    try:
        from storage import reminders_store as store

        reminder_uids: list = [None]
        if USER2_ID:
            reminder_uids.append(USER2_ID)
        for uid in reminder_uids:
            for r in store.load_reminders(uid):
                if r.get("kind") == "daily" and r.get("enabled", True):
                    sched_rm = (
                        f"щодня {int(r['hour']):02d}:{int(r['minute']):02d} за київським часом "
                        f"(APScheduler timezone=Europe/Kyiv)"
                    )
                    break
            else:
                continue
            break
    except Exception as e:
        sched_rm = f"не вдалося прочитати reminders: {e}"

    t0 = time.perf_counter()
    t_send = datetime.now(KYIV)
    await bot.send_message(
        ADMIN_ID,
        f"🧪 [TEST Нагадування] Перевірка каналу.\nРозклад у файлі: {sched_rm}",
    )
    _print_row("Нагадування", sched_rm, t_send)
    print(f"           мережова затримка ~{(time.perf_counter() - t0) * 1000:.0f} ms\n")

    sched_w = "дефолт 08:00 (якщо немає weather_notify.json)"
    wpath = repo / "weather_notify.json"
    if wpath.is_file():
        try:
            raw = json.loads(wpath.read_text(encoding="utf-8"))
            if not raw.get("enabled", True):
                sched_w = "сповіщення погоди вимкнені (weather_notify.json)"
            else:
                sched_w = (
                    f"щодня {int(raw.get('hour', 8)):02d}:{int(raw.get('minute', 0)):02d} "
                    "Europe/Kyiv (CronTrigger)"
                )
        except Exception as e:
            sched_w = f"помилка читання weather_notify.json: {e}"

    t_send = datetime.now(KYIV)
    try:
        from system.weather_core import get_daily_morning_message

        body = await asyncio.to_thread(get_daily_morning_message)
        text = "🧪 [TEST Погода]\n" + body
    except Exception as e:
        text = f"🧪 [TEST Погода] не вдалося отримати прогноз: {e}"
    await bot.send_message(ADMIN_ID, text)
    _print_row("Погода", sched_w, t_send)

    sched_d = "за подіями DESS (пороги АКБ/мережі), без календарного часу"
    t_send = datetime.now(KYIV)
    try:
        from dess_hataos_telegram import (
            fetch_inverter_status_for_admin,
            send_telegram,
            _telegram_credentials,
        )

        body = await asyncio.to_thread(fetch_inverter_status_for_admin)
        tok, cid = _telegram_credentials()
        if tok and cid:
            await asyncio.to_thread(
                send_telegram,
                tok,
                cid,
                f"🧪 [TEST DESS / інвертор]\n{body}",
            )
        else:
            await bot.send_message(
                ADMIN_ID,
                f"🧪 [TEST DESS] немає TELEGRAM_CHAT_ID у .env — статус:\n{body}",
            )
    except Exception as e:
        await bot.send_message(ADMIN_ID, f"🧪 [TEST DESS / інвертор] помилка: {e}")
    _print_row("DESS / інвертор", sched_d, t_send)

    sched_l = "за зміною 220 В у SmartESS (power present / lost), без календарного часу"
    t_send = datetime.now(KYIV)
    await bot.send_message(
        ADMIN_ID,
        "🧪 [TEST Світло / SmartESS]\n"
        "Той самий чат, що для «💡 Світло пропало!» / «🔋 Мережа активна».",
    )
    _print_row("Світло (SmartESS)", sched_l, t_send)

    await bot.session.close()
    print("Готово.")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
