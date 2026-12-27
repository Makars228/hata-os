#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Тимчасова перевірка зв'язку зі SmartESS / DESS.
Запуск з кореня проєкту: python3 test_energy.py
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import requests

_ROOT = Path(__file__).resolve().parent
try:
    from dotenv import load_dotenv

    load_dotenv(_ROOT / ".env")
except ImportError:
    pass

# Не імпортуємо config.py — там обов'язковий HATA_PASSWORD; для тесту достатньо .env
SMARTESS_DESS_DATA_URL = os.getenv("SMARTESS_DESS_DATA_URL", "").strip()
SMARTESS_LOGIN = os.getenv("SMARTESS_LOGIN", "").strip()
SMARTESS_PASSWORD = os.getenv("SMARTESS_PASSWORD", "").strip()
SMARTESS_API_BASE = os.getenv("SMARTESS_API_BASE", "https://smart-ess.net/api/v1").strip().rstrip("/")

from integrations.energy import SmartESSClient


def _mask(s: str, show: int = 2) -> str:
    if not s:
        return "(порожньо)"
    if len(s) <= show * 2:
        return "***"
    return s[:show] + "…" + s[-show:]


def _print_response(label: str, r: requests.Response) -> None:
    print(f"\n--- {label} ---")
    print(f"HTTP {r.status_code}")
    txt = r.text
    if len(txt) > 12000:
        print(txt[:12000] + "\n… [обрізано, загалом символів: %d]" % len(txt))
    else:
        print(txt)
    try:
        j = r.json()
        print("--- як JSON (pretty) ---")
        print(json.dumps(j, ensure_ascii=False, indent=2)[:8000])
    except (ValueError, TypeError):
        print("(тіло не JSON)")


def diagnose_dess(url: str) -> None:
    sess = requests.Session()
    sess.headers.setdefault("User-Agent", "HataBot-test_energy/1.0")
    try:
        r = sess.get(url, timeout=25)
        _print_response("GET SMARTESS_DESS_DATA_URL", r)
    except requests.RequestException as e:
        print("Помилка запиту DESS:", e)


def diagnose_rest(api_base: str, login: str, password: str) -> None:
    sess = requests.Session()
    sess.headers.setdefault("User-Agent", "HataBot-test_energy/1.0")
    url = f"{api_base.rstrip('/')}/login"
    payloads = (
        {"login": login, "password": password},
        {"username": login, "password": password},
        {"account": login, "password": password},
        {"phone": login, "password": password},
    )
    for i, body in enumerate(payloads, 1):
        try:
            r = sess.post(url, json=body, timeout=25)
            _print_response(f"POST login (варіант {i}: {list(body.keys())[0]})", r)
            if r.ok:
                try:
                    data = r.json()
                    token = None
                    if isinstance(data, dict):
                        token = (
                            data.get("token")
                            or data.get("access_token")
                            or (data.get("data") or {}).get("token")
                            or (data.get("data") or {}).get("access_token")
                        )
                    if token:
                        print("\n>>> Отримано token, пробуємо GET статусу…")
                        headers = {"Authorization": f"Bearer {token}"}
                        for p in (
                            "/device/status",
                            "/inverter/status",
                            "/station/realtime",
                            "/user/device/realtime",
                        ):
                            u = f"{api_base.rstrip('/')}{p}"
                            try:
                                gr = sess.get(u, headers=headers, timeout=25)
                                _print_response(f"GET {p}", gr)
                            except requests.RequestException as e:
                                print(f"GET {p} помилка:", e)
                        break
                except (ValueError, TypeError):
                    pass
        except requests.RequestException as e:
            print(f"POST login варіант {i} помилка:", e)


def main() -> None:
    print("=== Перевірка SmartESS ===")
    print(f"SMARTESS_DESS_DATA_URL: {'(задано)' if SMARTESS_DESS_DATA_URL else '(немає)'}")
    if SMARTESS_DESS_DATA_URL:
        print(f"  префікс URL: {SMARTESS_DESS_DATA_URL[:80]}…")
    print(f"SMARTESS_API_BASE: {SMARTESS_API_BASE}")
    print(f"SMARTESS_LOGIN: {_mask(SMARTESS_LOGIN)}")
    print(f"SMARTESS_PASSWORD: {_mask(SMARTESS_PASSWORD)}")

    client = SmartESSClient(
        SMARTESS_LOGIN,
        SMARTESS_PASSWORD,
        api_base=SMARTESS_API_BASE,
        dess_data_url=SMARTESS_DESS_DATA_URL,
    )

    print("\n--- get_status() через SmartESSClient ---")
    try:
        st = client.get_status()
    except Exception as e:
        print("Виняток у get_status():", repr(e))
        st = None

    if st is not None:
        d = st.as_dict()
        print("УСПІХ. Показники:")
        print(f"  v_ac_input (напруга мережі, В): {d.get('v_ac_input')}")
        print(f"  soc (заряд АКБ, %):           {d.get('soc')}")
        print(f"  p_load (навантаження, Вт):    {d.get('p_load')}")
        return

    print("get_status() повернув None — дивись діагностику нижче.\n")

    if SMARTESS_DESS_DATA_URL:
        diagnose_dess(SMARTESS_DESS_DATA_URL)
    else:
        if not SMARTESS_LOGIN or not SMARTESS_PASSWORD:
            print("Немає SMARTESS_DESS_DATA_URL і не задані логін/пароль — додай у .env.")
            return
        diagnose_rest(SMARTESS_API_BASE, SMARTESS_LOGIN, SMARTESS_PASSWORD)


if __name__ == "__main__":
    main()
