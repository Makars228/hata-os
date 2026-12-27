# -*- coding: utf-8 -*-
"""Меню рестарту сервісів: лише ті юніти/контейнери, що реально є на хості.

Права sudo (приклад для користувача бота, наприклад ``user``) — додай через
``sudo visudo -f /etc/sudoers.d/hata-bot``::

    user ALL=(ALL) NOPASSWD: /bin/systemctl restart *, /bin/systemctl is-active *, \\
        /usr/bin/systemctl start hata_tunnel.service, /usr/bin/systemctl stop hata_tunnel.service, \\
        /usr/bin/docker restart *, /usr/bin/docker inspect *

Вузькіший варіант — перелічити лише потрібні юніти та контейнери::

    user ALL=(ALL) NOPASSWD: /bin/systemctl restart jellyfin.service, \\
        /bin/systemctl restart docker.service, /usr/bin/docker restart nextcloud

Шляхи до ``systemctl`` та ``docker`` перевір: ``which systemctl`` / ``which docker``.
"""
from __future__ import annotations

import logging
import subprocess
import time
from time import monotonic

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from config import DOCKER_CONTAINERS

logger = logging.getLogger(__name__)

_BOT_UNITS_SKIP = frozenset(
    {
        "hata-bot.service",
        "hata_bot.service",
    }
)

# (логічний_ключ, підпис_кнопки, кандидати unit-файлів systemd)
_SYSTEMD_CANDIDATES: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("jellyfin", "Jellyfin", ("jellyfin.service", "jellyfin-server.service")),
    ("qbittorrent", "qBittorrent", ("qbittorrent-nox.service", "qbittorrent.service")),
    ("transmission", "Transmission", ("transmission-daemon.service",)),
    ("plex", "Plex", ("plexmediaserver.service",)),
    ("nextcloud", "Nextcloud (systemd)", ("nextcloud.service", "nextcloud-apache.service")),
    ("samba", "Samba", ("smb.service", "smbd.service", "nmb.service")),
    ("docker", "Docker daemon", ("docker.service",)),
    ("ollama", "Ollama", ("ollama.service",)),
    ("hata_dash", "Hata-dash", ("hata-dash.service",)),
)

_DOCKER_KEY_LABELS: dict[str, str] = {
    "jellyfin": "Jellyfin",
    "nextcloud": "Nextcloud",
    "qbittorrent": "qBittorrent",
}

_MENU_CACHE: list[tuple[str, str, str]] | None = None
_MENU_CACHE_TS: float = 0.0
_MENU_CACHE_TTL_SEC = 30.0


def invalidate_services_menu_cache() -> None:
    global _MENU_CACHE
    _MENU_CACHE = None


def _systemd_load_state(unit: str) -> str:
    u = unit if unit.endswith(".service") else f"{unit}.service"
    try:
        proc = subprocess.run(
            ["systemctl", "show", u, "-p", "LoadState", "--value"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        return (proc.stdout or "").strip() or "unknown"
    except Exception as e:
        logger.debug("systemctl show %s: %s", u, e)
        return "unknown"


def _first_loaded_systemd_unit(candidates: tuple[str, ...]) -> str | None:
    for c in candidates:
        u = c if c.endswith(".service") else f"{c}.service"
        if u in _BOT_UNITS_SKIP:
            continue
        if _systemd_load_state(u) == "loaded":
            return u
    return None


def _docker_container_exists(name: str) -> bool:
    try:
        proc = subprocess.run(
            ["sudo", "docker", "inspect", name],
            capture_output=True,
            timeout=25,
            check=False,
        )
        return proc.returncode == 0
    except Exception as e:
        logger.debug("docker inspect %s: %s", name, e)
        return False


def _collect_menu_entries() -> list[tuple[str, str, str]]:
    """Повертає список (kind, target, text_кнопки). kind — ``systemd`` | ``docker``."""
    entries: list[tuple[str, str, str]] = []
    skip_systemd_logical: set[str] = set()

    for key, cname in DOCKER_CONTAINERS.items():
        if not _docker_container_exists(cname):
            continue
        skip_systemd_logical.add(key)
        label = _DOCKER_KEY_LABELS.get(key, key.replace("_", " ").title())
        entries.append(("docker", cname, f"🔄 {label} (Docker)"))

    for logical, label, units in _SYSTEMD_CANDIDATES:
        if logical in skip_systemd_logical:
            continue
        u = _first_loaded_systemd_unit(units)
        if not u or u in _BOT_UNITS_SKIP:
            continue
        entries.append(("systemd", u, f"🔄 {label}"))

    return entries


def collect_menu_entries() -> list[tuple[str, str, str]]:
    global _MENU_CACHE, _MENU_CACHE_TS
    now = monotonic()
    if (
        _MENU_CACHE is not None
        and now - _MENU_CACHE_TS < _MENU_CACHE_TTL_SEC
    ):
        return _MENU_CACHE
    _MENU_CACHE = _collect_menu_entries()
    _MENU_CACHE_TS = now
    return _MENU_CACHE


def build_services_menu_markup() -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for kind, target, text in collect_menu_entries():
        if kind == "systemd":
            cb = f"adm:svc:systemd:{target}"
        else:
            cb = f"adm:svc:docker:{target}"
        rows.append([InlineKeyboardButton(text=text, callback_data=cb)])
    rows.append(
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="adm:back")]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def restart_systemd_unit(unit: str) -> tuple[bool, str]:
    u = unit if unit.endswith(".service") else f"{unit}.service"
    try:
        out = subprocess.check_output(
            ["sudo", "systemctl", "restart", u],
            stderr=subprocess.STDOUT,
            timeout=120,
        )
        _ = out
    except subprocess.CalledProcessError as e:
        text = e.output.decode("utf-8", errors="replace") if e.output else str(e)
        return False, text.strip() or str(e)
    except Exception as e:
        return False, str(e)
    time.sleep(2)
    try:
        state = subprocess.check_output(
            ["systemctl", "is-active", u],
            stderr=subprocess.STDOUT,
            timeout=30,
        ).decode("utf-8", errors="replace").strip()
    except subprocess.CalledProcessError as e:
        text = e.output.decode("utf-8", errors="replace") if e.output else str(e)
        return False, f"is-active: {text}"
    ok = state == "active"
    return ok, f"is-active: {state}"


def restart_docker_container(name: str) -> tuple[bool, str]:
    try:
        out = subprocess.check_output(
            ["sudo", "docker", "restart", name],
            stderr=subprocess.STDOUT,
            timeout=180,
        )
        msg = out.decode("utf-8", errors="replace").strip()
    except subprocess.CalledProcessError as e:
        text = e.output.decode("utf-8", errors="replace") if e.output else str(e)
        return False, text.strip() or str(e)
    except Exception as e:
        return False, str(e)
    time.sleep(2)
    try:
        proc = subprocess.run(
            [
                "sudo",
                "docker",
                "inspect",
                "--format",
                "{{.State.Running}}",
                name,
            ],
            capture_output=True,
            text=True,
            timeout=25,
            check=False,
        )
        running = (proc.stdout or "").strip().lower() == "true"
        extra = f"running={running}"
    except Exception as e:
        extra = f"стан не перевірено: {e}"
    tail = f"{msg}; {extra}" if msg else extra
    return True, tail


def parse_service_callback(data: str) -> tuple[str, str] | None:
    """``(systemd|docker, target)`` або ``None``."""
    prefix = "adm:svc:"
    if not data.startswith(prefix):
        return None
    rest = data[len(prefix) :]
    if rest.startswith("systemd:"):
        return "systemd", rest[len("systemd:") :]
    if rest.startswith("docker:"):
        return "docker", rest[len("docker:") :]
    return None
