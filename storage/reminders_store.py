# -*- coding: utf-8 -*-
"""JSON-сховище нагадувань."""
from __future__ import annotations

import json
import secrets
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from config import USER2_ID
from storage.user_paths import reminders_json_for_user

_lock = threading.Lock()


def find_reminder_and_owner_by_alarm_token(
    token: str,
) -> tuple[list[dict[str, Any]], dict[str, Any], int | None] | None:
    """Знаходить нагадування з полем alarm_cycle_token == token (файли обох користувачів)."""
    if not token:
        return None
    for uid in (None, USER2_ID):
        reminders = load_reminders(uid)
        for r in reminders:
            if r.get("alarm_cycle_token") == token:
                return reminders, r, uid
    return None


def _path(user_id: int | None = None) -> Path:
    return reminders_json_for_user(user_id)


def ensure_reminders_dir(user_id: int | None = None) -> None:
    p = _path(user_id)
    p.parent.mkdir(parents=True, exist_ok=True)


def load_reminders(user_id: int | None = None) -> list[dict[str, Any]]:
    ensure_reminders_dir(user_id)
    path = _path(user_id)
    if not path.is_file():
        return []
    with _lock:
        try:
            raw = path.read_text(encoding="utf-8")
        except OSError:
            return []
        if not raw.strip():
            return []
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return []
        items = data.get("reminders")
        if not isinstance(items, list):
            return []
        return items


def save_reminders(reminders: list[dict[str, Any]], user_id: int | None = None) -> None:
    ensure_reminders_dir(user_id)
    path = _path(user_id)
    with _lock:
        path.write_text(
            json.dumps({"reminders": reminders}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )


def new_reminder_id() -> str:
    return secrets.token_hex(5)


def active_reminders(reminders: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for r in reminders:
        if not r.get("enabled", True):
            continue
        if r.get("kind") == "once" and r.get("done"):
            continue
        out.append(r)
    return out


def search_reminders(reminders: list[dict[str, Any]], query: str) -> list[dict[str, Any]]:
    q = query.strip().lower()
    if not q:
        return []
    return [r for r in active_reminders(reminders) if q in (r.get("text") or "").lower()]


def find_by_id(reminders: list[dict[str, Any]], rid: str) -> dict[str, Any] | None:
    for r in reminders:
        if r.get("id") == rid:
            return r
    return None


def delete_by_id(reminders: list[dict[str, Any]], rid: str) -> bool:
    for i, r in enumerate(reminders):
        if r.get("id") == rid:
            reminders.pop(i)
            return True
    return False


def summary_line(r: dict[str, Any]) -> str:
    k = r.get("kind")
    if k == "daily":
        return f"щодня {r['hour']:02d}:{r['minute']:02d}"
    if k == "once":
        return f"раз: {r.get('fire_at', '')}"
    if k == "monthly":
        return f"щоміс. {r['day']}-го о {r['hour']:02d}:{r['minute']:02d}"
    if k == "weekly":
        weekday_uk = {
            "mon": "по",
            "tue": "в",
            "wed": "се",
            "thu": "ч",
            "fri": "пя",
            "sat": "су",
            "sun": "н",
        }
        day = weekday_uk.get(str(r.get("weekday", "")).lower(), "?")
        return f"щотиж. {day} о {r['hour']:02d}:{r['minute']:02d}"
    return k or "?"


def created_ts() -> str:
    return datetime.now().isoformat(timespec="seconds")
