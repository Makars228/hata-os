#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Опитування DESS Monitor (web.dessmonitor.com), тихе оновлення JSON для HataOS і Telegram-алерти по подіях."""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
import urllib.parse
from dataclasses import dataclass
from typing import Any

import requests
from dotenv import load_dotenv

PACKAGE_ROOT = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(PACKAGE_ROOT, ".env"))

from config import DESS_ALERT_STATE_FILE, DESS_ENERGY_JSON_FILE
import battery_soc

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("dess_hataos")

API_HOST = os.getenv("DESS_API_HOST", "web.dessmonitor.com").strip() or "web.dessmonitor.com"
API_PUBLIC = f"https://{API_HOST}/public/"
COMPANY_KEY = os.getenv("DESS_COMPANY_KEY", "bnrl_frRFjEz8Mkn").strip() or "bnrl_frRFjEz8Mkn"
HEADERS = {
    "Host": API_HOST,
    "Origin": "https://www.dessmonitor.com",
    "Referer": "https://www.dessmonitor.com/",
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36"
    ),
}

# Інтервал опитування DESS → оновлення data/dess_energy.json (синхрон із віджетом HataOS ~1 хв).
POLL_INTERVAL_SEC = int(os.getenv("DESS_TELEGRAM_INTERVAL_SEC", "60"))
# Якщо стільки хвилин немає СВІЖИХ даних (інвертор не оновлює сайт або сайт недоступний) — попередження.
# Інвертор шле дані раз на ~5 хв, тож 15 хв = ~3 пропущені відправки.
STALE_ALERT_MIN = int(os.getenv("DESS_STALE_ALERT_MIN", "15"))

# Журнал напруги під час відключень — щоб потім відкалібрувати таблицю за реальними даними.
OUTAGE_LOG_FILE = Path(PACKAGE_ROOT) / "data" / "battery_outage_log.csv"
GRID_OFFLINE_V = 50.0


def soc_from_voltage(v: float | None) -> int | None:
    """% заряду за нашою таблицею (лінійно між точками)."""
    if v is None:
        return None
    pts = battery_soc.voltage_points()
    if v >= pts[0][0]:
        return int(round(pts[0][1]))
    if v <= pts[-1][0]:
        return int(round(pts[-1][1]))
    for (v_hi, p_hi), (v_lo, p_lo) in zip(pts, pts[1:]):
        if v_lo <= v <= v_hi:
            k = (v - v_lo) / (v_hi - v_lo) if v_hi != v_lo else 0.0
            return int(round(p_lo + k * (p_hi - p_lo)))
    return None


_OUTAGE_LOG_HEADER = "logged_at,device_time,battery_v,load_pct,est_soc,voltage_soc\n"


def _log_outage_sample(m: "DessMetrics", load_pct: float | None, est_soc: float | None) -> None:
    """Рядок у CSV під час відключення — для калібрування потужності/ємності."""
    try:
        OUTAGE_LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        if OUTAGE_LOG_FILE.is_file():
            with OUTAGE_LOG_FILE.open(encoding="utf-8") as f:
                header = f.readline()
            if header != _OUTAGE_LOG_HEADER:  # старий формат — відкладаємо вбік
                OUTAGE_LOG_FILE.rename(OUTAGE_LOG_FILE.with_name("battery_outage_log_old.csv"))
        new = not OUTAGE_LOG_FILE.is_file()
        with OUTAGE_LOG_FILE.open("a", encoding="utf-8") as f:
            if new:
                f.write(_OUTAGE_LOG_HEADER)
            est = f"{est_soc:.1f}" if est_soc is not None else ""
            f.write(
                f"{datetime.now().replace(microsecond=0).isoformat()},{m.device_time or ''},"
                f"{m.battery_voltage_v},{'' if load_pct is None else load_pct},{est},"
                f"{soc_from_voltage(m.battery_voltage_v)}\n"
            )
    except Exception:
        log.exception("battery_outage_log.csv")


@dataclass
class DessAuth:
    token: str
    secret: str
    expire: int


@dataclass
class DessMetrics:
    battery_voltage_v: float | None
    battery_percent: float | None
    input_voltage_v: float | None
    load_watts: float | None
    device_time: str | None


def _sha1_hex(s: str) -> str:
    return hashlib.sha1(s.encode("utf-8")).hexdigest()


def _urlencode_params(params: dict[str, str]) -> str:
    return urllib.parse.urlencode(params, doseq=False, safe="@")


def _sign_auth(salt: int, password_hash: str, params: dict[str, str]) -> str:
    qs = _urlencode_params(params)
    return hashlib.sha1(f"{salt}{password_hash}&{qs}".encode("utf-8")).hexdigest()


def _sign_request(salt: int, secret: str, token: str, params: dict[str, str]) -> str:
    qs = _urlencode_params(params)
    return hashlib.sha1(f"{salt}{secret}{token}&{qs}".encode("utf-8")).hexdigest()


def _to_float(val: Any) -> float | None:
    if val is None:
        return None
    try:
        return float(str(val).strip())
    except (TypeError, ValueError):
        return None


def _power_to_watts(val: float | None, unit: str | None) -> float | None:
    if val is None:
        return None
    u = (unit or "").lower()
    if "kw" in u:
        return round(val * 1000.0, 1)
    return round(val, 1)


def _parse_pars_rows(rows: list[Any], metrics: DessMetrics) -> None:
    for item in rows or []:
        if not isinstance(item, dict):
            continue
        par = (item.get("par") or "").strip()
        low = par.lower()
        unit = item.get("unit")
        fv = _to_float(item.get("val"))
        if fv is None:
            continue
        if metrics.input_voltage_v is None:
            if ("grid" in low or "eps" in low or "mains" in low) and "volt" in low:
                metrics.input_voltage_v = fv
            elif low.endswith("grid voltage") or "l1 voltage" in low or "input voltage" in low:
                metrics.input_voltage_v = fv
        if metrics.battery_percent is None:
            if "soc" in low or low == "battery capacity":
                metrics.battery_percent = fv
            elif "battery" in low and ("soc" in low or "%" in str(unit or "")):
                metrics.battery_percent = fv
        if metrics.battery_voltage_v is None:
            if "battery" in low and "volt" in low and "bus" not in low:
                metrics.battery_voltage_v = fv
            elif low in ("battery voltage", "bat voltage", "batt voltage"):
                metrics.battery_voltage_v = fv
        if metrics.load_watts is None:
            if "load" in low and "power" in low:
                w = _power_to_watts(fv, str(unit) if unit else None)
                if w is not None:
                    metrics.load_watts = w
            elif "total" in low and "load" in low and "power" in low:
                w = _power_to_watts(fv, str(unit) if unit else None)
                if w is not None:
                    metrics.load_watts = w


def _normalize_device_gts(raw: Any) -> str | None:
    if raw is None:
        return None
    if isinstance(raw, str):
        s = raw.strip()
        if s.isdigit() and len(s) >= 12:
            try:
                ms = int(s)
                return datetime.fromtimestamp(ms / 1000.0).strftime("%Y-%m-%d %H:%M:%S")
            except (OSError, ValueError, OverflowError):
                return s
        return s
    if isinstance(raw, (int, float)):
        try:
            v = float(raw)
            if v > 1e12:
                v /= 1000.0
            return datetime.fromtimestamp(v).strftime("%Y-%m-%d %H:%M:%S")
        except (OSError, ValueError, OverflowError):
            return str(raw)
    return None


def parse_last_data(dat: dict[str, Any]) -> DessMetrics:
    m = DessMetrics(
        battery_voltage_v=None,
        battery_percent=None,
        input_voltage_v=None,
        load_watts=None,
        device_time=_normalize_device_gts(dat.get("gts")),
    )
    pars = dat.get("pars")
    if not isinstance(pars, dict):
        return m
    for key in ("gd_", "bt_", "by_", "sy_", "pv_"):
        rows = pars.get(key)
        if isinstance(rows, list):
            _parse_pars_rows(rows, m)
    if m.input_voltage_v is None:
        sy = pars.get("sy_")
        if isinstance(sy, list):
            _parse_pars_rows(sy, m)
    if m.battery_percent is None:
        gd = pars.get("gd_")
        if isinstance(gd, list):
            _parse_pars_rows(gd, m)
    if m.load_watts is None:
        bt = pars.get("bt_")
        if isinstance(bt, list):
            _parse_pars_rows(bt, m)
    return m


def build_hataos_energy_payload(m: DessMetrics) -> dict[str, Any]:
    v_in = m.input_voltage_v
    soc = m.battery_percent
    p_load = m.load_watts
    grid_online = v_in is not None and v_in > 30.0
    voltage = round(float(v_in), 1) if v_in is not None else (228.0 if grid_online else 0.0)
    pct = int(round(float(soc))) if soc is not None else (92 if grid_online else 68)
    if not grid_online and m.battery_voltage_v is not None:
        pct = soc_from_voltage(m.battery_voltage_v) or 0
    pct = max(0, min(100, pct))
    watts = int(round(float(p_load))) if p_load is not None else (310 if grid_online else 260)
    batt_v = m.battery_voltage_v
    return {
        "grid": {
            "is_online": grid_online,
            "voltage_v": voltage,
            "lost_at": None,
        },
        "battery": {
            "percent": pct,
            **({"voltage_v": round(float(batt_v), 1)} if batt_v is not None else {}),
        },
        "load": {"watts": watts},
        "voltage_history": [],
        "source": {"station_id": os.getenv("DESS_STATION_ID", "").strip(), "device_time": m.device_time},
    }


def persist_dess_energy_json(energy: dict[str, Any]) -> None:
    path = Path(DESS_ENERGY_JSON_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "updated_at": datetime.now().replace(microsecond=0).isoformat(),
        "energy": energy,
    }
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
    log.info("JSON успішно збережено: %s", path.resolve())


_DEFAULT_ALERT_STATE: dict[str, Any] = {
    "batt_warn_50": False,
    "batt_warn_25": False,
    "batt_warn_10": False,
    "grid_out_notified": False,
    "grid_lost_at": None,  # ISO-час, коли зафіксували зникнення світла
    "stale_notified": False,  # вже попередили, що свіжих даних з інвертора немає
}


def _load_alert_state() -> dict[str, Any]:
    path = Path(DESS_ALERT_STATE_FILE)
    s = dict(_DEFAULT_ALERT_STATE)
    if not path.is_file():
        return s
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            for k, default in _DEFAULT_ALERT_STATE.items():
                if k not in raw:
                    continue
                if isinstance(default, bool):
                    s[k] = bool(raw[k])
                else:
                    s[k] = raw[k] if isinstance(raw[k], str) else None
    except (OSError, json.JSONDecodeError, TypeError):
        pass
    return s


def _save_alert_state(s: dict[str, Any]) -> None:
    path = Path(DESS_ALERT_STATE_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(s, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _telegram_credentials() -> tuple[str, str]:
    token = _env_clean("TELEGRAM_BOT_TOKEN")
    chat_id = _env_clean("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        try:
            import config as _cfg

            token = token or getattr(_cfg, "TOKEN", "").strip()
            chat_id = chat_id or str(getattr(_cfg, "ADMIN_ID", "")).strip()
        except Exception:
            pass
    return token, chat_id


def _energy_battery_v(energy: dict[str, Any]) -> float | None:
    b = energy.get("battery")
    if not isinstance(b, dict):
        return None
    return _to_float(b.get("voltage_v"))


def _energy_grid_v(energy: dict[str, Any]) -> float | None:
    g = energy.get("grid")
    if not isinstance(g, dict):
        return None
    return _to_float(g.get("voltage_v"))


def _emit_energy_notification(message: str) -> None:
    try:
        from storage.notifications import add_notification

        add_notification("energy", message)
    except Exception:
        log.exception("HataOS notifications.json")


def _notify(text: str, what: str) -> bool:
    """Telegram + журнал HataOS. True, якщо повідомлення доставлено (або Telegram не налаштовано).

    Якщо Telegram не відповів — повертає False, і стан НЕ позначається як «повідомлено»,
    тож на наступному циклі буде ще одна спроба (раніше повідомлення губилось назавжди).
    """
    log.info("ALERT [%s]: %s", what, text)
    token, chat_id = _telegram_credentials()
    delivered = True
    if token and chat_id:
        try:
            send_telegram(token, chat_id, text)
        except Exception:
            log.exception("Telegram %s — повторю на наступному циклі", what)
            delivered = False
    else:
        log.error("Немає TELEGRAM_BOT_TOKEN / chat id — алерт тільки в журнал HataOS")
    if delivered:
        _emit_energy_notification(text)
    return delivered


def _fmt_outage_duration(lost_at: str | None) -> str | None:
    if not lost_at:
        return None
    try:
        start = datetime.fromisoformat(lost_at)
    except ValueError:
        return None
    total = max(0, int((datetime.now() - start).total_seconds()))
    hh, mm = total // 3600, (total % 3600) // 60
    dur = f"{hh}г {mm}хв" if hh else f"{mm}хв"
    return f"Зникло о {start.strftime('%H:%M')}, світла не було {dur}."


def _fmt_charge_duration(started_at: str | None) -> str | None:
    if not started_at:
        return None
    try:
        start = datetime.fromisoformat(started_at)
    except ValueError:
        return None
    total = max(0, int((datetime.now() - start).total_seconds()))
    hh, mm = total // 3600, (total % 3600) // 60
    return f"Заряджались {hh}г {mm}хв (з {start.strftime('%H:%M')})." if hh else f"Заряджались {mm}хв (з {start.strftime('%H:%M')})."


def process_stale_alert(minutes_without_fresh: float | None) -> None:
    """Попередження, якщо інвертор давно не оновлював дані (або сайт DESS недоступний).

    minutes_without_fresh=None означає «дані знову свіжі».
    """
    state = _load_alert_state()
    if minutes_without_fresh is None:
        if state["stale_notified"]:
            if _notify("📶 Дані з інвертора знову надходять.", "stale_recovered"):
                state["stale_notified"] = False
    elif minutes_without_fresh >= STALE_ALERT_MIN and not state["stale_notified"]:
        text = (
            f"⚠️ Інвертор не передає дані вже {int(minutes_without_fresh)} хв.\n"
            "Можливо, світло зникло і Wi‑Fi, через який інвертор шле дані, вимкнувся, "
            "або проблема з сайтом DESS. Сповіщення про світло зараз можуть не прийти."
        )
        if _notify(text, "stale"):
            state["stale_notified"] = True
    _save_alert_state(state)


def process_dess_alerts(energy: dict[str, Any], est_soc: float | None = None) -> None:
    state = _load_alert_state()
    bv = _energy_battery_v(energy)
    grid_v = _energy_grid_v(energy)

    on_grid = grid_v is not None and grid_v >= GRID_OFFLINE_V
    # % — з лічильника заряду (battery_soc); якщо його немає — з таблиці напруги.
    soc = int(round(est_soc)) if est_soc is not None else soc_from_voltage(bv)
    # Пороги заряду. Скидаємо, коли знову є світло (почався заряд).
    _BATT_LEVELS = (50, 25, 10)
    if on_grid:
        for lvl in _BATT_LEVELS:
            state[f"batt_warn_{lvl}"] = False

    if grid_v is not None:
        if grid_v > 180.0 and state["grid_out_notified"]:
            msg_grid_ok = "✅ Світло є! Почався заряд."
            extra = _fmt_outage_duration(state.get("grid_lost_at"))
            if extra:
                msg_grid_ok += f"\n{extra}"
            if soc is not None:
                msg_grid_ok += f"\nАКБ зараз: ~{soc}%"
            if _notify(msg_grid_ok, "grid_restore"):
                state["grid_out_notified"] = False
                state["grid_lost_at"] = None
        elif grid_v < 50.0 and not state["grid_out_notified"]:
            if not state.get("grid_lost_at"):
                state["grid_lost_at"] = datetime.now().replace(microsecond=0).isoformat()
            bat_txt = f" Заряд АКБ: ~{soc}%" if soc is not None else ""
            h = battery_soc.runtime_hours(float(soc)) if soc is not None else None
            if h is not None:
                bat_txt += f"\n⏳ Вистачить приблизно на {battery_soc.fmt_hours(h)}"
            msg_grid_out = f"🔌 Світло зникло! Працюємо на АКБ.{bat_txt}"
            if _notify(msg_grid_out, "grid_loss"):
                state["grid_out_notified"] = True

    if bv is not None and soc is not None and not on_grid:
        texts = {
            50: "⚠️ АКБ ~50% ({v}V). Подумай про економію.",
            25: "🚨 АКБ ~25% ({v}V)! Вимкни зайве.",
            10: "💀 АКБ ~10% ({v}V)! Скоро інвертор відключиться.",
        }
        # Від найнижчого порогу: якщо одразу 10% — не шлемо ще й 25% і 50%.
        for lvl in sorted(_BATT_LEVELS):
            key = f"batt_warn_{lvl}"
            if soc <= lvl:
                if not state[key] and _notify(texts[lvl].format(v=_fmt_volts(bv)), key):
                    for higher in _BATT_LEVELS:
                        if higher >= lvl:
                            state[f"batt_warn_{higher}"] = True
                break

    _save_alert_state(state)


class DessMonitorClient:
    def __init__(
        self,
        username: str,
        password: str,
        *,
        session: requests.Session | None = None,
        timeout: int = 60,
    ) -> None:
        self.username = (username or "").strip()
        self._password_hash = _sha1_hex((password or "").strip())
        self._session = session or requests.Session()
        self._session.headers.update(HEADERS)
        self.timeout = timeout
        self._auth: DessAuth | None = None

    def _get_with_retries(self, url: str) -> requests.Response:
        attempts = max(1, int(os.getenv("DESS_HTTP_RETRY_ATTEMPTS", "3")))
        pause = float(os.getenv("DESS_HTTP_RETRY_PAUSE_SEC", "2"))
        for attempt in range(1, attempts + 1):
            try:
                r = self._session.get(url, timeout=self.timeout)
                log.info(
                    "DESS HTTP GET attempt %s/%s status=%s",
                    attempt,
                    attempts,
                    r.status_code,
                )
                r.raise_for_status()
                return r
            except requests.HTTPError as e:
                resp = e.response
                sc = resp.status_code if resp is not None else None
                log.warning(
                    "DESS HTTP GET attempt %s/%s HTTPError status=%s",
                    attempt,
                    attempts,
                    sc,
                )
                if attempt < attempts and sc is not None and sc >= 500:
                    time.sleep(pause)
                    continue
                raise
            except requests.RequestException as e:
                log.warning(
                    "DESS HTTP GET attempt %s/%s failed: %s",
                    attempt,
                    attempts,
                    e,
                )
                if attempt < attempts:
                    time.sleep(pause)
                    continue
                raise

    def _build_url(self, payload: dict[str, str]) -> str:
        q = urllib.parse.urlencode(payload, doseq=False, safe="@")
        return f"{API_PUBLIC}?{q}"

    def authenticate(self) -> DessAuth:
        params = {
            "action": "authSource",
            "usr": self.username,
            "source": "1",
            "company-key": COMPANY_KEY,
        }
        salt = int(time.time())
        sign = _sign_auth(salt, self._password_hash, params)
        url = self._build_url({"sign": sign, "salt": str(salt), **params})
        r = self._get_with_retries(url)
        data = r.json()
        if not isinstance(data, dict) or int(data.get("err", -1)) != 0:
            raise RuntimeError(f"DESS auth failed: {data!r}")
        dat = data.get("dat")
        if not isinstance(dat, dict):
            raise RuntimeError("DESS auth: missing dat")
        self._auth = DessAuth(
            token=str(dat["token"]),
            secret=str(dat["secret"]),
            expire=int(dat.get("expire", 604800)),
        )
        return self._auth

    def _ensure_auth(self) -> DessAuth:
        if self._auth is None:
            return self.authenticate()
        return self._auth

    def _authorized_get(self, params: dict[str, str]) -> dict[str, Any]:
        auth = self._ensure_auth()
        salt = int(time.time())
        sign = _sign_request(salt, auth.secret, auth.token, params)
        url = self._build_url(
            {
                "sign": sign,
                "salt": str(salt),
                "token": auth.token,
                **params,
            }
        )
        r = self._get_with_retries(url)
        return r.json()

    def list_devices(self) -> list[dict[str, Any]]:
        params = {
            "action": "webQueryDeviceEs",
            "i18n": "en_US",
            "source": "1",
            "page": "0",
            "pagesize": "50",
        }
        raw = self._authorized_get(params)
        if int(raw.get("err", -1)) == 10:
            self._auth = None
            raw = self._authorized_get(params)
        if int(raw.get("err", -1)) != 0:
            raise RuntimeError(f"webQueryDeviceEs: {raw!r}")
        dat = raw.get("dat")
        if not isinstance(dat, dict):
            return []
        dev = dat.get("device")
        return dev if isinstance(dev, list) else []

    def resolve_device(self, station_hint: str) -> dict[str, Any]:
        hint = (station_hint or "").strip().upper().replace(" ", "")
        devices = self.list_devices()
        if not devices:
            raise RuntimeError("No devices in DESS account")

        def ident(d: dict[str, Any]) -> str:
            parts = [str(d.get("pn", "")), str(d.get("sn", "")), str(d.get("uid", ""))]
            return "|".join(p.upper() for p in parts)

        if not hint:
            active = [d for d in devices if d.get("status") != 1]
            return (active or devices)[0]

        for d in devices:
            pn = str(d.get("pn", "")).upper()
            uid = str(d.get("uid", "")).upper()
            sn = str(d.get("sn", "")).upper()
            if hint == pn or hint == uid or hint == sn:
                return d
            if hint == f"Q{pn}" or pn and hint.endswith(pn):
                return d
            if hint in ident(d):
                return d

        raise RuntimeError(f"Station not found for hint {station_hint!r}; available pn: {[d.get('pn') for d in devices]}")

    def query_last_data(self, device: dict[str, Any]) -> dict[str, Any]:
        params = {
            "action": "querySPDeviceLastData",
            "i18n": "en_US",
            "source": "1",
            "devaddr": str(device["devaddr"]),
            "devcode": str(device["devcode"]),
            "pn": str(device["pn"]),
            "sn": str(device["sn"]),
        }
        raw = self._authorized_get(params)
        if int(raw.get("err", -1)) == 10:
            self._auth = None
            raw = self._authorized_get(params)
        if int(raw.get("err", -1)) != 0:
            raise RuntimeError(f"querySPDeviceLastData: {raw!r}")
        dat = raw.get("dat")
        if not isinstance(dat, dict):
            raise RuntimeError("querySPDeviceLastData: empty dat")
        return dat


def _normalize_detail(row: dict[str, str]) -> dict[str, str]:
    """Різні моделі інверторів по-різному називають поля — зводимо до двох потрібних нам назв."""
    for title, value in list(row.items()):
        low = title.lower()
        if _to_float(value) is None or any(w in low for w in ("max", "setting", "limit", "discharg", "pv", "solar")):
            continue
        if "load" in low and ("percent" in low or "%" in low):
            row.setdefault("Load percentage", value)
        elif "charging current" in low or "charge current" in low:
            row.setdefault("Inverter charging current", value)
    return row


def query_detail_row(client: DessMonitorClient, device: dict[str, Any]) -> dict[str, str]:
    """Останній детальний рядок даних (температура, навантаження %, струм заряду...)."""
    params = {
        "action": "queryDeviceDataOneDayPaging",
        "i18n": "en_US",
        "source": "1",
        "devaddr": str(device["devaddr"]),
        "devcode": str(device["devcode"]),
        "pn": str(device["pn"]),
        "sn": str(device["sn"]),
        "date": datetime.now().strftime("%Y-%m-%d"),
        "page": "0",
        "pagesize": "1",
    }
    raw = client._authorized_get(params)
    dat = raw.get("dat") if int(raw.get("err", -1)) == 0 else None
    if not isinstance(dat, dict) or not dat.get("row"):
        return {}
    titles = [t.get("title") if isinstance(t, dict) else str(t) for t in dat.get("title", [])]
    fields = dat["row"][0].get("field", [])
    out: dict[str, str] = {}
    for t, v in zip(titles, fields):
        if t and t not in out:
            out[t] = str(v)
    return _normalize_detail(out)


def poll_dess(
    client: DessMonitorClient,
    station: str,
    *,
    alerts_enabled: bool = True,
) -> tuple[dict[str, Any], DessMetrics, str]:
    device = client.resolve_device(station)
    raw_dat = client.query_last_data(device)
    metrics = parse_last_data(raw_dat)
    pn = str(device.get("pn", "") or "")
    energy = build_hataos_energy_payload(metrics)
    if metrics.input_voltage_v is None:
        # Сайт DESS іноді віддає порожню/неповну відповідь. Тоді build_hataos_energy_payload
        # підставляє заглушки (0V, 68%) — і раніше це давало хибне «Світло зникло!».
        # Такий цикл пропускаємо: JSON не чіпаємо, алерти не рахуємо.
        log.warning("DESS: у відповіді немає напруги мережі — пропускаю цикл (pars=%s)",
                    list((raw_dat.get("pars") or {}).keys()) if isinstance(raw_dat.get("pars"), dict) else None)
        return energy, metrics, pn
    est_soc: float | None = None
    load_pct: float | None = None
    try:
        prev = battery_soc.load_state()
        if not prev or prev.get("device_time") != metrics.device_time:
            try:
                detail = query_detail_row(client, device)
            except Exception:
                log.warning("DESS: детальні дані недоступні", exc_info=True)
                detail = {}
            load_pct = _to_float(detail.get("Load percentage"))
            if load_pct is None and metrics.load_watts is not None:
                # Модель віддає лише вати — рахуємо % від потужності з налаштувань.
                load_pct = round(metrics.load_watts / battery_soc.settings()["inverter_rated_w"] * 100.0, 1)
                detail["Load percentage"] = str(load_pct)
            est_soc = battery_soc.update(
                battery_v=metrics.battery_voltage_v,
                grid_v=metrics.input_voltage_v,
                device_time=metrics.device_time,
                detail=detail,
                voltage_soc=soc_from_voltage,
                grid_offline_v=GRID_OFFLINE_V,
                grid_lost_at=_load_alert_state().get("grid_lost_at"),
            )
            if metrics.input_voltage_v < GRID_OFFLINE_V and metrics.battery_voltage_v is not None:
                _log_outage_sample(metrics, load_pct, est_soc)
            # Подія «заряд завершено»: інвертор заряджав (струм > 1 A), а тепер струм ~0
            # при напрузі «повного» рівня і є світло.
            charge_now = _to_float(detail.get("Inverter charging current"))
            if (
                alerts_enabled
                and prev
                and prev.get("on_grid")
                and float(prev.get("charge_a") or 0) > 1.0
                and charge_now is not None
                and charge_now <= 1.0
                and (metrics.battery_voltage_v or 0) >= battery_soc.settings()["full_voltage"]
                and metrics.input_voltage_v >= GRID_OFFLINE_V
            ):
                msg = "🔋 АКБ заряджені на 100%."
                started = prev.get("charge_started_at")
                extra = _fmt_charge_duration(started)
                if extra:
                    msg += f"\n{extra}"
                _notify(msg, "battery_full")
        else:
            est_soc = float(prev["soc"])
    except Exception:
        log.exception("battery_soc")
    if est_soc is not None and isinstance(energy.get("battery"), dict):
        energy["battery"]["percent"] = int(round(est_soc))
        # Прогноз часу для віджета HataOS (те саме, що в «Статусі інвертора» в боті).
        try:
            st_now = battery_soc.load_state()
            on_grid_now = metrics.input_voltage_v >= GRID_OFFLINE_V
            eta: dict[str, Any] = {}
            if on_grid_now:
                ch = battery_soc.charge_hours_left(est_soc, _to_float(st_now.get("charge_a")), metrics.battery_voltage_v)
                if ch is not None:
                    eta = {"kind": "charge", "hours": round(ch, 3)}
                elif est_soc >= 100:
                    eta = {"kind": "full"}
            else:
                h = battery_soc.runtime_hours(est_soc)
                if h is not None:
                    eta = {"kind": "runtime", "hours": round(h, 3)}
            if "hours" in eta:
                eta["text"] = battery_soc.fmt_hours(eta["hours"])
                eta["until"] = (datetime.now() + timedelta(hours=eta["hours"])).strftime("%H:%M")
            if eta:
                energy["battery"]["eta"] = eta
        except Exception:
            log.exception("battery eta")
    persist_dess_energy_json(energy)
    if alerts_enabled:
        try:
            process_dess_alerts(energy, est_soc)
        except Exception:
            log.exception("process_dess_alerts")
    return energy, metrics, pn


def send_telegram(token: str, chat_id: str, text: str) -> None:
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    r = requests.post(
        url,
        json={
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        },
        timeout=30,
    )
    body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    if not r.ok or not (isinstance(body, dict) and body.get("ok")):
        raise RuntimeError(f"Telegram API: {r.status_code} {body}")


def _fmt_volts(v: float) -> str:
    x = float(v)
    if abs(x - round(x)) < 0.08:
        return str(int(round(x)))
    return f"{x:.1f}"


def fetch_grid_voltage_status_line_sync() -> str:
    """Рядок 220V для /status: дані інвертора DESS (без Wi-Fi)."""
    user = _env_clean("DESS_USER")
    password = _env_clean("DESS_PASS") or _env_clean("DESS_PASSWORD")
    station = _env_clean("DESS_STATION_ID")
    if not user or not password:
        log.warning("DESS: немає облікових даних — 220V невідомо")
        return "220V: Невідомо ⚠️"
    try:
        client = DessMonitorClient(user, password, timeout=60)
        device = client.resolve_device(station)
        raw_dat = client.query_last_data(device)
        m = parse_last_data(raw_dat)
    except Exception as exc:
        log.warning("DESS: не вдалося отримати дані для рядка 220V: %s", exc)
        return "220V: Невідомо ⚠️"
    gv = m.input_voltage_v
    if gv is None:
        return "220V: Невідомо ⚠️"
    if gv > 100.0:
        return "220V: Online ⚡"
    return "220V: Offline 🔋"


def format_inverter_admin_status(m: DessMetrics, detail: dict[str, str] | None = None) -> str:
    sep = "━━━━━━━━━━━━━━━"
    detail = detail or {}
    bv = m.battery_voltage_v
    gv = m.input_voltage_v
    on_grid = gv is not None and gv >= GRID_OFFLINE_V

    est = battery_soc.current_soc()
    if bv is None:
        batt_line = "⚡ АКБ: —"
    elif on_grid:
        if est is not None and est >= 100:
            batt_line = f"⚡ АКБ: повні ✅ ({_fmt_volts(bv)}V)"
        elif est is not None:
            batt_line = f"⚡ АКБ: ~{est}%, заряджається ({_fmt_volts(bv)}V)"
        else:
            batt_line = f"⚡ АКБ: {_fmt_volts(bv)}V — заряджається від мережі"
    else:
        pct = est if est is not None else soc_from_voltage(bv)
        batt_line = f"⚡ АКБ: ~{pct}% ({_fmt_volts(bv)}V)"

    if gv is None:
        grid_line = "🔌 Мережа: —"
    elif on_grid:
        grid_line = f"🔌 Мережа: {_fmt_volts(gv)}V ✅"
    else:
        grid_line = f"🔌 Мережа: немає ❌ ({_fmt_volts(gv)}V)"

    lines = ["🔋 Статус інвертора:", sep, batt_line, grid_line]

    load_pct = detail.get("Load percentage")
    if load_pct not in (None, "", "--"):
        lines.append(f"🏠 Навантаження: {load_pct}% від потужності інвертора")
    elif m.load_watts is not None:
        lines.append(f"🏠 Навантаження: {float(m.load_watts) / 1000.0:.1f} kW")

    charge_a = detail.get("Inverter charging current")
    if on_grid and charge_a not in (None, "", "--"):
        lines.append(f"🔄 Струм заряду: {charge_a} A")

    t_inv = detail.get("Machine temperature")
    t_ctrl = detail.get("Controller temperature")
    if t_inv not in (None, "", "--"):
        t_line = f"🌡 Температура інвертора: {t_inv}°C"
        if t_ctrl not in (None, "", "--"):
            t_line += f" (контролер {t_ctrl}°C)"
        lines.append(t_line)

    if bv is not None:
        if on_grid:
            ch = battery_soc.charge_hours_left(est, _to_float(charge_a), bv)
            if ch is not None:
                until = (datetime.now() + timedelta(hours=ch)).strftime("%H:%M")
                lines.append(f"🔋 До повного заряду приблизно {battery_soc.fmt_hours(ch)} (до ~{until})")
            h = battery_soc.runtime_hours(100.0)
            if h is not None:
                lines.append(f"⏳ Повних АКБ вистачить приблизно на {battery_soc.fmt_hours(h)} год")
        else:
            h = battery_soc.runtime_hours(est if est is not None else None)
            if h is not None:
                until = (datetime.now() + timedelta(hours=h)).strftime("%H:%M")
                lines.append(f"⏳ Інвертора стане приблизно на {battery_soc.fmt_hours(h)} (до ~{until})")
    # Годинник самого інвертора збитий (~5 год), тому показуємо наш час перевірки.
    lines.append(f"🕒 Перевірено: {datetime.now().strftime('%H:%M:%S %d.%m')}")
    return "\n".join(lines)


def fetch_inverter_status_for_admin() -> str:
    user = _env_clean("DESS_USER")
    password = _env_clean("DESS_PASS") or _env_clean("DESS_PASSWORD")
    station = _env_clean("DESS_STATION_ID")
    if not user or not password:
        raise RuntimeError("Інвертор не підключено. Впиши логін DESS у HataOS → Налаштування → Система")
    client = DessMonitorClient(user, password)
    device = client.resolve_device(station)
    metrics = parse_last_data(client.query_last_data(device))
    if metrics.input_voltage_v is None and metrics.battery_voltage_v is None:
        raise RuntimeError("Сайт DESS віддав порожні дані — спробуй ще раз за хвилину")
    try:
        detail = query_detail_row(client, device)
    except Exception:
        log.warning("DESS: детальні дані (температура) недоступні", exc_info=True)
        detail = {}
    return format_inverter_admin_status(metrics, detail)


def _env_clean(key: str, default: str = "") -> str:
    v = os.getenv(key, default).strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        return v[1:-1].strip()
    return v


def main() -> int:
    ap = argparse.ArgumentParser(description="DESS -> HataOS JSON + alert-only Telegram")
    ap.add_argument("--once", action="store_true", help="single poll and exit")
    args = ap.parse_args()

    user = _env_clean("DESS_USER")
    password = _env_clean("DESS_PASS") or _env_clean("DESS_PASSWORD")
    station = _env_clean("DESS_STATION_ID")

    if not user or not password:
        log.warning("Логін DESS не задано (HataOS → Налаштування → Система) — моніторинг інвертора вимкнено.")
        if args.once:
            return 1
        # Не виходимо: після збереження налаштувань сервіс перезапустять із HataOS.
        while True:
            time.sleep(3600)

    client = DessMonitorClient(user, password)

    def cycle(*, alerts_enabled: bool = True) -> DessMetrics:
        _energy, metrics, pn = poll_dess(client, station, alerts_enabled=alerts_enabled)
        log.info(
            "DESS poll OK pn=%s grid=%sV batt=%sV device_time=%s",
            pn or "?",
            metrics.input_voltage_v,
            metrics.battery_voltage_v,
            metrics.device_time,
        )
        return metrics

    if args.once:
        try:
            cycle(alerts_enabled=False)
        except Exception as exc:
            log.exception("Poll failed: %s", exc)
            return 1
        return 0

    log.info(
        "DESS monitor запущено: опитування кожні %s с, попередження про застарілі дані після %s хв",
        POLL_INTERVAL_SEC,
        STALE_ALERT_MIN,
    )
    # Свіжість даних: час останньої зміни device_time (годинник інвертора може бути збитий —
    # тому дивимось не на значення, а на те, чи воно змінюється).
    last_device_time: str | None = None
    last_fresh_at = time.monotonic()
    while True:
        try:
            metrics = cycle()
            if metrics.device_time and metrics.device_time != last_device_time:
                last_device_time = metrics.device_time
                last_fresh_at = time.monotonic()
        except Exception as exc:
            log.exception("Poll failed: %s", exc)
            # Після збою — нова авторизація (токен міг протухнути).
            client._auth = None
        try:
            idle_min = (time.monotonic() - last_fresh_at) / 60.0
            process_stale_alert(idle_min if idle_min >= STALE_ALERT_MIN else None)
        except Exception:
            log.exception("process_stale_alert")
        time.sleep(POLL_INTERVAL_SEC)


if __name__ == "__main__":
    sys.exit(main())
