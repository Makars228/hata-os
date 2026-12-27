# -*- coding: utf-8 -*-
"""Опитування SmartESS / DESS кожні N секунд, запис у energy_data, сповіщення Telegram про зникнення 220В."""
from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

from aiogram import Bot

from config import (
    ADMIN_ID,
    POWER_WIFI_STATE_FILE,
    SMARTESS_API_BASE,
    SMARTESS_DESS_DATA_URL,
    SMARTESS_ENABLED,
    SMARTESS_LOGIN,
    SMARTESS_PASSWORD,
    SMARTESS_POLL_INTERVAL_SEC,
    SMARTESS_NOTIFY_STATE_FILE,
)
from integrations.energy import SmartESSClient
from storage import energy_data

logger = logging.getLogger(__name__)
_notify_path = Path(SMARTESS_NOTIFY_STATE_FILE)


def _load_last_grid_present() -> bool | None:
    try:
        if not _notify_path.is_file():
            return None
        data = json.loads(_notify_path.read_text(encoding="utf-8"))
        if "last_grid_present" in data:
            return bool(data["last_grid_present"])
    except (OSError, json.JSONDecodeError, TypeError):
        pass
    return None


def _save_last_grid_present(value: bool) -> None:
    try:
        _notify_path.parent.mkdir(parents=True, exist_ok=True)
        _notify_path.write_text(
            json.dumps({"last_grid_present": value}, ensure_ascii=False),
            encoding="utf-8",
        )
    except OSError:
        pass


def _merge_into_power_state_file(v_ac: float | None, soc: float | None, p_load: float | None) -> None:
    """Дописує у power_wifi_state.json поля для сумісності (не чіпає power_lost_at)."""
    path = Path(POWER_WIFI_STATE_FILE)
    try:
        payload: dict = {}
        if path.is_file():
            raw = path.read_text(encoding="utf-8").strip()
            if raw:
                payload = json.loads(raw)
        if not isinstance(payload, dict):
            payload = {}
        if v_ac is not None:
            payload["grid_voltage"] = float(v_ac)
        if soc is not None:
            payload["battery_percent"] = float(soc)
        if p_load is not None:
            payload["load_watts"] = float(p_load)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        pass


async def smartess_monitor_loop(bot: Bot) -> None:
    if not SMARTESS_ENABLED:
        return

    client = SmartESSClient(
        SMARTESS_LOGIN,
        SMARTESS_PASSWORD,
        api_base=SMARTESS_API_BASE,
        dess_data_url=SMARTESS_DESS_DATA_URL,
    )
    last_present = _load_last_grid_present()

    while True:
        try:
            st = await asyncio.to_thread(client.get_status)
            if st is None:
                await asyncio.sleep(SMARTESS_POLL_INTERVAL_SEC)
                continue

            d = st.as_dict()
            v = d.get("v_ac_input")
            soc = d.get("soc")
            p_load = d.get("p_load")

            energy_data.insert_sample(v, soc, p_load, raw=d)
            _merge_into_power_state_file(
                float(v) if v is not None else None,
                float(soc) if soc is not None else None,
                float(p_load) if p_load is not None else None,
            )

            grid_present = v is not None and float(v) > 30.0

            if last_present is None:
                last_present = grid_present
                _save_last_grid_present(grid_present)
            else:
                if last_present and not grid_present:
                    soc_txt = int(round(float(soc))) if soc is not None else "—"
                    try:
                        await bot.send_message(
                            ADMIN_ID,
                            f"💡 Світло пропало! Заряд АКБ: {soc_txt}%",
                        )
                    except Exception:
                        pass
                elif (not last_present) and grid_present:
                    try:
                        await bot.send_message(
                            ADMIN_ID,
                            "🔋 Мережа активна. Йде зарядка",
                        )
                    except Exception:
                        pass
                last_present = grid_present
                _save_last_grid_present(grid_present)

        except Exception:
            pass

        await asyncio.sleep(SMARTESS_POLL_INTERVAL_SEC)
