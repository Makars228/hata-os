# -*- coding: utf-8 -*-
import logging
import math
import re
from datetime import datetime
from html import escape

from aiogram import F
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from bot_app.dispatcher import dp
from bot_app.keyboards import main_menu_kb
from storage import reminders_store as store
from system import reminders_core

logger = logging.getLogger(__name__)
PAGE_SIZE = 8


class ReminderStates(StatesGroup):
    waiting_text = State()
    choosing_kind = State()
    waiting_daily_hm = State()
    waiting_once_dt = State()
    waiting_monthly = State()
    choosing_weekday = State()
    waiting_weekly_hm = State()
    choosing_alarm = State()
    waiting_search = State()

WEEKDAY_BUTTONS: list[tuple[str, str]] = [
    ("Пн", "mon"),
    ("Вт", "tue"),
    ("Ср", "wed"),
    ("Чт", "thu"),
    ("Пт", "fri"),
    ("Сб", "sat"),
    ("Нд", "sun"),
]


def _rem_main_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="\u2795 Нове", callback_data="rm:new")],
            [InlineKeyboardButton(text="\U0001f4cb Список", callback_data="rm:lr")],
            [InlineKeyboardButton(text="\U0001f50d Пошук", callback_data="rm:find")],
        ]
    )


def _type_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="\U0001f501 \u0429\u043e\u0434\u0435\u043d\u043d\u043e",
                    callback_data="rm:tp:daily",
                )
            ],
            [InlineKeyboardButton(text="\U0001f4c5 Одиничне", callback_data="rm:tp:once")],
            [
                InlineKeyboardButton(
                    text="\U0001f4c6 \u0429\u043e\u043c\u0456\u0441\u044f\u0447\u043d\u043e",
                    callback_data="rm:tp:monthly",
                )
            ],
            [
                InlineKeyboardButton(
                    text="🗓 Щотижневе",
                    callback_data="rm:tp:weekly",
                )
            ],
        ]
    )


def _alarm_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="\u2705 Так", callback_data="rm:al:1"),
                InlineKeyboardButton(text="\u274c Ні", callback_data="rm:al:0"),
            ]
        ]
    )


def _weekday_kb() -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    row: list[InlineKeyboardButton] = []
    for idx, (label, _) in enumerate(WEEKDAY_BUTTONS):
        row.append(
            InlineKeyboardButton(
                text=label,
                callback_data=f"rm:wd:{idx}",
            )
        )
        if len(row) == 4:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([InlineKeyboardButton(text="\u274c Скасувати", callback_data="rm:cx")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _cancel_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="\u274c Скасувати", callback_data="rm:cx")]
        ]
    )


def _delete_confirm_kb(rid: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="\u2705 Так, видалити", callback_data=f"rm:dy:{rid}"
                ),
                InlineKeyboardButton(text="\u274c Ні", callback_data=f"rm:dn:{rid}"),
            ]
        ]
    )


def _list_nav_row(page: int, total_pages: int) -> list[InlineKeyboardButton]:
    row: list[InlineKeyboardButton] = []
    if page > 0:
        row.append(
            InlineKeyboardButton(
                text="\u2b05\ufe0f Назад", callback_data=f"rm:lp:{page - 1}"
            )
        )
    if page < total_pages - 1:
        row.append(
            InlineKeyboardButton(
                text="\u27a1\ufe0f Вперед", callback_data=f"rm:lp:{page + 1}"
            )
        )
    return row


def _build_reminder_list_kb(items: list[dict], page: int) -> InlineKeyboardMarkup:
    total = len(items)
    total_pages = max(1, math.ceil(total / PAGE_SIZE)) if total else 1
    page = max(0, min(page, total_pages - 1))
    start = page * PAGE_SIZE
    chunk = items[start : start + PAGE_SIZE]

    rows: list[list[InlineKeyboardButton]] = []
    for r in chunk:
        rid = str(r.get("id", ""))
        text_prev = (r.get("text") or "").replace("\n", " ")[:36]
        if len(r.get("text") or "") > 36:
            text_prev += "..."
        label = f"\U0001f5d1\ufe0f {text_prev}"
        if len(label) > 60:
            label = label[:57] + "..."
        rows.append(
            [
                InlineKeyboardButton(
                    text=label,
                    callback_data=f"rm:dq:{rid}",
                )
            ]
        )

    nav = _list_nav_row(page, total_pages)
    if nav:
        rows.append(nav)

    rows.append(
        [
            InlineKeyboardButton(
                text="\U0001f519 У меню нагадувань", callback_data="rm:hm"
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _list_caption(items: list[dict], page: int, title: str) -> str:
    total = len(items)
    safe_title = escape(title or "")
    if total == 0:
        return f"{safe_title}\n\nАктивних нагадувань немає."
    total_pages = max(1, math.ceil(total / PAGE_SIZE))
    page = max(0, min(page, total_pages - 1))
    start = page * PAGE_SIZE
    chunk = items[start : start + PAGE_SIZE]
    lines = [safe_title, "", f"Сторінка {page + 1} / {total_pages}", ""]
    for local_i, r in enumerate(chunk):
        summ = escape(store.summary_line(r))
        alarm = "\U0001f514 " if r.get("alarm") else ""
        t = escape((r.get("text") or "").replace("\n", " ")[:70])
        lines.append(f"{start + local_i + 1}. {alarm}{t}\n   ({summ})")
    return "\n".join(lines)


def _parse_daily_hm(s: str) -> tuple[int, int]:
    m = re.match(r"^\s*(\d{1,2}):(\d{2})\s*$", s.strip())
    if not m:
        raise ValueError("Формат: 09:00")
    h, mi = int(m.group(1)), int(m.group(2))
    if not (0 <= h <= 23 and 0 <= mi <= 59):
        raise ValueError("Некоректний час")
    return h, mi


def _parse_once_dt(s: str) -> datetime:
    m = re.match(
        r"^\s*(\d{1,2})\.(\d{1,2})(?:\.(\d{4}))?\s+(\d{1,2}):(\d{2})\s*$",
        s.strip(),
    )
    if not m:
        raise ValueError("Формат: 20.04 14:00 або 20.04.2026 14:00")
    d, mo, y, hh, mimi = (
        int(m.group(1)),
        int(m.group(2)),
        m.group(3),
        int(m.group(4)),
        int(m.group(5)),
    )
    year = int(y) if y else datetime.now().year
    if not (1 <= mo <= 12 and 1 <= d <= 31 and 0 <= hh <= 23 and 0 <= mimi <= 59):
        raise ValueError("Некоректна дата або час")
    try:
        cand = datetime(year, mo, d, hh, mimi)
    except ValueError as e:
        raise ValueError("Некоректна дата календаря") from e
    now = datetime.now()
    if y:
        if cand < now:
            raise ValueError("Ця дата вже минула — обери майбутню")
        return cand
    while cand < now:
        cand = cand.replace(year=cand.year + 1)
    return cand


def _parse_monthly(s: str) -> tuple[int, int, int]:
    m = re.match(r"^\s*(\d{1,2})\s+(\d{1,2}):(\d{2})\s*$", s.strip())
    if not m:
        raise ValueError("Формат: 20 09:00 (число місяця і час)")
    dom, hh, mimi = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if not (1 <= dom <= 31 and 0 <= hh <= 23 and 0 <= mimi <= 59):
        raise ValueError("Некоректні значення")
    return dom, hh, mimi


async def _render_reminder_list(
    target: Message, state: FSMContext, page: int, title: str
) -> None:
    data = await state.get_data()
    items: list[dict] = data.get("rm_list_items") or []
    kb = _build_reminder_list_kb(items, page)
    text = _list_caption(items, page, title)
    try:
        await target.edit_text(text, reply_markup=kb, parse_mode="HTML")
    except Exception as e:
        logger.warning("reminders list edit_text failed: %s", e)
        try:
            await target.answer(text, reply_markup=kb, parse_mode="HTML")
        except Exception as e2:
            logger.warning("reminders list answer failed: %s", e2)


@dp.message(F.text == "\u23f0 Нагадування")
async def reminders_entry(message: Message, state: FSMContext):
    await state.clear()
    await message.answer(
        "\u23f0 <b>Smart Reminders</b>\nОбери дію:",
        parse_mode="HTML",
        reply_markup=_rem_main_kb(),
    )


@dp.callback_query(F.data == "rm:hm")
async def reminders_home_cq(query: CallbackQuery, state: FSMContext):
    await state.clear()
    await query.answer()
    try:
        await query.message.edit_text(
            "\u23f0 <b>Smart Reminders</b>\nОбери дію:",
            parse_mode="HTML",
            reply_markup=_rem_main_kb(),
        )
    except Exception:
        await query.message.answer(
            "\u23f0 <b>Smart Reminders</b>\nОбери дію:",
            parse_mode="HTML",
            reply_markup=_rem_main_kb(),
        )


@dp.callback_query(F.data == "rm:new")
async def reminders_new(query: CallbackQuery, state: FSMContext):
    await state.set_state(ReminderStates.waiting_text)
    await query.answer()
    await query.message.answer(
        "\u2795 Надішли <b>текст нагадування</b> одним повідомленням.",
        parse_mode="HTML",
        reply_markup=_cancel_kb(),
    )


@dp.callback_query(F.data == "rm:find")
async def reminders_find(query: CallbackQuery, state: FSMContext):
    await state.set_state(ReminderStates.waiting_search)
    await query.answer()
    await query.message.answer(
        "\U0001f50d Надішли слово або фрагмент дати — пошук у тексті нагадувань.",
        reply_markup=_cancel_kb(),
    )


@dp.callback_query(F.data == "rm:lr")
async def reminders_list_reload(query: CallbackQuery, state: FSMContext):
    await query.answer()
    uid = query.from_user.id if query.from_user else None
    all_r = store.load_reminders(uid)
    items = store.active_reminders(all_r)
    await state.update_data(rm_list_items=items, rm_list_mode="all", last_search_q="")
    await _render_reminder_list(
        query.message, state, 0, "\U0001f4cb Активні нагадування"
    )


@dp.callback_query(F.data.startswith("rm:lp:"))
async def reminders_list_page(query: CallbackQuery, state: FSMContext):
    uid = query.from_user.id if query.from_user else None
    page = int(query.data.split(":")[2])
    await query.answer()
    data = await state.get_data()
    mode = data.get("rm_list_mode", "all")
    title = (
        f"\U0001f50d Пошук: «{data.get('last_search_q', '')}»"
        if mode == "search"
        else "\U0001f4cb Активні нагадування"
    )
    if not data.get("rm_list_items"):
        all_r = store.load_reminders(uid)
        await state.update_data(rm_list_items=store.active_reminders(all_r))
    await _render_reminder_list(query.message, state, page, title)


@dp.callback_query(F.data.startswith("rm:dq:"))
async def reminders_delete_ask(query: CallbackQuery, state: FSMContext):
    rid = query.data.split(":", 2)[2]
    await query.answer()
    uid = query.from_user.id if query.from_user else None
    r = store.find_by_id(store.load_reminders(uid), rid)
    if not r:
        await query.message.answer(
            "\u274c Нагадування вже видалено.", reply_markup=_rem_main_kb()
        )
        return
    preview = escape((r.get("text") or "")[:500])
    try:
        await query.message.edit_text(
            f"\U0001f5d1\ufe0f Видалити нагадування?\n\n{preview}",
            parse_mode="HTML",
            reply_markup=_delete_confirm_kb(rid),
        )
    except Exception:
        await query.message.answer(
            f"\U0001f5d1\ufe0f Видалити нагадування?\n\n{preview}",
            parse_mode="HTML",
            reply_markup=_delete_confirm_kb(rid),
        )


@dp.callback_query(F.data.startswith("rm:dn:"))
async def reminders_delete_no(query: CallbackQuery, state: FSMContext):
    rid = query.data.split(":", 2)[2]
    await query.answer()
    uid = query.from_user.id if query.from_user else None
    all_r = store.load_reminders(uid)
    items = store.active_reminders(all_r)
    await state.update_data(rm_list_items=items, rm_list_mode="all")
    await _render_reminder_list(
        query.message, state, 0, "\U0001f4cb Активні нагадування"
    )


@dp.callback_query(F.data.startswith("rm:dy:"))
async def reminders_delete_yes(query: CallbackQuery, state: FSMContext):
    rid = query.data.split(":", 2)[2]
    await query.answer()
    uid = query.from_user.id if query.from_user else None
    ok = reminders_core.delete_reminder_and_unschedule(rid, uid)
    if not ok:
        await query.message.answer(
            "\u274c Не знайдено.", reply_markup=_rem_main_kb()
        )
        return
    all_r = store.load_reminders(uid)
    items = store.active_reminders(all_r)
    await state.update_data(rm_list_items=items, rm_list_mode="all")
    await _render_reminder_list(
        query.message, state, 0, "\U0001f4cb Активні нагадування"
    )


@dp.callback_query(F.data == "rm:cx")
async def reminders_cancel_fsm(query: CallbackQuery, state: FSMContext):
    await state.clear()
    await query.answer("Скасовано")
    try:
        await query.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    await query.message.answer(
        "\u23f0 Нагадування — обери дію:", reply_markup=_rem_main_kb()
    )


@dp.callback_query(F.data.startswith("rm:ok:"))
async def reminders_alarm_done(query: CallbackQuery):
    token = query.data.split(":", 2)[2]
    reminders_core.ack_alarm_session(token)
    await query.answer("\u2705 Зафіксовано", show_alert=False)
    try:
        await query.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass


@dp.message(StateFilter(ReminderStates.waiting_text), F.text)
async def reminders_got_text(message: Message, state: FSMContext):
    await state.update_data(rm_text=message.text.strip())
    await state.set_state(ReminderStates.choosing_kind)
    await message.answer(
        "Обери <b>тип</b> нагадування:",
        parse_mode="HTML",
        reply_markup=_type_kb(),
    )


@dp.callback_query(
    StateFilter(ReminderStates.choosing_kind), F.data.startswith("rm:tp:")
)
async def reminders_pick_kind(query: CallbackQuery, state: FSMContext):
    kind = query.data.split(":")[2]
    await query.answer()
    if kind == "daily":
        await state.set_state(ReminderStates.waiting_daily_hm)
        await query.message.answer(
            "\U0001f501 Надішли час <b>щоденно</b> у форматі <code>09:00</code>",
            parse_mode="HTML",
            reply_markup=_cancel_kb(),
        )
    elif kind == "once":
        await state.set_state(ReminderStates.waiting_once_dt)
        await query.message.answer(
            "\U0001f4c5 Надішли <b>дату й час</b>, наприклад:\n"
            "<code>20.04 14:00</code> або <code>20.04.2026 14:00</code>",
            parse_mode="HTML",
            reply_markup=_cancel_kb(),
        )
    elif kind == "monthly":
        await state.set_state(ReminderStates.waiting_monthly)
        await query.message.answer(
            "\U0001f4c6 Надішли <b>число місяця</b> і <b>час</b>:\n"
            "<code>20 09:00</code> — кожного 20-го о 09:00",
            parse_mode="HTML",
            reply_markup=_cancel_kb(),
        )
    elif kind == "weekly":
        await state.set_state(ReminderStates.choosing_weekday)
        await query.message.answer(
            "🗓 Обери <b>день тижня</b> для щотижневого нагадування:",
            parse_mode="HTML",
            reply_markup=_weekday_kb(),
        )


@dp.callback_query(
    StateFilter(ReminderStates.choosing_weekday), F.data.startswith("rm:wd:")
)
async def reminders_pick_weekday(query: CallbackQuery, state: FSMContext):
    await query.answer()
    try:
        idx = int(query.data.split(":")[2])
        _, aps_weekday = WEEKDAY_BUTTONS[idx]
    except (ValueError, IndexError):
        await query.message.answer(
            "❌ Не вдалося розпізнати день тижня. Спробуй ще раз.",
            reply_markup=_weekday_kb(),
        )
        return
    await state.update_data(rm_weekday=aps_weekday)
    await state.set_state(ReminderStates.waiting_weekly_hm)
    await query.message.answer(
        "🕒 Надішли <b>час</b> для щотижневого нагадування у форматі <code>09:00</code>",
        parse_mode="HTML",
        reply_markup=_cancel_kb(),
    )


@dp.message(StateFilter(ReminderStates.waiting_daily_hm), F.text)
async def reminders_got_daily(message: Message, state: FSMContext):
    try:
        h, m = _parse_daily_hm(message.text)
    except ValueError as e:
        await message.answer(str(e), reply_markup=_cancel_kb())
        return
    await state.update_data(rm_hour=h, rm_minute=m)
    await state.set_state(ReminderStates.choosing_alarm)
    await message.answer(
        "\U0001f514 Увімкнути режим <b>Будильника</b>?\n"
        "(повтор кожні 5 хв з кнопкою «Виконано»)",
        parse_mode="HTML",
        reply_markup=_alarm_kb(),
    )


@dp.message(StateFilter(ReminderStates.waiting_once_dt), F.text)
async def reminders_got_once(message: Message, state: FSMContext):
    try:
        dt = _parse_once_dt(message.text)
    except ValueError as e:
        await message.answer(str(e), reply_markup=_cancel_kb())
        return
    await state.update_data(rm_fire_at=dt.isoformat(timespec="seconds"))
    await state.set_state(ReminderStates.choosing_alarm)
    await message.answer(
        "\U0001f514 Увімкнути режим <b>Будильника</b>?\n"
        "(повтор кожні 5 хв з кнопкою «Виконано»)",
        parse_mode="HTML",
        reply_markup=_alarm_kb(),
    )


@dp.message(StateFilter(ReminderStates.waiting_monthly), F.text)
async def reminders_got_monthly(message: Message, state: FSMContext):
    try:
        dom, h, m = _parse_monthly(message.text)
    except ValueError as e:
        await message.answer(str(e), reply_markup=_cancel_kb())
        return
    await state.update_data(rm_day=dom, rm_hour=h, rm_minute=m)
    await state.set_state(ReminderStates.choosing_alarm)
    await message.answer(
        "\U0001f514 Увімкнути режим <b>Будильника</b>?\n"
        "(повтор кожні 5 хв з кнопкою «Виконано»)",
        parse_mode="HTML",
        reply_markup=_alarm_kb(),
    )


@dp.message(StateFilter(ReminderStates.waiting_weekly_hm), F.text)
async def reminders_got_weekly(message: Message, state: FSMContext):
    try:
        h, m = _parse_daily_hm(message.text)
    except ValueError as e:
        await message.answer(str(e), reply_markup=_cancel_kb())
        return
    data = await state.get_data()
    weekday = data.get("rm_weekday")
    if weekday not in {item[1] for item in WEEKDAY_BUTTONS}:
        await state.set_state(ReminderStates.choosing_weekday)
        await message.answer(
            "❌ Спочатку обери день тижня.",
            reply_markup=_weekday_kb(),
        )
        return
    await state.update_data(rm_hour=h, rm_minute=m)
    await state.set_state(ReminderStates.choosing_alarm)
    await message.answer(
        "\U0001f514 Увімкнути режим <b>Будильника</b>?\n"
        "(повтор кожні 5 хв з кнопкою «Виконано»)",
        parse_mode="HTML",
        reply_markup=_alarm_kb(),
    )


@dp.callback_query(
    StateFilter(ReminderStates.choosing_alarm), F.data.startswith("rm:al:")
)
async def reminders_save(query: CallbackQuery, state: FSMContext):
    try:
        uid = query.from_user.id if query.from_user else None
        alarm = query.data == "rm:al:1"
        data = await state.get_data()
        text = (data.get("rm_text") or "").strip()
        if not text:
            await query.answer("Помилка стану", show_alert=True)
            logger.error("reminders_save empty text; state=%s", data)
            return
        base: dict = {
            "id": store.new_reminder_id(),
            "text": text,
            "alarm": alarm,
            "enabled": True,
            "last_fired_at": None,
            "created_at": store.created_ts(),
        }

        if "rm_fire_at" in data:
            base["kind"] = "once"
            base["fire_at"] = data["rm_fire_at"]
            base["done"] = False
        elif "rm_day" in data:
            base["kind"] = "monthly"
            base["day"] = int(data["rm_day"])
            base["hour"] = int(data["rm_hour"])
            base["minute"] = int(data["rm_minute"])
        elif "rm_weekday" in data:
            base["kind"] = "weekly"
            base["weekday"] = str(data["rm_weekday"])
            base["hour"] = int(data["rm_hour"])
            base["minute"] = int(data["rm_minute"])
        else:
            base["kind"] = "daily"
            base["hour"] = int(data["rm_hour"])
            base["minute"] = int(data["rm_minute"])

        await state.clear()
        await query.answer()
        try:
            await query.message.edit_reply_markup(reply_markup=None)
        except Exception:
            pass

        ncid = query.message.chat.id if query.message and query.message.chat else None
        reminders_core.append_and_schedule(base, uid, notify_chat_id=ncid)
        summ = store.summary_line(base)
        await query.message.answer(
            f"\u2705 Нагадування збережено.\n({summ})",
            reply_markup=main_menu_kb(uid),
        )
    except Exception as e:
        logger.exception("reminders_save failed: user_id=%s error=%s", query.from_user.id if query.from_user else None, e)
        await query.message.answer("❌ Не вдалося зберегти нагадування. Дивись лог терміналу.")


@dp.message(StateFilter(ReminderStates.waiting_search), F.text)
async def reminders_run_search(message: Message, state: FSMContext):
    q = (message.text or "").strip()
    if not q:
        await message.answer("Надішли непорожній запит.", reply_markup=_cancel_kb())
        return
    uid = message.from_user.id if message.from_user else None
    all_r = store.load_reminders(uid)
    found = store.search_reminders(all_r, q)
    await state.clear()
    await state.update_data(
        rm_list_items=found, rm_list_mode="search", last_search_q=q
    )
    kb = _build_reminder_list_kb(found, 0)
    cap = _list_caption(found, 0, f"\U0001f50d Пошук: «{q}»")
    await message.answer(cap, reply_markup=kb, parse_mode="HTML")
