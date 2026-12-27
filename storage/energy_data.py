# -*- coding: utf-8 -*-
"""SQLite: знімки енергосистеми (SmartESS) для дашборду та історії напруги."""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

from config import ENERGY_DB_PATH


def _connect() -> sqlite3.Connection:
    Path(ENERGY_DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(ENERGY_DB_PATH, timeout=10)
    conn.execute("PRAGMA journal_mode=WAL;")
    return conn


def ensure_energy_db() -> None:
    with _connect() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS energy_data (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts INTEGER NOT NULL,
                v_ac_input REAL,
                soc REAL,
                p_load REAL,
                raw_json TEXT
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_energy_ts ON energy_data(ts)")


def insert_sample(
    v_ac_input: float | None,
    soc: float | None,
    p_load: float | None,
    raw: dict[str, Any] | None = None,
) -> None:
    ensure_energy_db()
    raw_txt = json.dumps(raw, ensure_ascii=False) if raw is not None else None
    ts = int(time.time())
    with _connect() as conn:
        conn.execute(
            "INSERT INTO energy_data (ts, v_ac_input, soc, p_load, raw_json) VALUES (?, ?, ?, ?, ?)",
            (ts, v_ac_input, soc, p_load, raw_txt),
        )


def get_latest_sample(max_age_sec: int = 180) -> dict[str, Any] | None:
    ensure_energy_db()
    cutoff = int(time.time()) - max(30, int(max_age_sec))
    with _connect() as conn:
        row = conn.execute(
            "SELECT ts, v_ac_input, soc, p_load FROM energy_data WHERE ts >= ? ORDER BY ts DESC LIMIT 1",
            (cutoff,),
        ).fetchone()
    if not row:
        return None
    ts, v, s, p = row
    return {
        "ts": int(ts),
        "v_ac_input": v,
        "soc": s,
        "p_load": p,
    }


def get_voltage_history(limit: int = 24) -> list[float]:
    ensure_energy_db()
    lim = max(1, min(int(limit), 200))
    with _connect() as conn:
        rows = conn.execute(
            "SELECT v_ac_input FROM energy_data ORDER BY ts DESC LIMIT ?",
            (lim,),
        ).fetchall()
    out: list[float] = []
    for (v,) in reversed(rows):
        if v is not None:
            try:
                out.append(round(float(v), 1))
            except (TypeError, ValueError):
                continue
    return out
