# -*- coding: utf-8 -*-
"""
Інтеграція з хмарою SmartESS / DESS Monitor через HTTP (без pip-пакета).

Рекомендовано в .env:
  SMARTESS_DESS_DATA_URL — повний GET-URL з браузера (Network → querySPDeviceLastData),
    як у Home Assistant dessmonitor.
  або
  SMARTESS_LOGIN / SMARTESS_PASSWORD + SMARTESS_API_BASE (експериментально для smart-ess.net).

Плейсхолдери логіна в документації: заміни на реальні значення в .env.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import requests


@dataclass
class EnergyStatus:
    v_ac_input: float | None
    soc: float | None
    p_load: float | None

    def as_dict(self) -> dict[str, float | None]:
        return {
            "v_ac_input": self.v_ac_input,
            "soc": self.soc,
            "p_load": self.p_load,
        }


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


def _parse_dess_pars(pars: dict[str, Any]) -> EnergyStatus:
    """Розбір відповіді querySPDeviceLastData (поля gd_, bt_, by_, sy_)."""
    v_ac: float | None = None
    soc: float | None = None
    p_load: float | None = None

    def scan_rows(rows: list[Any], *, want_v: bool = False, want_soc: bool = False, want_load: bool = False) -> None:
        nonlocal v_ac, soc, p_load
        for item in rows or []:
            if not isinstance(item, dict):
                continue
            par = (item.get("par") or "").strip()
            low = par.lower()
            unit = item.get("unit")
            fv = _to_float(item.get("val"))
            if fv is None:
                continue
            if want_v and v_ac is None:
                if ("grid" in low or "eps" in low or "mains" in low) and "volt" in low:
                    v_ac = fv
                elif low.endswith("grid voltage") or "l1 voltage" in low:
                    v_ac = fv
            if want_soc and soc is None:
                if "soc" in low or low == "battery capacity":
                    soc = fv
                elif "battery" in low and ("soc" in low or "%" in str(unit or "")):
                    soc = fv
            if want_load and p_load is None:
                if "load" in low and "power" in low:
                    p_load = _power_to_watts(fv, str(unit) if unit else None)
                elif "total" in low and "load" in low and "power" in low:
                    p_load = _power_to_watts(fv, str(unit) if unit else None)

    gd = pars.get("gd_") if isinstance(pars.get("gd_"), list) else []
    bt = pars.get("bt_") if isinstance(pars.get("bt_"), list) else []
    by_ = pars.get("by_") if isinstance(pars.get("by_"), list) else []
    sy = pars.get("sy_") if isinstance(pars.get("sy_"), list) else []

    scan_rows(gd, want_v=True)
    scan_rows(bt, want_soc=True)
    scan_rows(sy, want_soc=True, want_v=True, want_load=True)
    scan_rows(by_, want_load=True)
    if v_ac is None:
        scan_rows(sy, want_v=True)
    if soc is None:
        scan_rows(gd, want_soc=True)
    if p_load is None:
        scan_rows(bt, want_load=True)

    return EnergyStatus(v_ac_input=v_ac, soc=soc, p_load=p_load)


def _parse_dess_body(data: dict[str, Any]) -> EnergyStatus | None:
    if not isinstance(data, dict):
        return None
    err = data.get("err")
    if err not in (0, "0", None):
        return None
    dat = data.get("dat")
    if not isinstance(dat, dict):
        return None
    pars = dat.get("pars")
    if not isinstance(pars, dict):
        return None
    return _parse_dess_pars(pars)


class SmartESSClient:
    """
    Клієнт SmartESS / DESS Monitor.

    Якщо задано ``dess_data_url`` — виконується лише GET цього URL (як у додатку).
    Інакше спроба POST ``{api_base}/login`` і GET статусу з типових шляхів.
    """

    def __init__(
        self,
        login: str,
        password: str,
        *,
        api_base: str = "https://smart-ess.net/api/v1",
        dess_data_url: str = "",
        timeout: int = 60,
    ) -> None:
        self.login = (login or "").strip()
        self.password = (password or "").strip()
        self.api_base = (api_base or "").strip().rstrip("/")
        self.dess_data_url = (dess_data_url or "").strip()
        self.timeout = timeout
        self._session = requests.Session()
        self._session.headers.setdefault(
            "User-Agent",
            "HataBot-SmartESS/1.0 (compatible; direct HTTP)",
        )
        self._auth_token: str | None = None

    def login(self) -> bool:
        if self.dess_data_url:
            return True
        if not self.api_base or not self.login or not self.password:
            return False
        url = f"{self.api_base}/login"
        payloads: tuple[dict[str, str], ...] = (
            {"login": self.login, "password": self.password},
            {"username": self.login, "password": self.password},
            {"account": self.login, "password": self.password},
            {"phone": self.login, "password": self.password},
        )
        for body in payloads:
            try:
                r = self._session.post(url, json=body, timeout=self.timeout)
                if not r.ok:
                    continue
                data = r.json()
                if not isinstance(data, dict):
                    continue
                token = (
                    data.get("token")
                    or data.get("access_token")
                    or (data.get("data") or {}).get("token")
                    or (data.get("data") or {}).get("access_token")
                )
                if token:
                    self._auth_token = str(token)
                    return True
            except (requests.RequestException, ValueError, TypeError):
                continue
        return False

    def _fetch_dess_url(self) -> EnergyStatus | None:
        try:
            r = self._session.get(self.dess_data_url, timeout=self.timeout)
            r.raise_for_status()
            data = r.json()
            return _parse_dess_body(data)
        except (requests.RequestException, ValueError, TypeError):
            return None

    def _fetch_rest_status(self) -> EnergyStatus | None:
        if not self._auth_token:
            return None
        paths = (
            "/device/status",
            "/inverter/status",
            "/station/realtime",
            "/user/device/realtime",
        )
        headers = {"Authorization": f"Bearer {self._auth_token}"}
        for p in paths:
            try:
                r = self._session.get(
                    f"{self.api_base}{p}",
                    headers=headers,
                    timeout=self.timeout,
                )
                if not r.ok:
                    continue
                data = r.json()
                if not isinstance(data, dict):
                    continue
                d = data.get("data", data)
                v = _to_float(d.get("v_ac_input") or d.get("grid_voltage") or d.get("vac") or d.get("vGrid"))
                soc = _to_float(d.get("soc") or d.get("battery_soc") or d.get("batterySoc"))
                pl = _to_float(d.get("p_load") or d.get("load_power") or d.get("loadPower") or d.get("pload"))
                if v is not None or soc is not None or pl is not None:
                    return EnergyStatus(v_ac_input=v, soc=soc, p_load=pl)
            except (requests.RequestException, ValueError, TypeError):
                continue
        return None

    def get_status(self) -> EnergyStatus | None:
        try:
            if self.dess_data_url:
                return self._fetch_dess_url()
            if not self._auth_token and not self.login():
                return None
            return self._fetch_rest_status()
        except (requests.RequestException, ValueError, TypeError):
            return None
