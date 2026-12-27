# -*- coding: utf-8 -*-
"""🚗 Авто: пробіг, ТО (масло) за км, щоденник заправок (скрін ОККО або текст).

Окремий розділ, не пов'язаний з журналами витрат. Лише для ADMIN_ID.
Реєструється ДО handlers_media, щоб фото у стані «заправка» не забирав медіа-обробник.
"""
from __future__ import annotations

import asyncio
import logging
import tempfile
from datetime import date
from pathlib import Path

from aiogram import Bot, F
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot_app.dispatcher import dp
from config import ADMIN_ID
from storage import car
from system import car_ocr

logger = logging.getLogger(__name__)

CAR_BTN = "🚗 Авто"
_MONTHS = ["січень", "лютий", "березень", "квітень", "травень", "червень",
           "липень", "серпень", "вересень", "жовтень", "листопад", "грудень"]


class CarStates(StatesGroup):
    waiting_km = State()
    waiting_fuel = State()
    waiting_service_km = State()


def _is_admin_uid(uid: int | None) -> bool:
    return uid is not None and uid == ADMIN_ID


# ---------------------------------------------------------------- keyboards

def _service_btn_text(item: dict) -> str:
    name = str(item["name"])
    if name.lower().startswith("масло"):
        return "🛢 Замінив масло"
    return f"🔧 Зроблено: {name}"


def car_menu_kb() -> InlineKeyboardMarkup:
    rows = [[
        InlineKeyboardButton(text="📍 Вписати пробіг", callback_data="car:km"),
        InlineKeyboardButton(text="⛽ Заправка", callback_data="car:fuel"),
    ]]
    svc = [InlineKeyboardButton(text=_service_btn_text(it), callback_data=f"car:svc:{it['id']}")
           for it in car.service_status()]
    svc.append(InlineKeyboardButton(text="📋 Історія", callback_data="car:hist"))
    for i in range(0, len(svc), 2):
        rows.append(svc[i:i + 2])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _cancel_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="❌ Скасувати", callback_data="car:cancel")]])


def _fuel_confirm_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="✅ Записати", callback_data="car:fuelok"),
            InlineKeyboardButton(text="✏️ Виправити", callback_data="car:fueledit"),
        ],
        [InlineKeyboardButton(text="❌ Скасувати", callback_data="car:cancel")],
    ])


# ---------------------------------------------------------------- texts

def car_summary_text() -> str:
    lines = ["🚗 <b>Авто</b>"]
    last = car.last_mileage()
    if last:
        lines.append(f"Пробіг: <b>{car.fmt_km(last['km'])}</b> ({car.fmt_date(last['created_at'])})")
    else:
        lines.append("Пробіг ще не вписано.")
    lines.append("")
    lines.extend(car.service_lines())
    today = date.today()
    st = car.fuel_month_stats(today.year, today.month)
    lines.append("")
    if st["count"]:
        lines.append(
            f"⛽ {_MONTHS[today.month - 1].capitalize()}: {st['count']} заправ. · "
            f"{st['liters']:.2f} л · {car.fmt_money(st['amount'])} грн"
        )
    else:
        lines.append(f"⛽ {_MONTHS[today.month - 1].capitalize()}: заправок ще немає")
    return "\n".join(lines)


def _fuel_preview(d: dict) -> str:
    ppl = d["amount"] / d["liters"] if d.get("liters") else 0
    return (
        f"📅 {car.fmt_date(d['date'])}\n"
        f"⛽ {d['liters']:.2f} л\n"
        f"💰 {car.fmt_money(d['amount'])} грн\n"
        f"🛢 {d['fuel_type']}\n"
        f"({ppl:.2f} грн/л)"
    )


_FUEL_HELP = (
    "Надішли <b>скрін з додатку ОККО</b> (Деталі транзакції)\n"
    "або напиши текстом: <code>літри сума [пальне]</code>\n"
    "Напр.: <code>42.00 2520.00</code> (за замовчуванням А-95)\n"
    "<code>04.12 42.00 2520.00 дп</code> — з датою"
)


async def _save_mileage_and_reply(target: Message, km: int, source: str = "manual") -> None:
    car.add_mileage(km, source=source)
    car.kv_set("prompt_pending", None)
    text = f"✅ Пробіг записано: <b>{car.fmt_km(km)}</b>\n\n" + "\n".join(car.service_lines())
    await target.answer(text, parse_mode="HTML", reply_markup=car_menu_kb())


async def _handle_km_input(message: Message, state: FSMContext) -> None:
    km = car_ocr.parse_km(message.text or "")
    if km is None:
        await message.answer("Надішли лише число, напр. <code>125000</code>", parse_mode="HTML", reply_markup=_cancel_kb())
        return
    await state.set_state(None)
    warn = car.check_mileage(km)
    if warn:
        kb = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="✅ Так, записати", callback_data=f"car:kmok:{km}"),
            InlineKeyboardButton(text="✏️ Ні, ввести знову", callback_data="car:km"),
        ]])
        await message.answer(f"⚠️ {warn}\nЗаписати <b>{car.fmt_km(km)}</b>?", parse_mode="HTML", reply_markup=kb)
        return
    await _save_mileage_and_reply(message, km)


# ---------------------------------------------------------------- entry

@dp.message(Command("car"))
@dp.message(F.text == CAR_BTN)
async def car_open(message: Message, state: FSMContext):
    if not _is_admin_uid(message.from_user.id if message.from_user else None):
        return
    await state.set_state(None)
    await message.answer(car_summary_text(), parse_mode="HTML", reply_markup=car_menu_kb())


@dp.callback_query(F.data.startswith("car:"))
async def car_callback(query: CallbackQuery, state: FSMContext):
    if not _is_admin_uid(query.from_user.id if query.from_user else None):
        await query.answer("Немає доступу", show_alert=True)
        return
    parts = (query.data or "").split(":")
    action = parts[1] if len(parts) > 1 else ""
    msg = query.message

    if action == "cancel":
        await state.clear()
        await query.answer("Скасовано")
        await msg.answer(car_summary_text(), parse_mode="HTML", reply_markup=car_menu_kb())
        return

    if action == "menu":
        await state.set_state(None)
        await query.answer()
        await msg.answer(car_summary_text(), parse_mode="HTML", reply_markup=car_menu_kb())
        return

    if action == "km":
        await state.set_state(CarStates.waiting_km)
        await query.answer()
        last = car.last_mileage()
        hint = f"\nОстанній: {car.fmt_km(last['km'])} ({car.fmt_date(last['created_at'])})" if last else ""
        await msg.answer(f"📍 Напиши поточний пробіг (число).{hint}", reply_markup=_cancel_kb())
        return

    if action == "kmok" and len(parts) == 3:
        await query.answer()
        await state.set_state(None)
        await _save_mileage_and_reply(msg, int(parts[2]))
        return

    if action == "later":
        car.kv_set("prompt_pending", None)
        await state.set_state(None)
        await query.answer("Ок")
        tomorrow_sat = date.today().weekday() == 4
        await msg.answer("⏰ Добре, нагадаю завтра о 12:00." if tomorrow_sat
                         else "⏰ Добре. Можна вписати будь-коли через 🚗 Авто.")
        return

    if action == "fuel":
        await state.set_state(CarStates.waiting_fuel)
        await state.update_data(car_fuel=None)
        await query.answer()
        await msg.answer("⛽ " + _FUEL_HELP, parse_mode="HTML", reply_markup=_cancel_kb())
        return

    if action == "fuelok":
        data = await state.get_data()
        d = data.get("car_fuel")
        if not d:
            await query.answer("Немає даних для запису", show_alert=True)
            return
        try:
            car.add_fuel(d["date"], d["liters"], d["amount"], d["fuel_type"],
                         receipt_no=d.get("receipt_no"), source=d.get("source", "manual"))
        except car.DuplicateReceipt:
            await state.clear()
            await query.answer()
            await msg.answer("ℹ️ Цей чек уже записано раніше.", reply_markup=car_menu_kb())
            return
        except ValueError as exc:
            await query.answer(str(exc), show_alert=True)
            return
        await state.clear()
        await query.answer("Записано ✅")
        await msg.answer("✅ Заправку записано:\n" + car.fuel_line({**d, "price_per_liter": d["amount"] / d["liters"]}),
                         reply_markup=car_menu_kb())
        return

    if action == "fueledit":
        await state.set_state(CarStates.waiting_fuel)
        await query.answer()
        await msg.answer(
            "✏️ Напиши правильно: <code>ДД.ММ літри сума [пальне]</code>\n"
            "Напр.: <code>04.12 42.00 2520.00 95</code>",
            parse_mode="HTML", reply_markup=_cancel_kb(),
        )
        return

    if action == "svc" and len(parts) == 3:
        item = car.get_service_item(int(parts[2]))
        if not item:
            await query.answer("Пункт не знайдено", show_alert=True)
            return
        await state.set_state(CarStates.waiting_service_km)
        await state.update_data(car_svc_id=int(item["id"]))
        await query.answer()
        km_now = car.current_km()
        rows = []
        if km_now is not None:
            rows.append([InlineKeyboardButton(text=f"✅ {car.fmt_km(km_now)} (поточний)",
                                              callback_data=f"car:svcdone:{item['id']}:{km_now}")])
        rows.append([InlineKeyboardButton(text="❌ Скасувати", callback_data="car:cancel")])
        await msg.answer(
            f"🛢 На якому пробігу робив «{item['name']}»?\nНатисни кнопку або впиши число.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        )
        return

    if action == "svcdone" and len(parts) == 4:
        await query.answer()
        await state.clear()
        await _finish_service(msg, int(parts[2]), int(parts[3]))
        return

    if action == "hist":
        await query.answer()
        await msg.answer(_history_text(), parse_mode="HTML", reply_markup=car_menu_kb())
        return

    await query.answer()


async def _finish_service(target: Message, item_id: int, km: int) -> None:
    km_now = car.current_km()
    if km_now is None or km > km_now:
        # Заміна на пробігу більшому за останній — це і є новий поточний пробіг.
        car.add_mileage(km, source="service")
    item = car.mark_service_done(item_id, km)
    if not item:
        await target.answer("❌ Пункт не знайдено.")
        return
    await target.answer(
        f"✅ «{item['name']}» записано: {car.fmt_km(km)}\n"
        f"{item['emoji']} Наступна заміна: <b>{car.fmt_km(item['next_km'])}</b> "
        f"(лишилось {car.fmt_km(item['left_km'])})",
        parse_mode="HTML",
        reply_markup=car_menu_kb(),
    )


def _history_text() -> str:
    out = ["📋 <b>Історія</b>", "", "⛽ <b>Заправки</b> (останні 10):"]
    fuel = car.list_fuel(10)
    out.extend([f"#{f['id']} {car.fuel_line(f)}" for f in fuel] or ["— немає"])
    out += ["", "📍 <b>Пробіг</b> (останні 5):"]
    out.extend([f"{car.fmt_date(m['created_at'])} — {car.fmt_km(m['km'])}" for m in car.list_mileage(5)] or ["— немає"])
    log = car.service_log(5)
    if log:
        out += ["", "🛢 <b>Заміни</b>:"]
        out.extend(f"{car.fmt_date(x['created_at'])} — {x['name']} на {car.fmt_km(x['km'])}" for x in log)
    out += ["", "Редагувати чи видалити записи можна у HataOS → Авто."]
    return "\n".join(out)


# ---------------------------------------------------------------- state inputs

@dp.message(StateFilter(CarStates.waiting_km), F.text)
async def car_km_input(message: Message, state: FSMContext):
    await _handle_km_input(message, state)


@dp.message(StateFilter(CarStates.waiting_service_km), F.text)
async def car_service_km_input(message: Message, state: FSMContext):
    km = car_ocr.parse_km(message.text or "")
    if km is None:
        await message.answer("Надішли лише число пробігу, напр. <code>132000</code>", parse_mode="HTML",
                             reply_markup=_cancel_kb())
        return
    data = await state.get_data()
    item_id = int(data.get("car_svc_id") or 0)
    await state.clear()
    await _finish_service(message, item_id, km)


async def _show_fuel_confirm(message: Message, state: FSMContext, d: dict, title: str) -> None:
    await state.set_state(CarStates.waiting_fuel)
    await state.update_data(car_fuel=d)
    await message.answer(f"{title}\n\n{_fuel_preview(d)}\n\nВірно?", reply_markup=_fuel_confirm_kb())


@dp.message(StateFilter(CarStates.waiting_fuel), F.text)
async def car_fuel_text(message: Message, state: FSMContext):
    d = car_ocr.parse_manual_fuel(message.text or "")
    if not d:
        await message.answer("Не зрозумів 🤔\n" + _FUEL_HELP, parse_mode="HTML", reply_markup=_cancel_kb())
        return
    prev = (await state.get_data()).get("car_fuel") or {}
    if prev.get("receipt_no"):
        d["receipt_no"] = prev["receipt_no"]
        d["source"] = "ocr+edit"
    await _show_fuel_confirm(message, state, d, "⛽ Заправка:")


async def _download_image(message: Message, bot: Bot, dest: Path) -> bool:
    if message.photo:
        file_id = message.photo[-1].file_id
    elif message.document and (message.document.mime_type or "").startswith("image/"):
        file_id = message.document.file_id
    else:
        return False
    try:
        from bot_app.handlers_files import copy_from_resolved_tg_path
        from telegram_api.local_files import get_file_path_fixing_api_bug

        src = await get_file_path_fixing_api_bug(file_id)
        if src:
            ok, _ = await copy_from_resolved_tg_path(src, str(dest))
            if ok and dest.exists():
                return True
    except Exception:
        logger.exception("car: local file path failed")
    try:
        await bot.download(file_id, destination=dest)
        return dest.exists()
    except Exception:
        logger.exception("car: bot.download failed")
        return False


@dp.message(StateFilter(CarStates.waiting_fuel), F.photo | F.document)
async def car_fuel_image(message: Message, state: FSMContext, bot: Bot):
    if not car_ocr.tesseract_available():
        await message.answer(
            "📸 Розпізнавання скрінів ще не встановлене на сервері (Tesseract).\n"
            "Поки впиши текстом: <code>літри сума</code>, напр. <code>42.00 2520.00</code>",
            parse_mode="HTML", reply_markup=_cancel_kb(),
        )
        return
    wait = await message.answer("🔍 Розпізнаю скрін…")
    with tempfile.TemporaryDirectory() as td:
        img = Path(td) / "receipt.jpg"
        if not await _download_image(message, bot, img):
            await wait.edit_text("❌ Не вдалося отримати картинку. Надішли ще раз або впиши текстом.")
            return
        try:
            d = await asyncio.to_thread(car_ocr.recognize_receipt, img)
        except Exception as exc:
            logger.exception("car OCR failed")
            await wait.edit_text(f"❌ Помилка розпізнавання: {exc}\nВпиши текстом: <code>літри сума</code>",
                                 parse_mode="HTML")
            return
    if car.receipt_exists(d.get("receipt_no")):
        await state.clear()
        await wait.edit_text("ℹ️ Цей чек уже записано раніше.")
        return
    missing = [n for k, n in (("liters", "літри"), ("amount", "сума")) if not d.get(k)]
    if missing:
        found = ", ".join(f"{k}: {v}" for k, v in d.items() if v and k != "receipt_no") or "нічого"
        await state.update_data(car_fuel={"receipt_no": d.get("receipt_no")})
        await wait.edit_text(
            f"⚠️ Не вдалося прочитати: {', '.join(missing)}.\nЗнайшов: {found}\n\n"
            "Впиши текстом: <code>ДД.ММ літри сума [пальне]</code>",
            parse_mode="HTML", reply_markup=_cancel_kb(),
        )
        return
    d["date"] = d.get("date") or date.today().isoformat()
    d["fuel_type"] = d.get("fuel_type") or car.DEFAULT_FUEL
    d["source"] = "ocr"
    await wait.delete()
    await _show_fuel_confirm(message, state, d, "📸 Розпізнав зі скріна:")


# ---------------------------------------------------------------- відповідь на п'ятничне нагадування

@dp.message(
    StateFilter(None),
    F.text.regexp(r"^\s*\d[\d\s]{2,9}\s*(?:км)?\s*$"),
    lambda m: bool(m.from_user) and m.from_user.id == ADMIN_ID and car.kv_get("prompt_pending") == "1",
)
async def car_prompt_reply(message: Message, state: FSMContext):
    await _handle_km_input(message, state)
