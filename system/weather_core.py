# -*- coding: utf-8 -*-
from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo
from time import sleep
from typing import Any

import requests
from aiogram import Bot
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from config import ADMIN_ID, WEATHER_CITY_LABEL, WEATHER_LAT, WEATHER_LON
from storage.outbound_send_guard import claim_send_slot
from system import alarm_state

logger = logging.getLogger(__name__)
KYIV_TZ = ZoneInfo("Europe/Kyiv")
WEATHER_SEND_TASK_ID = "weather:daily"

_OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"
_OPEN_METEO_GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"
_SETTINGS_FILE = Path(__file__).resolve().parents[1] / "weather_notify.json"
_CITY_SETTINGS_FILE = Path(__file__).resolve().parents[1] / "data" / "weather_settings.json"
_scheduler: AsyncIOScheduler | None = None
_bot_ref: Bot | None = None
_notify_settings: dict[str, Any] | None = None
_FETCH_RETRIES = 3
_FETCH_BACKOFF_SECONDS = 2.0


@dataclass
class WeatherSlice:
    ts: str
    temp: float
    code: int
    humidity: int
    pressure_hpa: float
    wind_ms: float


def _wind_kmh_to_ms(kmh: float) -> float:
    """Open-Meteo v1 повертає wind_speed_10m у км/год."""
    return float(kmh) / 3.6


def _default_city_settings() -> dict[str, Any]:
    return {
        "name": WEATHER_CITY_LABEL,
        "latitude": float(WEATHER_LAT),
        "longitude": float(WEATHER_LON),
    }


def _normalize_city_settings(raw: dict[str, Any] | None) -> dict[str, Any]:
    base = _default_city_settings()
    if not isinstance(raw, dict):
        return base
    name = str(raw.get("name", base["name"])).strip() or base["name"]
    try:
        lat = float(raw.get("latitude", base["latitude"]))
        lon = float(raw.get("longitude", base["longitude"]))
    except Exception:
        return base
    return {"name": name, "latitude": lat, "longitude": lon}


def load_weather_city_settings() -> dict[str, Any]:
    if not _CITY_SETTINGS_FILE.exists():
        return _default_city_settings()
    try:
        raw = json.loads(_CITY_SETTINGS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return _default_city_settings()
    return _normalize_city_settings(raw)


def save_weather_city_settings(latitude: float, longitude: float, name: str) -> dict[str, Any]:
    _CITY_SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    fixed = _normalize_city_settings(
        {"latitude": latitude, "longitude": longitude, "name": name}
    )
    _CITY_SETTINGS_FILE.write_text(
        json.dumps(fixed, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return fixed


def _extract_city_candidates(data: dict[str, Any]) -> list[dict[str, Any]]:
    results = data.get("results") or []
    out: list[dict[str, Any]] = []
    for row in results:
        try:
            city_name = str(row.get("name") or "").strip()
            admin1 = str(row.get("admin1") or "").strip()
            lat = float(row["latitude"])
            lon = float(row["longitude"])
        except Exception:
            continue
        if not city_name:
            continue
        label = f"{city_name} ({admin1})" if admin1 else city_name
        out.append(
            {
                "name": city_name,
                "admin1": admin1,
                "label": label,
                "latitude": lat,
                "longitude": lon,
            }
        )
    return out


def _geocoding_request(name: str, *, count: int) -> dict[str, Any]:
    params = {
        "name": name,
        "count": max(10, int(count)),
        "language": "uk",
        "format": "json",
    }
    # Не додаємо feature_code або інші типові фільтри, щоб не втрачати малі населені пункти.
    resp = requests.get(_OPEN_METEO_GEOCODING_URL, params=params, timeout=(5, 20))
    resp.raise_for_status()
    return resp.json()


def reverse_geocode_weather_location(latitude: float, longitude: float) -> str | None:
    params = {
        "latitude": float(latitude),
        "longitude": float(longitude),
        "language": "uk",
        "format": "json",
    }
    resp = requests.get(_OPEN_METEO_GEOCODING_URL, params=params, timeout=(5, 20))
    resp.raise_for_status()
    data = resp.json()
    results = data.get("results") or []
    if not results:
        return None
    first = results[0] if isinstance(results[0], dict) else {}
    name = str(first.get("name") or "").strip()
    admin1 = str(first.get("admin1") or "").strip()
    if name and admin1 and admin1.lower() not in name.lower():
        return f"{name} ({admin1})"
    if name:
        return name
    if admin1:
        return admin1
    return None


def search_weather_cities(query: str, *, count: int = 10) -> list[dict[str, Any]]:
    q = (query or "").strip()
    if not q:
        return []
    data = _geocoding_request(q, count=count)
    out = _extract_city_candidates(data)
    if out:
        return out

    # Якщо базовий запит порожній, розширюємо контекст країною.
    fallback_q = f"{q} Ukraine"
    data = _geocoding_request(fallback_q, count=count)
    out = _extract_city_candidates(data)
    return out


def wmo_weather_emoji(code: int) -> str:
    """Емодзі за кодом WMO (Open-Meteo)."""
    mapping = {
        0: "☀️",
        1: "🌤️",
        2: "⛅",
        3: "☁️",
        45: "🌫️",
        48: "🌫️",
        51: "🌦️",
        53: "🌦️",
        55: "🌦️",
        56: "🌨️",
        57: "🌨️",
        61: "🌧️",
        63: "🌧️",
        65: "🌧️",
        66: "🌨️",
        67: "🌨️",
        71: "❄️",
        73: "❄️",
        75: "❄️",
        77: "❄️",
        80: "🌧️",
        81: "🌧️",
        82: "⛈️",
        85: "🌨️",
        86: "🌨️",
        95: "⛈️",
        96: "⛈️",
        99: "⛈️",
    }
    return mapping.get(int(code), "🌤️")


def _wmo_to_ua(code: int) -> str:
    mapping = {
        0: "ясно",
        1: "переважно ясно",
        2: "мінлива хмарність",
        3: "похмуро",
        45: "туман",
        48: "туман з памороззю",
        51: "мряка",
        53: "мряка",
        55: "сильна мряка",
        56: "крижана мряка",
        57: "крижана мряка",
        61: "дощ",
        63: "дощ",
        65: "сильний дощ",
        66: "крижаний дощ",
        67: "крижаний дощ",
        71: "сніг",
        73: "сніг",
        75: "сильний сніг",
        77: "снігова крупа",
        80: "злива",
        81: "злива",
        82: "сильна злива",
        85: "снігопад",
        86: "сильний снігопад",
        95: "гроза",
        96: "гроза з градом",
        99: "сильна гроза з градом",
    }
    return mapping.get(code, "мінлива погода")


def _folk_sign(code: int) -> str:
    if code in {0, 1}:
        return "Ясний ранок — на день без зайвого клопоту."
    if code in {2, 3, 45, 48}:
        return "Як хмари низько — тримай під рукою легку куртку."
    if code in {61, 63, 65, 80, 81, 82}:
        return "Дощ у дорогу — до вдалого завершення справ."
    if code in {95, 96, 99}:
        return "Перед грозою краще не планувати довгі виїзди."
    return "Коли вітер міняється — день буде рухливий та насичений."


def _pressure_to_mmhg(hpa: float) -> int:
    return int(round(hpa * 0.75006156))


def format_weather_hour_line(
    time_hhmm: str,
    *,
    temp_c: float,
    weather_code: int,
    humidity: int,
    pressure_hpa: float,
    wind_ms: float,
) -> str:
    """
    Єдиний рядок для бота та HataOS:
    🕒 [ЧАС] • [ЕМОДЗІ] [СТАН], [ТЕМП] | 💧 [ВОЛОГІСТЬ]% | 🌡️ [mmHg] mmHg | 💨 [ВІТЕР] m/s

    HataOS /api/v1/weather/forecast: кожен елемент масивів today і tomorrow
    повинен містити ключ "line" з результатом цього виклику (див. app.py).
    """
    mmhg = _pressure_to_mmhg(float(pressure_hpa))
    emoji = wmo_weather_emoji(int(weather_code))
    cond = _wmo_to_ua(int(weather_code))
    return (
        f"🕒 {time_hhmm} • {emoji} {cond}, {float(temp_c):+.1f}°C | "
        f"💧 {int(humidity)}% | 🌡️ {mmhg} mmHg | 💨 {float(wind_ms):.1f} m/s"
    )


def _pick_slot(hourly: dict[str, list[Any]], target_date: str, hour: int) -> WeatherSlice | None:
    times = hourly.get("time", [])
    temps = hourly.get("temperature_2m", [])
    codes = hourly.get("weather_code", [])
    hums = hourly.get("relative_humidity_2m", [])
    press = hourly.get("surface_pressure", [])
    winds = hourly.get("wind_speed_10m", [])
    needle = f"{target_date}T{hour:02d}:00"
    try:
        idx = times.index(needle)
    except ValueError:
        return None
    return WeatherSlice(
        ts=times[idx],
        temp=float(temps[idx]),
        code=int(codes[idx]),
        humidity=int(hums[idx]),
        pressure_hpa=float(press[idx]),
        wind_ms=_wind_kmh_to_ms(float(winds[idx])),
    )


def _fetch_weather_json() -> dict[str, Any]:
    city = load_weather_city_settings()
    params = {
        "latitude": city["latitude"],
        "longitude": city["longitude"],
        "timezone": "Europe/Kyiv",
        "current": "temperature_2m,weather_code,relative_humidity_2m,surface_pressure,wind_speed_10m",
        "hourly": "temperature_2m,weather_code,relative_humidity_2m,surface_pressure,wind_speed_10m",
        "forecast_days": 3,
    }
    last_error: Exception | None = None
    for attempt in range(1, _FETCH_RETRIES + 1):
        try:
            # Окремі таймаути для connect/read роблять запит стійкішим до мережевих стрибків.
            resp = requests.get(_OPEN_METEO_URL, params=params, timeout=(5, 20))
            resp.raise_for_status()
            return resp.json()
        except (requests.Timeout, requests.ConnectionError, requests.HTTPError) as exc:
            last_error = exc
            if attempt < _FETCH_RETRIES:
                sleep(_FETCH_BACKOFF_SECONDS * attempt)
                continue
            if isinstance(exc, requests.Timeout):
                raise RuntimeError(
                    "сервіс погоди не відповів вчасно після кількох спроб"
                ) from exc
            raise RuntimeError(f"помилка сервісу погоди: {exc}") from exc
        except Exception as exc:
            last_error = exc
            break
    raise RuntimeError(f"не вдалося отримати погоду: {last_error}")


def _format_slice_line(time_hhmm: str, s: WeatherSlice | None) -> str:
    if s is None:
        return f"🕒 {time_hhmm} • —"
    return format_weather_hour_line(
        time_hhmm,
        temp_c=s.temp,
        weather_code=s.code,
        humidity=s.humidity,
        pressure_hpa=s.pressure_hpa,
        wind_ms=s.wind_ms,
    )


def _target_dates(now_local: datetime) -> tuple[str, str]:
    today = now_local.date().isoformat()
    tomorrow = (now_local.date() + timedelta(days=1)).isoformat()
    return today, tomorrow


def _hourly_slices_for_date(hourly: dict[str, list[Any]], target_date: str) -> list[WeatherSlice]:
    times = hourly.get("time", [])
    temps = hourly.get("temperature_2m", [])
    codes = hourly.get("weather_code", [])
    hums = hourly.get("relative_humidity_2m", [])
    press = hourly.get("surface_pressure", [])
    winds = hourly.get("wind_speed_10m", [])
    out: list[WeatherSlice] = []
    for i, ts in enumerate(times):
        if not str(ts).startswith(target_date + "T"):
            continue
        out.append(
            WeatherSlice(
                ts=str(ts),
                temp=float(temps[i]),
                code=int(codes[i]),
                humidity=int(hums[i]),
                pressure_hpa=float(press[i]),
                wind_ms=_wind_kmh_to_ms(float(winds[i])),
            )
        )
    return out


def _build_now_text(payload: dict[str, Any]) -> str:
    city = load_weather_city_settings()
    current = payload["current"]
    now_slice = WeatherSlice(
        ts=str(current["time"]),
        temp=float(current["temperature_2m"]),
        code=int(current["weather_code"]),
        humidity=int(current["relative_humidity_2m"]),
        pressure_hpa=float(current["surface_pressure"]),
        wind_ms=_wind_kmh_to_ms(float(current["wind_speed_10m"])),
    )
    now_local = datetime.fromisoformat(now_slice.ts)
    main_line = format_weather_hour_line(
        now_local.strftime("%H:%M"),
        temp_c=now_slice.temp,
        weather_code=now_slice.code,
        humidity=now_slice.humidity,
        pressure_hpa=now_slice.pressure_hpa,
        wind_ms=now_slice.wind_ms,
    )
    lines = [
        f"🌤 {city['name']}, прямо зараз",
        f"📍 Місто: {city['name']}",
        main_line,
        "",
        f"🦉 Народна прикмета: {_folk_sign(now_slice.code)}",
    ]
    return "\n".join(lines)


def _build_day_timeline_text(payload: dict[str, Any], *, target: str) -> str:
    city = load_weather_city_settings()
    current = payload["current"]
    now_dt = datetime.fromisoformat(str(current["time"]))
    today, tomorrow = _target_dates(now_dt)
    day = today if target == "today" else tomorrow
    label = "сьогодні" if target == "today" else "завтра"
    slices = _hourly_slices_for_date(payload["hourly"], day)
    if not slices:
        return f"🌧 Дані погоди для {label} тимчасово недоступні."

    lines = [
        f"🌤 {city['name']}, {label}",
        f"📍 Місто: {city['name']}",
        "Погодинно (00:00–23:00):",
    ]
    for s in slices:
        hh = s.ts[11:16]
        lines.append(
            format_weather_hour_line(
                hh,
                temp_c=s.temp,
                weather_code=s.code,
                humidity=s.humidity,
                pressure_hpa=s.pressure_hpa,
                wind_ms=s.wind_ms,
            )
        )
    lines.append("")
    lines.append(f"🦉 Народна прикмета: {_folk_sign(slices[12].code if len(slices) > 12 else slices[0].code)}")
    return "\n".join(lines)


def _build_compact_today_text(payload: dict[str, Any]) -> str:
    city = load_weather_city_settings()
    current = payload["current"]
    now_dt = datetime.fromisoformat(str(current["time"]))
    today, _ = _target_dates(now_dt)
    hourly = payload["hourly"]
    now_slice = WeatherSlice(
        ts=str(current["time"]),
        temp=float(current["temperature_2m"]),
        code=int(current["weather_code"]),
        humidity=int(current["relative_humidity_2m"]),
        pressure_hpa=float(current["surface_pressure"]),
        wind_ms=_wind_kmh_to_ms(float(current["wind_speed_10m"])),
    )
    noon = _pick_slot(hourly, today, 12)
    night = _pick_slot(hourly, today, 21)
    lines = [
        f"🌤 {city['name']}, сьогодні",
        f"📍 Місто: {city['name']}",
        f"Зараз {now_slice.temp:+.1f}°C, {_wmo_to_ua(now_slice.code)}.",
        _format_slice_line("12:00", noon),
        _format_slice_line("21:00", night),
    ]
    lines.append("")
    lines.append(f"🦉 Народна прикмета: {_folk_sign(now_slice.code)}")
    return "\n".join(lines)


def get_weather_message(mode: str) -> str:
    payload = _fetch_weather_json()
    mode_key = mode if mode in {"now", "today", "tomorrow"} else "now"
    if mode_key == "now":
        return _build_now_text(payload)
    return _build_day_timeline_text(payload, target=mode_key)


def get_daily_morning_message() -> str:
    payload = _fetch_weather_json()
    return _build_compact_today_text(payload)


def _default_notify_settings() -> dict[str, Any]:
    return {"enabled": True, "hour": 8, "minute": 0}


def _normalize_notify_settings(raw: dict[str, Any] | None) -> dict[str, Any]:
    base = _default_notify_settings()
    if not isinstance(raw, dict):
        return base
    try:
        hour = int(raw.get("hour", base["hour"]))
    except Exception:
        hour = base["hour"]
    try:
        minute = int(raw.get("minute", base["minute"]))
    except Exception:
        minute = base["minute"]
    enabled = bool(raw.get("enabled", base["enabled"]))
    hour = max(0, min(23, hour))
    minute = max(0, min(59, minute))
    return {"enabled": enabled, "hour": hour, "minute": minute}


def _load_notify_settings() -> dict[str, Any]:
    if not _SETTINGS_FILE.exists():
        return _default_notify_settings()
    try:
        raw = json.loads(_SETTINGS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return _default_notify_settings()
    return _normalize_notify_settings(raw)


def _save_notify_settings(settings: dict[str, Any]) -> None:
    fixed = _normalize_notify_settings(settings)
    _SETTINGS_FILE.write_text(
        json.dumps(fixed, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _get_notify_settings() -> dict[str, Any]:
    global _notify_settings
    if _notify_settings is None:
        _notify_settings = _load_notify_settings()
    return dict(_notify_settings)


def get_weather_notify_settings() -> dict[str, Any]:
    return _get_notify_settings()


def _reschedule_daily_weather_job() -> None:
    if _scheduler is None:
        return
    try:
        _scheduler.remove_job("weather:daily:0800")
    except Exception:
        pass
    st = _get_notify_settings()
    if not st.get("enabled", True):
        return
    _scheduler.add_job(
        _send_daily_weather,
        CronTrigger(
            hour=int(st["hour"]),
            minute=int(st["minute"]),
            timezone=KYIV_TZ,
        ),
        id="weather:daily:0800",
        replace_existing=True,
        coalesce=True,
        misfire_grace_time=3600 * 3,
    )


def set_weather_notify_enabled(enabled: bool) -> dict[str, Any]:
    global _notify_settings
    st = _get_notify_settings()
    st["enabled"] = bool(enabled)
    st = _normalize_notify_settings(st)
    _notify_settings = st
    _save_notify_settings(st)
    _reschedule_daily_weather_job()
    return dict(st)


def set_weather_notify_time(hour: int, minute: int = 0) -> dict[str, Any]:
    global _notify_settings
    st = _get_notify_settings()
    st["hour"] = int(hour)
    st["minute"] = int(minute)
    st = _normalize_notify_settings(st)
    _notify_settings = st
    _save_notify_settings(st)
    _reschedule_daily_weather_job()
    return dict(st)


def _target_chat_id() -> int:
    if alarm_state.alarm_chat_id:
        return int(alarm_state.alarm_chat_id)
    loaded = alarm_state.load_alarm_chat_id()
    if loaded:
        return int(loaded)
    return int(ADMIN_ID)


async def _send_daily_weather() -> None:
    if _bot_ref is None:
        return
    logger.info(
        "Надсилаю погоду для task_id: %s (отримання тексту та chat)...",
        WEATHER_SEND_TASK_ID,
    )
    if not claim_send_slot(WEATHER_SEND_TASK_ID, window_sec=60):
        logger.info(
            "Погода: пропуск дубля відправки (дедуп 60 с) task_id=%s",
            WEATHER_SEND_TASK_ID,
        )
        return
    try:
        text = await asyncio.to_thread(get_daily_morning_message)
    except Exception as e:
        city = load_weather_city_settings()
        text = f"🌤 Не вдалося отримати погоду для {city['name']}: {e}"
    cid = _target_chat_id()
    try:
        await _bot_ref.send_message(cid, text)
        logger.info(
            "Погоду для task_id=%s надіслано успішно (chat_id=%s)",
            WEATHER_SEND_TASK_ID,
            cid,
        )
    except Exception as e:
        logger.warning(
            "Погода task_id=%s: помилка Telegram send_message: %s",
            WEATHER_SEND_TASK_ID,
            e,
        )


async def init_weather_scheduler(bot: Bot) -> None:
    global _scheduler, _bot_ref
    _bot_ref = bot
    if _scheduler is not None:
        return
    loop = asyncio.get_running_loop()
    _scheduler = AsyncIOScheduler(event_loop=loop, timezone=KYIV_TZ)
    _reschedule_daily_weather_job()
    _scheduler.start()


async def shutdown_weather_scheduler() -> None:
    global _scheduler, _bot_ref
    if _scheduler is not None:
        _scheduler.shutdown(wait=False)
        _scheduler = None
    _bot_ref = None
