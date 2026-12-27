# -*- coding: utf-8 -*-
"""Назва заліза, на якому запущено проєкт (без прив'язки до конкретного сервера)."""
from __future__ import annotations

import os
import platform
import socket
from functools import lru_cache
from pathlib import Path

_DMI = Path("/sys/class/dmi/id")
# Заглушки, які виробники плат лишають замість справжньої назви.
_JUNK = {
    "", "none", "n/a", "default string", "system product name", "system manufacturer",
    "to be filled by o.e.m.", "to be filled by oem", "not applicable", "not specified",
    "o.e.m.", "oem", "unknown", "product name", "invalid", "all series",
}


def _read(path: Path) -> str:
    try:
        value = path.read_bytes().decode("utf-8", errors="ignore").replace("\x00", "").strip()
    except OSError:
        return ""
    return "" if value.lower() in _JUNK else value


@lru_cache(maxsize=1)
def detect_server_name() -> str:
    """Модель ноутбука/ПК/плати; якщо невідома — ім'я хоста."""
    for vendor_file, name_file in (("sys_vendor", "product_name"), ("board_vendor", "board_name")):
        name = _read(_DMI / name_file)
        if name:
            vendor = _read(_DMI / vendor_file)
            if vendor and vendor.split()[0].lower() not in name.lower():
                return f"{vendor} {name}"
            return name
    return _read(Path("/proc/device-tree/model")) or socket.gethostname() or "Сервер"


def server_name() -> str:
    """Назва з налаштувань (SERVER_NAME) або визначена автоматично."""
    return (os.getenv("SERVER_NAME") or "").strip() or detect_server_name()


@lru_cache(maxsize=1)
def cpu_model() -> str:
    try:
        for line in Path("/proc/cpuinfo").read_text(encoding="utf-8", errors="ignore").splitlines():
            key, _, value = line.partition(":")
            if key.strip().lower() in ("model name", "hardware", "cpu model") and value.strip():
                return value.strip()
    except OSError:
        pass
    return _read(Path("/proc/device-tree/model")) or platform.machine() or "Невідомо"
