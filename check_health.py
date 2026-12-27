#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Коротка перевірка: Telegram API, HataOS :8000, qBittorrent, DESS JSON.

Завантажує .env без обов’язкового python-dotenv (як у системному python на хості).
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from urllib.parse import urlparse

import requests

_ROOT = Path(__file__).resolve().parent
_ENV_FILE = _ROOT / ".env"


def _load_env_file(path: Path) -> None:
    """Як python-dotenv з override=False: не перезаписує вже встановлені змінні."""
    if not path.is_file():
        return
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.lower().startswith("export "):
            line = line[7:].lstrip()
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if not key:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] in "\"'" and value[-1] == value[0]:
            value = value[1:-1]
        if key in os.environ:
            continue
        os.environ[key] = value


_load_env_file(_ENV_FILE)
try:
    from dotenv import load_dotenv

    load_dotenv(_ENV_FILE, override=False)
except ImportError:
    pass


def _token() -> str:
    return (os.getenv("TELEGRAM_BOT_TOKEN") or os.getenv("BOT_TOKEN") or "").strip()


def _hata_password() -> str:
    return (os.getenv("HATA_PASSWORD") or "").strip()


def _dess_json_path() -> Path:
    raw = (os.getenv("DESS_ENERGY_JSON_FILE") or "").strip()
    if raw:
        return Path(raw).expanduser()
    return _ROOT / "data" / "dess_energy.json"


def _qb_creds() -> tuple[str, str]:
    return (
        (os.getenv("QB_USER") or "admin").strip() or "admin",
        (os.getenv("QB_PASSWORD") or "").strip(),
    )


def _in_container() -> bool:
    return Path("/.dockerenv").is_file()


def _qb_base_urls() -> list[str]:
    """Ті самі базові URL, що й у бота: QB_HOST; з хоста додаємо 127.0.0.1 як резерв для host.docker.internal."""
    primary = (os.getenv("QB_HOST") or os.getenv("CHECK_QB_URL") or "http://host.docker.internal:8181")
    primary = primary.strip().rstrip("/")
    if not primary:
        return []
    out: list[str] = [primary]
    if _in_container():
        return out
    try:
        raw = primary if "://" in primary else f"http://{primary}"
        p = urlparse(raw)
        host = (p.hostname or "").lower()
        port = p.port or 8181
        if host in ("host.docker.internal", "gateway.docker.internal"):
            fb = f"http://127.0.0.1:{port}"
            if fb not in out:
                out.append(fb)
    except (ValueError, TypeError):
        pass
    return out


def _telegram_ok() -> bool:
    tok = _token()
    if not tok:
        return False
    try:
        r = requests.get(
            f"https://api.telegram.org/bot{tok}/getMe",
            timeout=12,
        )
        if r.status_code != 200:
            return False
        data = r.json()
        return bool(data.get("ok") and data.get("result"))
    except (requests.RequestException, ValueError, TypeError):
        return False


def _hataos_ok() -> bool:
    port = int(os.getenv("HATAOS_PORT", "8000") or "8000")
    pwd = _hata_password()
    if not pwd:
        return False
    try:
        r = requests.get(
            f"http://127.0.0.1:{port}/api/v1/status",
            headers={"Authorization": f"Bearer {pwd}"},
            timeout=6,
        )
        return r.status_code == 200 and isinstance(r.json(), dict)
    except (requests.RequestException, ValueError, TypeError):
        return False


def _qb_reachable_ok() -> bool:
    user, password = _qb_creds()
    for base in _qb_base_urls():
        if not base:
            continue
        try:
            r = requests.get(
                f"{base}/api/v2/app/version",
                auth=(user, password),
                timeout=8,
            )
            if r.status_code == 200 and (r.text or "").strip():
                return True
        except requests.RequestException:
            continue
    return False


def _dess_ok() -> bool:
    path = _dess_json_path()
    if not path.is_file():
        return False
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, TypeError):
        return False
    if not isinstance(raw, dict):
        return False
    energy = raw.get("energy")
    if isinstance(energy, dict) and energy:
        return True
    for key in ("data", "dess", "snapshot"):
        block = raw.get(key)
        if isinstance(block, dict) and block:
            return True
    return False


def main() -> int:
    qb_show = (os.getenv("QB_HOST") or "http://host.docker.internal:8181").strip().rstrip("/")
    qb_label = f"qBittorrent ({qb_show})"
    checks = [
        ("Telegram API", _telegram_ok),
        ("HataOS (порт 8000)", _hataos_ok),
        (qb_label, _qb_reachable_ok),
        ("DESS (JSON)", _dess_ok),
    ]
    for name, fn in checks:
        ok = fn()
        status = "Працює" if ok else "Не працює"
        print(f"{name}: {status}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
