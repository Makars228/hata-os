#!/usr/bin/env python3
# -*- coding: utf-8 -*-
from __future__ import annotations

import json
import time
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from typing import Any

from config import DESS_ALERT_STATE_FILE, DESS_ENERGY_JSON_FILE
from dess_hataos_telegram import (
    DessMonitorClient,
    _env_clean,
    build_hataos_energy_payload,
    parse_last_data,
    process_dess_alerts,
)


def _now() -> str:
    return datetime.now().strftime("%H:%M:%S")


def _log(msg: str) -> None:
    print(f"[{_now()}] {msg}", flush=True)


def _write_energy(energy: dict[str, Any]) -> None:
    path = Path(DESS_ENERGY_JSON_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "updated_at": datetime.now().replace(microsecond=0).isoformat(),
        "energy": energy,
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _make_base_energy() -> dict[str, Any]:
    return {
        "grid": {"is_online": True, "voltage_v": 230.0, "lost_at": None},
        "battery": {"percent": 100, "voltage_v": 27.0},
        "load": {"watts": 300},
        "voltage_history": [],
        "source": {"station_id": _env_clean("DESS_STATION_ID"), "device_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S")},
    }


def _try_fetch_real_energy() -> dict[str, Any] | None:
    user = _env_clean("DESS_USER")
    password = _env_clean("DESS_PASS") or _env_clean("DESS_PASSWORD")
    station = _env_clean("DESS_STATION_ID")
    if not user or not password:
        return None
    try:
        client = DessMonitorClient(user, password)
        device = client.resolve_device(station)
        raw_dat = client.query_last_data(device)
        metrics = parse_last_data(raw_dat)
        return build_hataos_energy_payload(metrics)
    except Exception:
        return None


def _load_alert_state() -> dict[str, Any]:
    p = Path(DESS_ALERT_STATE_FILE)
    if not p.is_file():
        return {}
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def main() -> int:
    energy_path = Path(DESS_ENERGY_JSON_FILE)
    backup_raw = energy_path.read_text(encoding="utf-8") if energy_path.is_file() else None

    base = _try_fetch_real_energy() or _make_base_energy()
    _log(f"Base energy prepared: grid={base['grid'].get('voltage_v')}V battery={base['battery'].get('voltage_v')}V")

    try:
        stage1 = deepcopy(base)
        stage1["grid"]["voltage_v"] = 0.0
        stage1["grid"]["is_online"] = False
        _write_energy(stage1)
        process_dess_alerts(stage1)
        _log("Stage 1 (30s): grid.voltage_v = 0.0 -> очікується '🔌 Світло зникло!'")
        time.sleep(30)

        stage2 = deepcopy(stage1)
        stage2["battery"]["voltage_v"] = 25.4
        _write_energy(stage2)
        process_dess_alerts(stage2)
        _log("Stage 2 (30s): battery.voltage_v = 25.4 -> очікується поріг < 25.5V")
        time.sleep(30)

        restore = _try_fetch_real_energy() or deepcopy(base)
        if not _try_fetch_real_energy():
            restore["grid"]["voltage_v"] = 230.0
            restore["grid"]["is_online"] = True
            restore["battery"]["voltage_v"] = max(26.5, float(restore["battery"].get("voltage_v") or 27.0))
        _write_energy(restore)
        process_dess_alerts(restore)
        _log("Restore: real/fallback energy written -> очікується '✅ Світло є!'")

    finally:
        if backup_raw is not None:
            energy_path.write_text(backup_raw, encoding="utf-8")
            _log("Original dess_energy.json content restored from backup.")

    state = _load_alert_state()
    _log(f"Final alert state: {state}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
