# -*- coding: utf-8 -*-
"""Авто-щоденник: пробіг, ТО (за км), заправки. Окрема SQLite-база data/car.db.

Не пов'язано з журналами витрат (storage/journals.py).
Використовується і ботом, і HataOS (обидва контейнери бачать /app/data).
"""
from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from config import PACKAGE_ROOT

DB_PATH = PACKAGE_ROOT / "data" / "car.db"

# Статус ТО за відсотком залишку інтервалу (тільки км).
GREEN_FROM_PCT = 50.0   # 100..50% → зелений
YELLOW_FROM_PCT = 30.0  # 50..30% → жовтий, нижче → червоний (і прострочено теж)

DEFAULT_FUEL = "А-95"
FUEL_TYPES = ("А-95", "А-92", "ДП", "Газ")

# Стартові пункти ТО: назва, інтервал км, пробіг останньої заміни (0 = ще невідомо).
_SEED_SERVICE = [("Масло двигуна", 7000, 0)]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS mileage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    km INTEGER NOT NULL,
    source TEXT NOT NULL DEFAULT 'manual'
);
CREATE TABLE IF NOT EXISTS fuel (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    date TEXT NOT NULL,
    liters REAL NOT NULL,
    amount REAL NOT NULL,
    fuel_type TEXT NOT NULL,
    receipt_no TEXT,
    source TEXT NOT NULL DEFAULT 'manual',
    created_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS fuel_receipt_uq ON fuel(receipt_no) WHERE receipt_no IS NOT NULL;
CREATE TABLE IF NOT EXISTS service_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    interval_km INTEGER NOT NULL,
    last_km INTEGER NOT NULL,
    last_date TEXT
);
CREATE TABLE IF NOT EXISTS service_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id INTEGER NOT NULL,
    km INTEGER NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS kv (
    key TEXT PRIMARY KEY,
    value TEXT
);
"""


def _now_iso() -> str:
    return datetime.now().replace(microsecond=0).isoformat(sep=" ")


def _connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def ensure_db() -> None:
    fresh = not DB_PATH.exists()
    with closing(_connect()) as conn, conn:
        conn.executescript(_SCHEMA)
        has_items = conn.execute("SELECT COUNT(*) FROM service_items").fetchone()[0]
        if not has_items:
            for name, interval, last_km in _SEED_SERVICE:
                conn.execute(
                    "INSERT INTO service_items(name, interval_km, last_km, last_date) VALUES (?,?,?,NULL)",
                    (name, interval, last_km),
                )
    if fresh:
        try:
            DB_PATH.chmod(0o666)
        except OSError:
            pass


# ---------------------------------------------------------------- kv

def kv_get(key: str) -> str | None:
    ensure_db()
    with closing(_connect()) as conn:
        row = conn.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
    return row["value"] if row else None


def kv_set(key: str, value: str | None) -> None:
    ensure_db()
    with closing(_connect()) as conn, conn:
        if value is None:
            conn.execute("DELETE FROM kv WHERE key=?", (key,))
        else:
            conn.execute(
                "INSERT INTO kv(key, value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )


# ---------------------------------------------------------------- mileage

def last_mileage() -> dict[str, Any] | None:
    ensure_db()
    with closing(_connect()) as conn:
        row = conn.execute("SELECT * FROM mileage ORDER BY id DESC LIMIT 1").fetchone()
    return dict(row) if row else None


def current_km() -> int | None:
    m = last_mileage()
    return int(m["km"]) if m else None


def check_mileage(km: int) -> str | None:
    """Повертає текст попередження, якщо значення підозріле, інакше None."""
    if km <= 0 or km > 3_000_000:
        return "Схоже на помилку: неможливе значення пробігу."
    last = last_mileage()
    if not last:
        return None
    prev = int(last["km"])
    if km < prev:
        return f"Новий пробіг менший за останній ({fmt_km(prev)})."
    try:
        prev_dt = datetime.fromisoformat(last["created_at"])
        days = max(1.0, (datetime.now() - prev_dt).total_seconds() / 86400)
    except ValueError:
        days = 1.0
    jump = km - prev
    if jump > max(3000, 1000 * days):
        return f"Дуже великий стрибок: +{fmt_km(jump)} з останнього запису ({fmt_km(prev)})."
    return None


def add_mileage(km: int, source: str = "manual") -> int:
    ensure_db()
    with closing(_connect()) as conn, conn:
        cur = conn.execute(
            "INSERT INTO mileage(created_at, km, source) VALUES (?,?,?)",
            (_now_iso(), int(km), source),
        )
        # Перший пробіг — точка відліку для пунктів, де заміна ще не вказана (потім можна виправити).
        conn.execute("UPDATE service_items SET last_km=? WHERE last_km=0", (int(km),))
        return int(cur.lastrowid)


def list_mileage(limit: int = 20) -> list[dict[str, Any]]:
    ensure_db()
    with closing(_connect()) as conn:
        rows = conn.execute("SELECT * FROM mileage ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


def delete_mileage(entry_id: int) -> bool:
    ensure_db()
    with closing(_connect()) as conn, conn:
        cur = conn.execute("DELETE FROM mileage WHERE id=?", (int(entry_id),))
        return cur.rowcount > 0


def mileage_entered_within(days: float) -> bool:
    last = last_mileage()
    if not last:
        return False
    try:
        dt = datetime.fromisoformat(last["created_at"])
    except ValueError:
        return False
    return datetime.now() - dt < timedelta(days=days)


# ---------------------------------------------------------------- service (ТО)

def _status(item: dict[str, Any], km_now: int | None) -> dict[str, Any]:
    interval = int(item["interval_km"])
    next_km = int(item["last_km"]) + interval
    base = km_now if km_now is not None else int(item["last_km"])
    left = next_km - base
    pct = (left / interval * 100.0) if interval > 0 else 0.0
    if pct >= GREEN_FROM_PCT:
        color, emoji = "green", "🟢"
    elif pct >= YELLOW_FROM_PCT:
        color, emoji = "yellow", "🟡"
    else:
        color, emoji = "red", "🔴"
    return {
        **item,
        "next_km": next_km,
        "left_km": left,
        "pct": round(max(0.0, min(100.0, pct)), 1),
        "color": color,
        "emoji": emoji,
        "overdue": left < 0,
        "known_km": km_now is not None,
    }


def service_status() -> list[dict[str, Any]]:
    ensure_db()
    km_now = current_km()
    with closing(_connect()) as conn:
        rows = conn.execute("SELECT * FROM service_items ORDER BY id").fetchall()
    return [_status(dict(r), km_now) for r in rows]


def get_service_item(item_id: int) -> dict[str, Any] | None:
    for it in service_status():
        if int(it["id"]) == int(item_id):
            return it
    return None


def mark_service_done(item_id: int, km: int) -> dict[str, Any] | None:
    ensure_db()
    with closing(_connect()) as conn, conn:
        cur = conn.execute(
            "UPDATE service_items SET last_km=?, last_date=? WHERE id=?",
            (int(km), date.today().isoformat(), int(item_id)),
        )
        if cur.rowcount == 0:
            return None
        conn.execute(
            "INSERT INTO service_log(item_id, km, created_at) VALUES (?,?,?)",
            (int(item_id), int(km), _now_iso()),
        )
    return get_service_item(item_id)


def update_service_item(item_id: int, interval_km: int | None = None, last_km: int | None = None) -> bool:
    ensure_db()
    sets, args = [], []
    if interval_km is not None:
        sets.append("interval_km=?")
        args.append(int(interval_km))
    if last_km is not None:
        sets.append("last_km=?")
        args.append(int(last_km))
    if not sets:
        return False
    args.append(int(item_id))
    with closing(_connect()) as conn, conn:
        cur = conn.execute(f"UPDATE service_items SET {', '.join(sets)} WHERE id=?", args)
        return cur.rowcount > 0


def service_log(limit: int = 20) -> list[dict[str, Any]]:
    ensure_db()
    with closing(_connect()) as conn:
        rows = conn.execute(
            "SELECT l.*, i.name FROM service_log l LEFT JOIN service_items i ON i.id=l.item_id "
            "ORDER BY l.id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


# ---------------------------------------------------------------- fuel

class DuplicateReceipt(Exception):
    pass


def add_fuel(
    date_iso: str,
    liters: float,
    amount: float,
    fuel_type: str = DEFAULT_FUEL,
    receipt_no: str | None = None,
    source: str = "manual",
) -> int:
    ensure_db()
    if liters <= 0 or amount <= 0:
        raise ValueError("Літри і сума мають бути більші за 0.")
    date.fromisoformat(date_iso)  # валідація
    with closing(_connect()) as conn, conn:
        try:
            cur = conn.execute(
                "INSERT INTO fuel(date, liters, amount, fuel_type, receipt_no, source, created_at) "
                "VALUES (?,?,?,?,?,?,?)",
                (date_iso, round(float(liters), 2), round(float(amount), 2),
                 fuel_type or DEFAULT_FUEL, receipt_no or None, source, _now_iso()),
            )
        except sqlite3.IntegrityError as exc:
            raise DuplicateReceipt(receipt_no or "") from exc
        return int(cur.lastrowid)


def receipt_exists(receipt_no: str | None) -> bool:
    if not receipt_no:
        return False
    ensure_db()
    with closing(_connect()) as conn:
        row = conn.execute("SELECT 1 FROM fuel WHERE receipt_no=?", (receipt_no,)).fetchone()
    return row is not None


def update_fuel(entry_id: int, date_iso: str, liters: float, amount: float, fuel_type: str) -> bool:
    ensure_db()
    if liters <= 0 or amount <= 0:
        raise ValueError("Літри і сума мають бути більші за 0.")
    date.fromisoformat(date_iso)
    with closing(_connect()) as conn, conn:
        cur = conn.execute(
            "UPDATE fuel SET date=?, liters=?, amount=?, fuel_type=? WHERE id=?",
            (date_iso, round(float(liters), 2), round(float(amount), 2), fuel_type, int(entry_id)),
        )
        return cur.rowcount > 0


def delete_fuel(entry_id: int) -> bool:
    ensure_db()
    with closing(_connect()) as conn, conn:
        cur = conn.execute("DELETE FROM fuel WHERE id=?", (int(entry_id),))
        return cur.rowcount > 0


def _fuel_row(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    d["price_per_liter"] = round(d["amount"] / d["liters"], 2) if d["liters"] else None
    return d


def list_fuel(limit: int = 50) -> list[dict[str, Any]]:
    ensure_db()
    with closing(_connect()) as conn:
        rows = conn.execute("SELECT * FROM fuel ORDER BY date DESC, id DESC LIMIT ?", (limit,)).fetchall()
    return [_fuel_row(r) for r in rows]


def fuel_month_stats(year: int, month: int) -> dict[str, Any]:
    ensure_db()
    prefix = f"{year:04d}-{month:02d}-"
    with closing(_connect()) as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS n, COALESCE(SUM(liters),0) AS liters, COALESCE(SUM(amount),0) AS amount "
            "FROM fuel WHERE date LIKE ?",
            (prefix + "%",),
        ).fetchone()
    return {"count": int(row["n"]), "liters": round(row["liters"], 2), "amount": round(row["amount"], 2)}


# ---------------------------------------------------------------- formatting

def fmt_km(km: int | float) -> str:
    return f"{int(km):,}".replace(",", " ") + " км"


def fmt_money(v: float) -> str:
    return f"{v:,.2f}".replace(",", " ")


def fmt_date(iso: str) -> str:
    try:
        return date.fromisoformat(iso[:10]).strftime("%d.%m.%Y")
    except ValueError:
        return iso


def service_lines() -> list[str]:
    lines = []
    for it in service_status():
        if not it["known_km"]:
            lines.append(f"⚪ {it['name']} — наступна заміна на {fmt_km(it['next_km'])} (впиши пробіг)")
        elif it["overdue"]:
            lines.append(f"{it['emoji']} {it['name']} — прострочено на {fmt_km(-it['left_km'])} (було на {fmt_km(it['next_km'])})")
        else:
            lines.append(f"{it['emoji']} {it['name']} — лишилось {fmt_km(it['left_km'])} (до {fmt_km(it['next_km'])})")
    return lines


def fuel_line(f: dict[str, Any]) -> str:
    ppl = f.get("price_per_liter")
    ppl_s = f" ({ppl:.2f} грн/л)" if ppl else ""
    return f"{fmt_date(f['date'])} — {f['liters']:.2f} л · {fmt_money(f['amount'])} грн · {f['fuel_type']}{ppl_s}"
