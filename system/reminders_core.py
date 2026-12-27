# -*- coding: utf-8 -*-
"""APScheduler: відправка нагадувань і режим будильника."""
from __future__ import annotations

import asyncio
import logging
from calendar import monthrange
from datetime import datetime, timedelta
from datetime import time as dtime
from html import escape
from typing import Any
from zoneinfo import ZoneInfo

from aiogram import Bot
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger

from config import ADMIN_ID, USER2_ID
from storage import reminders_store as store
from storage.outbound_send_guard import claim_send_slot

logger = logging.getLogger(__name__)
KYIV_TZ = ZoneInfo("Europe/Kyiv")


def _resolve_fire_chat_id(
    r: dict[str, Any], user_id: int | None, default_chat: int | None
) -> int | None:
    """Куди слати сповіщення: з запису нагадування або за правилами користувача."""
    chat_id: int | None = None
    raw = r.get("notify_chat_id")
    if raw is not None:
        try:
            chat_id = int(raw)
        except (TypeError, ValueError):
            chat_id = None
    if chat_id is None:
        if user_id is None:
            chat_id = default_chat
        elif user_id == ADMIN_ID:
            chat_id = default_chat if default_chat is not None else ADMIN_ID
        else:
            chat_id = user_id
    if chat_id is None:
        return None
    # Сховище адміна (user_id None у планувальнику або явний ADMIN): не слати в чат другого користувача
    # через помилково перезаписаний alarm_chat_id після її /start.
    if user_id in (None, ADMIN_ID) and chat_id == USER2_ID:
        logger.warning(
            "Нагадування адміна: chat_id збігався з другим користувачем, перенаправляю на ADMIN_ID=%s",
            ADMIN_ID,
        )
        return ADMIN_ID
    return chat_id

_bot: Bot | None = None
_scheduler: AsyncIOScheduler | None = None
_fire_locks: dict[str, asyncio.Lock] = {}
_alarm_sessions: dict[str, dict[str, Any]] = {}


def _locks(rid: str) -> asyncio.Lock:
    if rid not in _fire_locks:
        _fire_locks[rid] = asyncio.Lock()
    return _fire_locks[rid]


def _as_kyiv(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=KYIV_TZ)
    return dt.astimezone(KYIV_TZ)


def last_due_before_now(r: dict[str, Any], now: datetime) -> datetime | None:
    now = _as_kyiv(now)
    kind = r.get("kind")
    if kind == "daily":
        h, m = int(r["hour"]), int(r["minute"])
        today = now.date()
        slot = datetime.combine(today, dtime(h, m), KYIV_TZ)
        if now >= slot:
            return slot
        return slot - timedelta(days=1)
    if kind == "once":
        if r.get("done"):
            return None
        fire_at = datetime.fromisoformat(str(r["fire_at"]))
        fire_at = _as_kyiv(fire_at)
        if fire_at <= now:
            return fire_at
        return None
    if kind == "monthly":
        dom = int(r["day"])
        h, m = int(r["hour"]), int(r["minute"])
        y, mo = now.year, now.month
        for _ in range(48):
            max_d = monthrange(y, mo)[1]
            d = min(dom, max_d)
            cand = datetime(y, mo, d, h, m, tzinfo=KYIV_TZ)
            if cand <= now:
                return cand
            if mo == 1:
                mo, y = 12, y - 1
            else:
                mo -= 1
        return None
    if kind == "weekly":
        weekday_map = {
            "mon": 0,
            "tue": 1,
            "wed": 2,
            "thu": 3,
            "fri": 4,
            "sat": 5,
            "sun": 6,
        }
        wd_raw = str(r.get("weekday", "")).lower()
        if wd_raw not in weekday_map:
            return None
        h, m = int(r["hour"]), int(r["minute"])
        target = weekday_map[wd_raw]
        days_back = (now.weekday() - target) % 7
        cand = datetime.combine(now.date(), dtime(h, m), KYIV_TZ) - timedelta(
            days=days_back
        )
        if cand <= now:
            return cand
        return cand - timedelta(days=7)
    return None


def should_catchup(r: dict[str, Any], now: datetime) -> bool:
    if not r.get("enabled", True):
        return False
    if r.get("kind") == "once" and r.get("done"):
        return False
    now_k = _as_kyiv(now)
    due = last_due_before_now(r, now_k)
    if due is None:
        return False
    if r.get("kind") != "once":
        try:
            created = datetime.fromisoformat(str(r.get("created_at", "")))
        except ValueError:
            created = now_k
        else:
            created = _as_kyiv(created)
        if due < created:
            return False
    lf_s = r.get("last_fired_at")
    if not lf_s:
        return True
    try:
        lf_dt = datetime.fromisoformat(str(lf_s))
    except ValueError:
        return True
    lf_dt = _as_kyiv(lf_dt)
    return lf_dt < due


def _reminder_owner_key(user_id: int | None) -> int:
    """Ключ власника для APScheduler: None → шлях адміна (ADMIN_ID у файлах)."""
    return ADMIN_ID if user_id is None else user_id


def job_id_for(rid: str, user_id: int | None = None) -> str:
    return f"rm:{_reminder_owner_key(user_id)}:{rid}"


def alarm_job_id(token: str) -> str:
    return f"rmal:{token}"


def remove_reminder_job(rid: str, user_id: int | None = None) -> None:
    if _scheduler is None:
        return
    jid = job_id_for(rid, user_id)
    try:
        _scheduler.remove_job(jid)
    except Exception:
        pass


def add_reminder_job(r: dict[str, Any], user_id: int | None = None) -> None:
    if _scheduler is None:
        return
    rid = r["id"]
    jid = job_id_for(rid, user_id)
    kind = r.get("kind")
    try:
        if kind == "daily":
            trigger = CronTrigger(
                hour=int(r["hour"]),
                minute=int(r["minute"]),
                timezone=KYIV_TZ,
            )
        elif kind == "monthly":
            trigger = CronTrigger(
                day=str(int(r["day"])),
                hour=int(r["hour"]),
                minute=int(r["minute"]),
                timezone=KYIV_TZ,
            )
        elif kind == "weekly":
            trigger = CronTrigger(
                day_of_week=str(r["weekday"]).lower(),
                hour=int(r["hour"]),
                minute=int(r["minute"]),
                timezone=KYIV_TZ,
            )
        elif kind == "once":
            if r.get("done"):
                return
            dt = _as_kyiv(datetime.fromisoformat(str(r["fire_at"])))
            now = datetime.now(KYIV_TZ)
            # Якщо час уже минув на момент збереження — не губимо спрацювання
            run_at = dt if dt > now else now + timedelta(seconds=2)
            trigger = DateTrigger(run_date=run_at)
        else:
            return
        _scheduler.add_job(
            _scheduled_fire,
            trigger,
            id=jid,
            args=[rid, user_id],
            replace_existing=True,
            misfire_grace_time=86400 * 7,
            coalesce=True,
        )
    except Exception as e:
        logger.exception("Не вдалося додати job нагадування %s: %s", rid, e)


def reschedule_all_from_disk(user_id: int | None = None) -> None:
    if _scheduler is None:
        return
    reminders = store.load_reminders(user_id)
    for r in store.active_reminders(reminders):
        add_reminder_job(r, user_id)


def reschedule_every_user_from_disk() -> None:
    """Підняти jobs для всіх відомих користувачів (окремі JSON-файли)."""
    reschedule_all_from_disk(None)
    reschedule_all_from_disk(USER2_ID)


async def _scheduled_fire(rid: str, owner_user_id: int | None = None) -> None:
    await fire_reminder(rid, catchup=False, user_id=owner_user_id)


def _remove_alarm_repeat_job(token: str) -> None:
    if _scheduler:
        try:
            _scheduler.remove_job(alarm_job_id(token))
        except Exception:
            pass
    _alarm_sessions.pop(token, None)


async def _alarm_repeat(token: str) -> None:
    hit = await asyncio.to_thread(store.find_reminder_and_owner_by_alarm_token, token)
    if hit:
        _reminders, r_hit, _owner = hit
        if r_hit.get("alarm_confirmed"):
            logger.info(
                "Будильник (повтор): token=%s — у JSON already confirmed, зупиняю повтори",
                token,
            )
            _remove_alarm_repeat_job(token)
            return

    sess = _alarm_sessions.get(token)
    if not sess and hit:
        _reminders, r_hit, owner = hit
        if _bot is None:
            _remove_alarm_repeat_job(token)
            return
        from system import alarm_state

        async with alarm_state.state_lock:
            default_chat = alarm_state.alarm_chat_id
        chat_id = _resolve_fire_chat_id(r_hit, owner, default_chat)
        if not chat_id:
            logger.warning("alarm_repeat: не визначено chat_id для token=%s", token)
            _remove_alarm_repeat_job(token)
            return
        sess = {
            "reminder_id": r_hit.get("id"),
            "chat_id": chat_id,
            "text": r_hit.get("text") or "",
            "user_id": owner,
        }
        _alarm_sessions[token] = sess

    if not sess or _bot is None:
        _remove_alarm_repeat_job(token)
        return

    hit_pre = await asyncio.to_thread(store.find_reminder_and_owner_by_alarm_token, token)
    if hit_pre and hit_pre[1].get("alarm_confirmed"):
        logger.info(
            "Будильник (повтор): безпосередньо перед відправкою token=%s вже confirmed",
            token,
        )
        _remove_alarm_repeat_job(token)
        return

    chat_id = sess.get("chat_id")
    text = sess.get("text", "")
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="\u2705 Виконано", callback_data=f"rm:ok:{token}"
                )
            ]
        ]
    )
    prefix = "\u23f0 <b>Нагадування</b> (\u23f1\ufe0f повтор)\n\n"
    dedup = f"alarm_repeat:{token}"
    if not claim_send_slot(dedup, window_sec=55):
        logger.info(
            "Будильник (повтор): пропуск дубля відправки для token=%s (dedup)", token
        )
        return
    logger.info("Надсилаю повтор будильника token=%s у chat_id=%s", token, chat_id)
    try:
        await _bot.send_message(
            chat_id,
            f"{prefix}{escape(text)}",
            parse_mode="HTML",
            reply_markup=kb,
        )
        logger.info("Повтор будильника token=%s надіслано успішно", token)
    except Exception as e:
        logger.warning("alarm_repeat send failed: %s", e)


async def fire_reminder(rid: str, *, catchup: bool, user_id: int | None = None) -> None:
    global _bot
    async with _locks(rid):
        reminders = await asyncio.to_thread(store.load_reminders, user_id)
        r = store.find_by_id(reminders, rid)
        if not r or not r.get("enabled", True):
            logger.warning(
                "Нагадування %s: запис не знайдено або вимкнено (user_id=%s)",
                rid,
                user_id,
            )
            return
        if r.get("kind") == "once" and r.get("done"):
            return

        now = datetime.now(KYIV_TZ)
        due = last_due_before_now(r, now)
        if due is None:
            logger.warning(
                "Нагадування %s: немає due (kind=%s user_id=%s fire_at=%s now=%s)",
                rid,
                r.get("kind"),
                user_id,
                r.get("fire_at"),
                now.isoformat(timespec="seconds"),
            )
            return

        lf_s = r.get("last_fired_at")
        if lf_s:
            try:
                lf_dt = _as_kyiv(datetime.fromisoformat(str(lf_s)))
                if lf_dt >= due:
                    return
            except ValueError:
                pass

        bot = _bot
        from system import alarm_state

        async with alarm_state.state_lock:
            default_chat = alarm_state.alarm_chat_id
        chat_id = _resolve_fire_chat_id(r, user_id, default_chat)

        if not bot or not chat_id:
            logger.warning(
                "Нагадування %s: немає bot або chat_id (user_id=%s default_chat=%s)",
                rid,
                user_id,
                default_chat,
            )
            return

        from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

        if catchup:
            prefix = "\U0001f504 <b>Пропущене нагадування</b> (бот був вимкнений)\n\n"
        else:
            prefix = "\u23f0 <b>Нагадування</b>\n\n"
        body = f"{prefix}{escape(r.get('text') or '')}"

        task_dedup = f"reminder:{rid}:{due.isoformat(timespec='seconds')}"
        if not claim_send_slot(task_dedup, window_sec=60):
            logger.info(
                "Нагадування: пропуск дубля відправки (дедуп) task_id=%s",
                task_dedup,
            )
            return

        if r.get("alarm"):
            import secrets

            prev_tok = r.get("alarm_cycle_token")
            if prev_tok and _scheduler:
                try:
                    _scheduler.remove_job(alarm_job_id(str(prev_tok)))
                except Exception:
                    pass
                _alarm_sessions.pop(str(prev_tok), None)
            token = secrets.token_hex(4)
            r["alarm_cycle_token"] = token
            r["alarm_confirmed"] = False
            await asyncio.to_thread(store.save_reminders, reminders, user_id)
            _alarm_sessions[token] = {
                "reminder_id": rid,
                "chat_id": chat_id,
                "text": r.get("text") or "",
                "user_id": user_id,
            }
            kb = InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(
                            text="\u2705 Виконано", callback_data=f"rm:ok:{token}"
                        )
                    ]
                ]
            )
            logger.info(
                "Надсилаю нагадування (будильник) task_id=%s token=%s chat_id=%s",
                task_dedup,
                token,
                chat_id,
            )
            try:
                await bot.send_message(
                    chat_id, body, parse_mode="HTML", reply_markup=kb
                )
                logger.info(
                    "Нагадування (будильник) %s надіслано успішно (chat_id=%s user_id=%s)",
                    rid,
                    chat_id,
                    user_id,
                )
            except Exception as e:
                logger.warning("Нагадування %s не надіслано: %s", rid, e)
                r.pop("alarm_cycle_token", None)
                r.pop("alarm_confirmed", None)
                await asyncio.to_thread(store.save_reminders, reminders, user_id)
                _alarm_sessions.pop(token, None)
                return
            if _scheduler:
                _scheduler.add_job(
                    _alarm_repeat,
                    "interval",
                    minutes=5,
                    args=[token],
                    id=alarm_job_id(token),
                    replace_existing=True,
                    next_run_time=now + timedelta(minutes=5),
                )
        else:
            logger.info(
                "Надсилаю нагадування task_id=%s chat_id=%s",
                task_dedup,
                chat_id,
            )
            try:
                await bot.send_message(chat_id, body, parse_mode="HTML")
                logger.info(
                    "Нагадування %s надіслано успішно (chat_id=%s user_id=%s alarm=0)",
                    rid,
                    chat_id,
                    user_id,
                )
            except Exception as e:
                logger.warning("Нагадування %s не надіслано: %s", rid, e)
                return

        r["last_fired_at"] = due.isoformat(timespec="seconds")
        if r.get("kind") == "once":
            r["done"] = True
            remove_reminder_job(rid, user_id)
        await asyncio.to_thread(store.save_reminders, reminders, user_id)


async def run_startup_catchup(user_id: int | None = None) -> None:
    reminders = await asyncio.to_thread(store.load_reminders, user_id)
    now = datetime.now(KYIV_TZ)
    for r in list(reminders):
        rid = r.get("id")
        if not rid:
            continue
        if should_catchup(r, now):
            await fire_reminder(str(rid), catchup=True, user_id=user_id)


def ack_alarm_session(token: str) -> None:
    sess = _alarm_sessions.pop(token, None)
    owner = sess.get("user_id") if sess else None
    rid = sess.get("reminder_id") if sess else None
    reminders: list[dict[str, Any]] | None = None
    row: dict[str, Any] | None = None

    if rid is None:
        hit = store.find_reminder_and_owner_by_alarm_token(token)
        if hit:
            reminders, row, owner = hit
            rid = row.get("id")
    else:
        reminders = store.load_reminders(owner)
        row = store.find_by_id(reminders, str(rid))

    if reminders is not None and row is not None:
        row["alarm_confirmed"] = True
        row.pop("alarm_cycle_token", None)
        store.save_reminders(reminders, owner)
        logger.info(
            "Будильник підтверджено: запис у reminders.json id=%s alarm_confirmed=true",
            rid,
        )

    if _scheduler:
        try:
            _scheduler.remove_job(alarm_job_id(token))
        except Exception:
            pass


def append_and_schedule(
    reminder: dict[str, Any],
    user_id: int | None = None,
    *,
    notify_chat_id: int | None = None,
) -> None:
    if notify_chat_id is not None:
        reminder["notify_chat_id"] = int(notify_chat_id)
    reminders = store.load_reminders(user_id)
    reminders.append(reminder)
    store.save_reminders(reminders, user_id)
    add_reminder_job(reminder, user_id)


def delete_reminder_and_unschedule(rid: str, user_id: int | None = None) -> bool:
    remove_reminder_job(rid, user_id)
    reminders = store.load_reminders(user_id)
    ok = store.delete_by_id(reminders, rid)
    if ok:
        store.save_reminders(reminders, user_id)
    return ok


async def init_reminders(bot: Bot) -> None:
    global _bot, _scheduler
    _bot = bot
    store.ensure_reminders_dir(None)
    store.ensure_reminders_dir(USER2_ID)
    loop = asyncio.get_running_loop()
    _scheduler = AsyncIOScheduler(event_loop=loop, timezone=KYIV_TZ)
    # Catch-up до start(): інакше cron/date job і run_startup_catchup можуть ледь не
    # одночасно викликати fire_reminder для того ж due (дубль повідомлення).
    try:
        await run_startup_catchup(None)
        await run_startup_catchup(USER2_ID)
    except Exception:
        logger.exception("Catch-up нагадувань при старті не вдався")
    reschedule_every_user_from_disk()
    _scheduler.start()


async def shutdown_reminders() -> None:
    global _scheduler, _bot, _alarm_sessions
    if _scheduler:
        _scheduler.shutdown(wait=False)
        _scheduler = None
    _alarm_sessions.clear()
    _bot = None
