# -*- coding: utf-8 -*-
"""Запуск/зупинка тунелю HataOS: у Docker — сервіс ngrok (hata-ngrok), на хості — systemd hata-tunnel.service."""
from __future__ import annotations

import re
from pathlib import Path

from config import PACKAGE_ROOT
from system.ngrok_tunnel_url import wait_for_ngrok_public_url_sync
from system.tunnel_runtime import tunnel_set_running

TUNNEL_LOG: Path = PACKAGE_ROOT / "tunnel.log"
# Як у ТЗ: публічний URL на serveousercontent.com
SERVEO_URL_RE = re.compile(r"https://[^\s]+serveousercontent\.com")


def start_tunnel() -> tuple[bool, str]:
    return tunnel_set_running(True)


def stop_tunnel() -> tuple[bool, str]:
    return tunnel_set_running(False)


def wait_trycloudflare_url_after_start(*, timeout_sec: float = 120.0) -> str | None:
    """Публічний HTTPS URL Ngrok з http://ngrok:4040/api/tunnels після compose up."""
    return wait_for_ngrok_public_url_sync(timeout_sec=timeout_sec)


def find_public_url_in_tunnel_log(*, tail_bytes: int = 65536) -> str | None:
    path = TUNNEL_LOG
    if not path.is_file():
        return None
    try:
        with path.open("rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - tail_bytes))
            chunk = f.read().decode("utf-8", errors="replace")
    except OSError:
        return None
    matches = SERVEO_URL_RE.findall(chunk)
    return matches[-1] if matches else None
