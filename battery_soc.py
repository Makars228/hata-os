# -*- coding: utf-8 -*-
"""Лічильник заряду АКБ (оцінка %), бо за напругою LiFePO4 % не визначити.

Як рахує:
  * Без світла: щоразу, коли інвертор надіслав нові дані, віднімаємо спожите:
        (навантаження% × потужність інвертора + власне споживання) / ККД × час.
  * Зі світлом: додаємо те, що зайшло зарядом: струм заряду × напруга × час.
    Якщо напруга ≥ full_voltage і струм заряду ~0 — АКБ повні, ставимо 100%.
  * Страховка: нижче trust_voltage_below напруга знову надійна (кінець розряду),
    і якщо таблиця напруги показує менше — беремо менше.

Налаштування (інвертор, АКБ) — HataOS → Налаштування → Система → «Інвертор і батареї»;
зберігаються у data/battery.json. Старий battery_soc_table.json теж читається, якщо нового ще немає.
Стан — data/battery_soc_state.json (переживає перезапуск).
"""
from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any

log = logging.getLogger("battery_soc")

ROOT = Path(__file__).resolve().parent
SETTINGS_FILE = ROOT / "data" / "battery.json"
LEGACY_SETTINGS_FILE = ROOT / "battery_soc_table.json"
STATE_FILE = ROOT / "data" / "battery_soc_state.json"
CHARGE_LOG_FILE = ROOT / "data" / "battery_charge_log.csv"


def _log_charge(device_time, battery_v, charge_a, soc_raw, full: bool) -> None:
    """Лог заряду: soc_raw — скільки нарахував лічильник БЕЗ обрізання до 100%.
    Якщо в момент full=1 він показує ~100 — заряд рахується правильно; 130 — переоцінює; 80 — недооцінює."""
    try:
        new = not CHARGE_LOG_FILE.is_file()
        with CHARGE_LOG_FILE.open("a", encoding="utf-8") as f:
            if new:
                f.write("logged_at,device_time,battery_v,charge_a,counter_soc_raw,full\n")
            f.write(
                f"{datetime.now().replace(microsecond=0).isoformat()},{device_time or ''},"
                f"{battery_v},{charge_a},{soc_raw:.1f},{int(full)}\n"
            )
    except Exception:
        log.exception("battery_charge_log.csv")

DEFAULTS: dict[str, Any] = {
    "inverter_rated_w": 3000.0,  # потужність (ВА), від якої інвертор рахує «навантаження %»
    "capacity_wh": 2400.0,  # корисна ємність усіх АКБ до відсічки інвертора
    "idle_w": 40.0,  # власне споживання інвертора (не входить у «навантаження %»)
    "discharge_efficiency": 0.90,  # ККД інвертора при роботі від АКБ
    "charge_efficiency": 0.95,
    "full_voltage": 27.0,  # світло є + напруга вище цієї + струм заряду ~0 = заряд завершено (100%)
    "trust_voltage_below": 25.5,  # нижче — довіряємо таблиці напруги
    "max_step_min": 60,  # більший проміжок між даними не рахуємо цілком
    "typical_runtime_h": 7.0,  # скільки в середньому тримають повні АКБ (поки немає історії)
    "load_avg_alpha": 0.2,  # згладжування навантаження (~30 хв при даних раз на 5 хв)
}

# Типові криві «напруга під навантаженням → %» для системи 24 В; для 12/48 В масштабуються.
CHEMISTRY: dict[str, dict[str, Any]] = {
    "lifepo4": {
        "title": "LiFePO4",
        "cell_nominal": 25.6,
        "usable_pct": 95,
        "full_voltage": 27.0,
        "trust_voltage_below": 25.5,
        "points": [(26.4, 100), (26.1, 85), (26.0, 70), (25.8, 55), (25.7, 35),
                   (25.6, 18), (25.4, 10), (25.0, 5), (24.0, 0)],
    },
    "lead": {
        "title": "Свинцеві (AGM / GEL)",
        "cell_nominal": 24.0,
        "usable_pct": 50,
        "full_voltage": 26.6,
        "trust_voltage_below": 24.0,
        "points": [(25.4, 100), (24.8, 80), (24.4, 60), (24.0, 40), (23.6, 25), (23.0, 10), (22.0, 0)],
    },
}
SYSTEM_VOLTAGES = (12, 24, 48)


def raw_settings() -> dict[str, Any]:
    """Вміст файлу налаштувань як є (порожній dict — ще не налаштовано)."""
    for path in (SETTINGS_FILE, LEGACY_SETTINGS_FILE):
        if not path.is_file():
            continue
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return raw
        except (OSError, ValueError):
            log.warning("%s не прочитався", path.name)
    return {}


def _profile(raw: dict[str, Any]) -> tuple[dict[str, Any], float]:
    chem = CHEMISTRY.get(str(raw.get("chemistry") or ""), CHEMISTRY["lifepo4"])
    system_v = raw.get("system_voltage")
    return chem, (float(system_v) / 24.0 if system_v in SYSTEM_VOLTAGES else 1.0)


def nominal_wh(batteries: list[dict[str, Any]]) -> float:
    """Паспортна енергія всіх АКБ. З'єднання (паралель/послідовно) на енергію не впливає."""
    return sum(float(b["voltage"]) * float(b["ah"]) * int(b.get("count") or 1) for b in batteries)


def computed_capacity_wh(raw: dict[str, Any]) -> float | None:
    """Корисна ємність зі списку АКБ або None, якщо їх не вписано."""
    batteries = raw.get("batteries") or []
    if not batteries:
        return None
    chem, _ = _profile(raw)
    usable = float(raw.get("usable_pct") or chem["usable_pct"])
    return nominal_wh(batteries) * usable / 100.0


def settings() -> dict[str, Any]:
    s = dict(DEFAULTS)
    raw = raw_settings()
    chem, scale = _profile(raw)
    s["full_voltage"] = chem["full_voltage"] * scale
    s["trust_voltage_below"] = chem["trust_voltage_below"] * scale
    try:
        capacity = computed_capacity_wh(raw)
        if capacity:
            s["capacity_wh"] = capacity
    except (KeyError, TypeError, ValueError):
        log.warning("Список АКБ у налаштуваннях пошкоджений — беру типову ємність")
    for k in DEFAULTS:
        if raw.get(k) is not None:
            try:
                s[k] = float(raw[k])
            except (TypeError, ValueError):
                log.warning("Налаштування АКБ: некоректне значення %s", k)
    return s


def voltage_points() -> list[tuple[float, float]]:
    """Таблиця «напруга → %», від найвищої напруги до найнижчої."""
    raw = raw_settings()
    try:
        pts = [(float(v), float(p)) for v, p in raw.get("points") or []]
        if len(pts) >= 2:
            return sorted(pts, reverse=True)
    except (TypeError, ValueError):
        log.warning("Власна таблиця напруги пошкоджена — беру типову")
    chem, scale = _profile(raw)
    return [(v * scale, float(p)) for v, p in chem["points"]]


def load_state() -> dict[str, Any]:
    try:
        st = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        if isinstance(st, dict) and isinstance(st.get("soc"), (int, float)):
            return st
    except Exception:
        pass
    return {}


def _save_state(st: dict[str, Any]) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(STATE_FILE)


def current_soc() -> int | None:
    """Остання оцінка % (для статусу в боті / HataOS)."""
    st = load_state()
    return int(round(st["soc"])) if st else None


def _num(detail: dict[str, str], key: str) -> float | None:
    try:
        return float(str(detail.get(key, "")).strip())
    except ValueError:
        return None


def _parse_dt(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        return datetime.fromisoformat(str(s).strip().replace(" ", "T"))
    except ValueError:
        return None


def charge_hours_left(soc: float | None, charge_a: float | None, battery_v: float | None) -> float | None:
    """Скільки ще заряджатись до 100% при поточному струмі (+ ~15 хв на «дотягування» в кінці,
    коли інвертор зменшує струм)."""
    if soc is None or not charge_a or charge_a <= 1.0 or not battery_v or soc >= 100:
        return None
    cfg = settings()
    need_wh = (100.0 - float(soc)) / 100.0 * cfg["capacity_wh"]
    rate_wh = float(charge_a) * float(battery_v) * cfg["charge_efficiency"] * charge_scale()
    return need_wh / rate_wh + 0.25


def charge_scale() -> float:
    """Поправка до «струму заряду», який показує інвертор (вчиться сама після кожного повного заряду).
    1.0 = вірити інвертору; 0.6 = реально заряджає на 60% від показаного."""
    st = load_state()
    v = st.get("charge_scale") if st else None
    return float(v) if isinstance(v, (int, float)) and 0.2 <= v <= 1.5 else 1.0


def runtime_hours(soc: float | None = None) -> float | None:
    """На скільки годин вистачить АКБ при середньому навантаженні (від лічильника)."""
    cfg = settings()
    st = load_state()
    if soc is None:
        if not st:
            return None
        soc = float(st["soc"])
    load_avg = st.get("load_avg") if st else None
    if isinstance(load_avg, (int, float)):
        rate = discharge_wh_per_hour(float(load_avg), cfg)
    else:
        rate = cfg["capacity_wh"] / max(0.5, cfg["typical_runtime_h"])
    if rate <= 0:
        return None
    return soc / 100.0 * cfg["capacity_wh"] / rate


def fmt_hours(h: float | None) -> str | None:
    if h is None:
        return None
    total_min = int(round(h * 60))
    return f"{total_min // 60:02d}:{total_min % 60:02d}"


def discharge_wh_per_hour(load_pct: float | None, cfg: dict[str, Any]) -> float:
    pct = load_pct if load_pct is not None else 0.0
    return (pct / 100.0 * cfg["inverter_rated_w"] + cfg["idle_w"]) / cfg["discharge_efficiency"]


def update(
    *,
    battery_v: float | None,
    grid_v: float | None,
    device_time: str | None,
    detail: dict[str, str],
    voltage_soc,  # функція напруга -> % (таблиця)
    grid_offline_v: float,
    grid_lost_at: str | None = None,  # зарезервовано
) -> float | None:
    """Оновлює оцінку на нових даних інвертора. Повертає % (0..100) або None."""
    cfg = settings()
    st = load_state()
    on_grid = grid_v is not None and grid_v >= grid_offline_v
    load_pct = _num(detail, "Load percentage")
    charge_a = _num(detail, "Inverter charging current")
    now = datetime.now()
    charge_started_at = st.get("charge_started_at") if st else None
    charge_start_soc = st.get("charge_start_soc") if st else None
    charge_counted = float(st.get("charge_counted") or 0.0) if st else 0.0  # % за показами інвертора, без поправки
    scale = charge_scale()
    calibrated: float | None = None

    if st and st.get("device_time") == device_time:
        return float(st["soc"])  # нових даних немає

    if not st:
        # Перший запуск — стартова оцінка.
        if on_grid:
            soc = 100.0 if (battery_v or 0) >= cfg["full_voltage"] else 80.0
            how = "старт: є світло"
        else:
            # Старт посеред відключення: яким було навантаження раніше — невідомо,
            # тож беремо грубу оцінку за напругою; далі вже рахує лічильник.
            soc = float(voltage_soc(battery_v) or 50)
            how = "старт: без світла, за напругою"
        log.info("SOC %s → %.0f%%", how, soc)
    else:
        soc = float(st["soc"])
        prev_dev = _parse_dt(st.get("device_time"))
        cur_dev = _parse_dt(device_time)
        if prev_dev and cur_dev and cur_dev > prev_dev:
            dt_h = (cur_dev - prev_dev).total_seconds() / 3600.0
        else:
            prev_seen = _parse_dt(st.get("updated_at"))
            dt_h = (now - prev_seen).total_seconds() / 3600.0 if prev_seen else 0.0
        dt_h = max(0.0, min(dt_h, cfg["max_step_min"] / 60.0))

        if on_grid:
            # Сирий лічильник заряду (може перевищити 100) — для калібрування.
            raw = float(st.get("charge_raw", soc))
            if charge_a and battery_v:
                add_unscaled = charge_a * battery_v * dt_h * cfg["charge_efficiency"] / cfg["capacity_wh"] * 100.0
                charge_counted += add_unscaled
                add = add_unscaled * scale
                soc += add
                raw += add
            # Струм має бути реально відомий: без даних не вважаємо, що заряд завершено.
            full = charge_a is not None and charge_a <= 1.0 and (battery_v or 0) >= cfg["full_voltage"]
            was_charging = bool(st.get("charge_a")) and float(st.get("charge_a") or 0) > 1.0
            if (charge_a or 0) > 1.0 or (full and was_charging):
                _log_charge(device_time, battery_v, charge_a, raw, full)
            if full:
                soc = 100.0
                raw = 100.0
            elif (charge_a or 0) > 1.0:
                # Поки інвертор ще заряджає — не показуємо «100%/повні», навіть якщо лічильник
                # нарахував більше (значить, він переоцінює струм; видно в charge_raw).
                soc = min(soc, 99.0)
            charge_raw = raw
            if (charge_a or 0) > 1.0 and not charge_started_at:
                charge_started_at = now.replace(microsecond=0).isoformat()
                charge_start_soc = float(st.get("soc", soc))
                charge_counted = 0.0
            if full and was_charging and charge_start_soc is not None and charge_counted > 0:
                # Автокалібрування: реально додалось (100 - старт)%, а за показами інвертора — charge_counted%.
                gained = 100.0 - float(charge_start_soc)
                if gained >= 30.0:  # лише для «справжнього» заряду, а не дозаряду на кілька %
                    measured = max(0.2, min(1.5, gained / charge_counted))
                    calibrated = measured if scale == 1.0 and not st.get("charge_scale") else 0.5 * scale + 0.5 * measured
                    log.info(
                        "SOC калібрування заряду: старт %.0f%%, інвертор нарахував +%.0f%%, реально +%.0f%% → поправка %.2f (була %.2f)",
                        charge_start_soc, charge_counted, gained, calibrated, scale,
                    )
                    scale = calibrated
            if full:
                charge_started_at = None
                charge_start_soc = None
                charge_counted = 0.0
        else:
            prev_load = st.get("load_pct")
            use_load = load_pct if load_pct is not None else prev_load
            soc -= discharge_wh_per_hour(use_load, cfg) * dt_h / cfg["capacity_wh"] * 100.0

    if not on_grid and battery_v is not None and battery_v < cfg["trust_voltage_below"]:
        v_soc = voltage_soc(battery_v)
        if v_soc is not None and v_soc < soc:
            log.info("SOC: напруга %.1fV каже %s%% < лічильник %.0f%% — коригую", battery_v, v_soc, soc)
            soc = float(v_soc)

    if not on_grid or not st:
        charge_raw = soc  # новий заряд почнеться з поточного %
        charge_started_at = None
        charge_start_soc = None
        charge_counted = 0.0
    soc = max(0.0, min(100.0, soc))
    # Середнє навантаження без світла (для прогнозу часу) — згладжене, переживає відключення.
    load_avg = st.get("load_avg") if st else None
    if not on_grid and load_pct is not None:
        a = cfg["load_avg_alpha"]
        load_avg = load_pct if not isinstance(load_avg, (int, float)) else (a * load_pct + (1 - a) * load_avg)
    _save_state(
        {
            "soc": round(soc, 2),
            "device_time": device_time,
            "updated_at": now.replace(microsecond=0).isoformat(),
            "on_grid": on_grid,
            "battery_v": battery_v,
            "load_pct": load_pct if load_pct is not None else st.get("load_pct"),
            "charge_a": charge_a,
            "load_avg": round(load_avg, 2) if isinstance(load_avg, (int, float)) else None,
            "charge_raw": round(charge_raw, 2),
            "charge_started_at": charge_started_at,
            "charge_start_soc": round(charge_start_soc, 2) if charge_start_soc is not None else None,
            "charge_counted": round(charge_counted, 2),
            "charge_scale": round(scale, 3) if (st.get("charge_scale") if st else None) or calibrated else None,
            "last_calibration": (
                {"at": now.replace(microsecond=0).isoformat(), "scale": round(calibrated, 3)}
                if calibrated is not None
                else (st.get("last_calibration") if st else None)
            ),
        }
    )
    return soc
