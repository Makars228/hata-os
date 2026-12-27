# -*- coding: utf-8 -*-
import asyncio
import logging
import re

from aiogram import F
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.filters import StateFilter
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    ReplyKeyboardRemove,
)

from bot_app.dispatcher import dp
from bot_app.keyboards import main_menu_kb
from system.weather_core import (
    get_weather_message,
    get_weather_notify_settings,
    load_weather_city_settings,
    reverse_geocode_weather_location,
    save_weather_city_settings,
    search_weather_cities,
    set_weather_notify_enabled,
    set_weather_notify_time,
)

logger = logging.getLogger(__name__)


class WeatherStates(StatesGroup):
    waiting_notify_time = State()
    waiting_for_city_name = State()


def weather_menu_kb() -> InlineKeyboardMarkup:
    st = get_weather_notify_settings()
    state_line = (
        f"🔔 ON {int(st['hour']):02d}:{int(st['minute']):02d}"
        if st.get("enabled")
        else "🔕 OFF"
    )
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Зараз", callback_data="wx:now"),
                InlineKeyboardButton(text="На сьогодні", callback_data="wx:today"),
                InlineKeyboardButton(text="На завтра", callback_data="wx:tomorrow"),
            ],
            [
                InlineKeyboardButton(text="🔔 Вкл", callback_data="wx:notif:on"),
                InlineKeyboardButton(text="🔕 Викл", callback_data="wx:notif:off"),
                InlineKeyboardButton(text="🕗 Час", callback_data="wx:notif:time"),
            ],
            [InlineKeyboardButton(text="🔍 Пошук міста", callback_data="wx:city:search")],
            [InlineKeyboardButton(text=state_line, callback_data="wx:notif:status")],
        ]
    )


@dp.message(Command("weather"))
@dp.message(F.text == "\U0001f324 Погода")
async def weather_open(message: Message, state: FSMContext):
    await state.set_state(None)
    city = load_weather_city_settings()
    await message.answer(
        f"🌤 Погода для {city['name']} — обери режим:",
        reply_markup=weather_menu_kb(),
    )


@dp.callback_query(F.data.startswith("wx:"))
async def weather_callback(query: CallbackQuery, state: FSMContext):
    action = query.data.split(":", 1)[1] if ":" in query.data else "now"
    logger.info("weather_callback action=%s user_id=%s", action, query.from_user.id if query.from_user else None)
    if action in {"now", "today", "tomorrow"}:
        await query.answer()
        try:
            text = await asyncio.to_thread(get_weather_message, action)
        except Exception as e:
            logger.exception("weather get message failed: action=%s error=%s", action, e)
            text = f"🌧 Не вдалося отримати погоду: {e}"
        await query.message.answer(
            text,
            reply_markup=main_menu_kb(query.from_user.id if query.from_user else None),
        )
        return

    if action == "notif:on":
        st = set_weather_notify_enabled(True)
        await state.set_state(None)
        await query.answer("Увімкнено ✅")
        await query.message.answer(
            f"🔔 Сповіщення увімкнено на {int(st['hour']):02d}:{int(st['minute']):02d}",
            reply_markup=weather_menu_kb(),
        )
        return

    if action == "notif:off":
        set_weather_notify_enabled(False)
        await state.set_state(None)
        await query.answer("Вимкнено ✅")
        await query.message.answer("🔕 Сповіщення погоди вимкнено.", reply_markup=weather_menu_kb())
        return

    if action == "notif:time":
        await state.set_state(WeatherStates.waiting_notify_time)
        st = get_weather_notify_settings()
        await query.answer()
        await query.message.answer(
            "🕗 Надішли час сповіщення у форматі `HH:MM`.\n"
            f"Зараз: {int(st['hour']):02d}:{int(st['minute']):02d}",
            parse_mode="Markdown",
            reply_markup=weather_menu_kb(),
        )
        return

    if action == "notif:status":
        st = get_weather_notify_settings()
        status = "увімкнено" if st.get("enabled") else "вимкнено"
        city = load_weather_city_settings()
        await query.answer()
        await query.message.answer(
            f"ℹ️ Сповіщення {status}. Час: {int(st['hour']):02d}:{int(st['minute']):02d}\n"
            f"📍 Поточне місто: {city['name']}",
            reply_markup=weather_menu_kb(),
        )
        return

    if action == "city:search":
        await state.set_state(WeatherStates.waiting_for_city_name)
        await query.answer()
        await query.message.answer(
            "Введіть назву міста для пошуку або надішліть локацію/координати через меню вкладень (скріпку) 📍",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text="❌ Скасувати", callback_data="wx:city:cancel")]
                ]
            ),
        )
        return

    if action == "city:cancel":
        await state.clear()
        await query.answer("Скасовано")
        await query.message.answer("Пошук міста скасовано.", reply_markup=weather_menu_kb())
        return

    if action.startswith("city:pick:"):
        pick_raw = action.split(":", 2)[2] if action.count(":") >= 2 else ""
        try:
            pick_idx = int(pick_raw)
        except Exception:
            await query.answer("Некоректний вибір", show_alert=True)
            return
        data = await state.get_data()
        candidates = data.get("weather_city_candidates")
        if not isinstance(candidates, list) or not (0 <= pick_idx < len(candidates)):
            await query.answer("Список застарів. Пошукай місто ще раз.", show_alert=True)
            return
        chosen = candidates[pick_idx]
        try:
            saved = await asyncio.to_thread(
                save_weather_city_settings,
                float(chosen["latitude"]),
                float(chosen["longitude"]),
                str(chosen["name"]),
            )
        except Exception as e:
            logger.exception("weather save city failed: error=%s", e)
            await query.answer("Не вдалося зберегти місто", show_alert=True)
            return
        await state.clear()
        await query.answer("Місто оновлено ✅")
        await query.message.answer("✅ Ок, налаштування міста оновлено.", reply_markup=ReplyKeyboardRemove())
        await query.message.answer(
            f"✅ Місто збережено: {saved['name']}\n"
            f"Координати: {saved['latitude']:.4f}, {saved['longitude']:.4f}",
            reply_markup=weather_menu_kb(),
        )
        return

    await query.answer()


@dp.message(StateFilter(WeatherStates.waiting_notify_time), F.text)
async def weather_set_notify_time(message: Message, state: FSMContext):
    raw = (message.text or "").strip()
    m = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", raw)
    if not m:
        await message.answer("⚠️ Формат часу: HH:MM, приклад: 08:00")
        return
    try:
        hour = int(m.group(1))
        minute = int(m.group(2))
        st = set_weather_notify_time(hour, minute)
        if not st.get("enabled"):
            st = set_weather_notify_enabled(True)
        await state.set_state(None)
        await message.answer(
            f"✅ Час сповіщення оновлено: {int(st['hour']):02d}:{int(st['minute']):02d}",
            reply_markup=weather_menu_kb(),
        )
    except Exception as e:
        logger.exception("weather set notify time failed: text=%r error=%s", raw, e)
        await message.answer("❌ Помилка встановлення часу сповіщення. Дивись лог терміналу.")


@dp.message(StateFilter(WeatherStates.waiting_for_city_name), F.text)
async def weather_search_city(message: Message, state: FSMContext):
    query = (message.text or "").strip()
    if len(query) < 2:
        await message.answer("⚠️ Введи щонайменше 2 символи для пошуку.")
        return
    try:
        cities = await asyncio.to_thread(search_weather_cities, query, count=5)
    except Exception as e:
        logger.exception("weather city search failed: query=%r error=%s", query, e)
        await message.answer("❌ Не вдалося виконати пошук міста. Спробуй ще раз.")
        return
    if not cities:
        await message.answer("Нічого не знайдено. Спробуй іншу назву міста.")
        return
    await state.update_data(weather_city_candidates=cities)
    buttons = [
        [InlineKeyboardButton(text=city["label"], callback_data=f"wx:city:pick:{idx}")]
        for idx, city in enumerate(cities)
    ]
    await message.answer(
        "Оберіть потрібне місто:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
    )


@dp.message(StateFilter(WeatherStates.waiting_for_city_name), F.location)
async def weather_set_city_by_location(message: Message, state: FSMContext):
    if not message.location:
        await message.answer("⚠️ Локацію не отримано. Спробуйте ще раз.")
        return
    lat = float(message.location.latitude)
    lon = float(message.location.longitude)
    place_name = "Моя локація (GPS)"
    try:
        resolved_name = await asyncio.to_thread(reverse_geocode_weather_location, lat, lon)
        if resolved_name:
            place_name = resolved_name
    except Exception as e:
        logger.warning("weather reverse geocode failed: error=%s", e)
    try:
        saved = await asyncio.to_thread(
            save_weather_city_settings,
            lat,
            lon,
            place_name,
        )
    except Exception as e:
        logger.exception("weather save gps location failed: error=%s", e)
        await message.answer("❌ Не вдалося зберегти координати.")
        return
    await state.clear()
    await message.answer(
        "Координати оновлено! Тепер погода показуватиметься для вашого поточного місця.",
        reply_markup=ReplyKeyboardRemove(),
    )
    await message.answer(
        f"📍 Поточне місто: {saved['name']}\n"
        f"Координати: {saved['latitude']:.5f}, {saved['longitude']:.5f}",
        reply_markup=weather_menu_kb(),
    )
