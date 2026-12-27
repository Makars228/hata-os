# -*- coding: utf-8 -*-
"""Спільний журнал подій HataOS (JSON), доступний боту та веб-застосунку."""
from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from config import NOTIFICATIONS_JSON

try:
    import fcntl  # type: ignore[attr-defined]
except ImportError:  # pragma: no cover
    fcntl = None  # type: ignore[assignment]

_MAX_STORED = 300


def _utc_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _normalize_items(raw_items: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_items, list):
        return []
    items: list[dict[str, Any]] = []
    for raw in raw_items:
        if isinstance(raw, dict) and raw.get("id") and raw.get("message"):
            items.append(
                {
                    "id": str(raw["id"]),
                    "ts": str(raw.get("ts") or ""),
                    "type": str(raw.get("type") or "general"),
                    "message": str(raw.get("message") or ""),
                }
            )
    return items


def _read_locked(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    with open(path, "r", encoding="utf-8") as f:
        if fcntl:
            fcntl.flock(f.fileno(), fcntl.LOCK_SH)
        try:
            raw = f.read()
        finally:
            if fcntl:
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return []
    if not isinstance(data, dict):
        return []
    return _normalize_items(data.get("items"))


def add_notification(type: str, message: str) -> dict[str, Any]:
    """Додає подію на початок журналу. Повертає запис або порожній dict, якщо message порожній."""
    msg = (message or "").strip()
    if not msg:
        return {}
    kind = (type or "general").strip().lower()[:48] or "general"
    item = {
        "id": uuid.uuid4().hex,
        "ts": _utc_iso(),
        "type": kind,
        "message": msg[:10000],
    }
    path = Path(NOTIFICATIONS_JSON)

    if not path.is_file():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"items": []}', encoding="utf-8")

    with open(path, "r+", encoding="utf-8") as f:
        if fcntl:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX)
        try:
            raw = f.read()
            try:
                data = json.loads(raw) if raw.strip() else {"items": []}
            except json.JSONDecodeError:
                data = {"items": []}
            items = _normalize_items(data.get("items"))
            items.insert(0, item)
            del items[_MAX_STORED:]
            payload = json.dumps({"items": items}, ensure_ascii=False, indent=2)
            f.seek(0)
            f.truncate()
            f.write(payload)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        finally:
            if fcntl:
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)

    return item


def list_notifications(limit: int = 30) -> list[dict[str, Any]]:
    path = Path(NOTIFICATIONS_JSON)
    lim = max(1, min(int(limit), 80))
    items = _read_locked(path)
    out: list[dict[str, Any]] = []
    for raw in items[:lim]:
        if isinstance(raw, dict) and raw.get("id"):
            out.append(
                {
                    "id": str(raw["id"]),
                    "ts": str(raw.get("ts") or ""),
                    "type": str(raw.get("type") or "general"),
                    "message": str(raw.get("message") or ""),
                }
            )
    return out
