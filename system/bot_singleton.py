# -*- coding: utf-8 -*-
"""Один активний процес бота: advisory lock на data/.hata_bot_singleton.lock."""
from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

from config import PACKAGE_ROOT

try:
    import fcntl  # type: ignore[attr-defined]
except ImportError:  # pragma: no cover
    fcntl = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

_lock_fp = None


def acquire_singleton_or_exit() -> None:
    """Викликати на старті; при зайнятому lock — sys.exit(1)."""
    global _lock_fp
    if fcntl is None:
        logger.warning(
            "fcntl недоступний — перевірку єдиного екземпляра пропущено (не Linux/macOS)."
        )
        return
    path = PACKAGE_ROOT / "data" / ".hata_bot_singleton.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    f = open(path, "a+b")
    try:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        f.close()
        logger.error(
            "Зайнято блокування єдиного екземпляра (%s). Зупини інший процес бота "
            "(systemd, screen, друга копія python) і перезапусти.",
            path,
        )
        sys.exit(1)
    try:
        f.seek(0)
        f.truncate()
        f.write(f"{os.getpid()}\n".encode("ascii"))
        f.flush()
    except OSError:
        pass
    _lock_fp = f
