# -*- coding: utf-8 -*-
"""Міжпроцесна дедуплікація автоматичних відправлень (Telegram) за task_id."""
from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any

from config import PACKAGE_ROOT

try:
    import fcntl  # type: ignore[attr-defined]
except ImportError:  # pragma: no cover
    fcntl = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

_STATE_PATH = PACKAGE_ROOT / "data" / "outbound_send_times.json"
_PRUNE_AGE_SEC = 7200


def claim_send_slot(task_id: str, window_sec: int = 60) -> bool:
    """
    Атомарно резервує слот відправки для task_id.
    Повертає True, якщо відправку дозволено; False — уже була в межах window_sec.
    """
    tid = (task_id or "").strip()[:512] or "unknown"
    _STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    if not _STATE_PATH.is_file():
        _STATE_PATH.write_text("{}", encoding="utf-8")

    now = time.time()
    with open(_STATE_PATH, "r+", encoding="utf-8") as f:
        if fcntl:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX)
        raw = f.read()
        try:
            data: dict[str, Any] = json.loads(raw) if raw.strip() else {}
        except json.JSONDecodeError:
            data = {}
        if not isinstance(data, dict):
            data = {}

        for k in list(data.keys()):
            try:
                ts = float(data[k])
            except (TypeError, ValueError):
                data.pop(k, None)
                continue
            if now - ts > _PRUNE_AGE_SEC:
                data.pop(k, None)

        prev = data.get(tid)
        if prev is not None:
            try:
                if now - float(prev) < window_sec:
                    logger.info(
                        "Дедуп: пропуск відправки task_id=%s (останнє за %.1f с; вікно %s с)",
                        tid,
                        now - float(prev),
                        window_sec,
                    )
                    return False
            except (TypeError, ValueError):
                pass

        data[tid] = now
        out = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        f.seek(0)
        f.truncate()
        f.write(out)
        f.flush()
        try:
            os.fsync(f.fileno())
        except OSError:
            pass

    return True
