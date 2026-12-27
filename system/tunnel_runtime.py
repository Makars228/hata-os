# -*- coding: utf-8 -*-
"""Керування тимчасовим тунелем Ngrok у docker-compose (сервіс ngrok)."""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

SYSTEMD_UNIT = (os.getenv("HATA_TUNNEL_SYSTEMD_UNIT", "hata-tunnel.service") or "hata-tunnel.service").strip()
DOCKER_CONTAINER = (os.getenv("HATA_TUNNEL_CONTAINER", "hata-ngrok") or "hata-ngrok").strip()
COMPOSE_SERVICE = (os.getenv("HATA_TUNNEL_COMPOSE_SERVICE", "ngrok") or "ngrok").strip()
def running_in_docker() -> bool:
    return Path("/.dockerenv").is_file()


# У Docker проект змонтовано в /app; на хості (systemd) — тека проекту поруч із цим файлом.
_DEFAULT_COMPOSE_DIR = "/app" if running_in_docker() else str(Path(__file__).resolve().parent.parent)
COMPOSE_DIR = (os.getenv("HATA_COMPOSE_DIR", _DEFAULT_COMPOSE_DIR) or _DEFAULT_COMPOSE_DIR).strip()
COMPOSE_FILE = (
    os.getenv("HATA_COMPOSE_FILE", f"{COMPOSE_DIR}/docker-compose.yml") or f"{COMPOSE_DIR}/docker-compose.yml"
).strip()
COMPOSE_PROJECT = (os.getenv("HATA_COMPOSE_PROJECT", "hata-stack") or "hata-stack").strip()


def _use_docker() -> bool:
    """Ngrok живе в Docker-контейнері — керуємо ним через docker, де б не працював бот."""
    return bool(shutil.which("docker"))


def _compose_argv() -> list[str]:
    return ["docker", "compose", "-f", COMPOSE_FILE, "-p", COMPOSE_PROJECT]


def _compose_available() -> bool:
    if not shutil.which("docker"):
        return False
    try:
        r = subprocess.run(
            ["docker", "compose", "version"],
            capture_output=True,
            text=True,
            timeout=6,
        )
        return r.returncode == 0
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return False


def tunnel_active() -> bool:
    if _use_docker():
        try:
            r = subprocess.run(
                ["docker", "inspect", "-f", "{{.State.Running}}", DOCKER_CONTAINER],
                capture_output=True,
                text=True,
                timeout=8,
            )
            return (r.stdout or "").strip().lower() == "true"
        except Exception:
            return False
    try:
        r = subprocess.run(
            ["systemctl", "is-active", SYSTEMD_UNIT],
            capture_output=True,
            text=True,
            timeout=4,
        )
        return (r.stdout or "").strip() == "active"
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return False


def _systemctl_argv(action: str) -> list[str]:
    if shutil.which("sudo"):
        return ["sudo", "systemctl", action, SYSTEMD_UNIT]
    if shutil.which("systemctl"):
        return ["systemctl", action, SYSTEMD_UNIT]
    return []


def _run_compose(args: list[str], *, timeout: int) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        _compose_argv() + args,
        cwd=COMPOSE_DIR,
        capture_output=True,
        text=True,
        timeout=timeout,
        env={**os.environ, "HOME": os.environ.get("HOME", "/tmp")},
    )


def tunnel_set_running(want_running: bool) -> tuple[bool, str]:
    """Ngrok: force-recreate при старті (новий публічний URL)."""
    if _use_docker():
        if _compose_available() and Path(COMPOSE_FILE).is_file():
            if want_running:
                r = _run_compose(
                    ["up", "-d", "--force-recreate", "--no-deps", COMPOSE_SERVICE],
                    timeout=180,
                )
                if r.returncode != 0:
                    tail = ((r.stderr or "") + (r.stdout or "")).strip()[:1200]
                    return False, f"docker compose up --force-recreate {COMPOSE_SERVICE}: {tail or r.returncode}"
                return True, ""
            r = _run_compose(["stop", COMPOSE_SERVICE], timeout=90)
            if r.returncode != 0:
                tail = ((r.stderr or "") + (r.stdout or "")).strip()[:1200]
                return False, f"docker compose stop {COMPOSE_SERVICE}: {tail or r.returncode}"
            return True, ""

        cmd = "start" if want_running else "stop"
        try:
            r = subprocess.run(
                ["docker", cmd, DOCKER_CONTAINER],
                capture_output=True,
                text=True,
                timeout=90,
            )
            if r.returncode != 0:
                tail = ((r.stderr or "") + (r.stdout or "")).strip()[:1200]
                return False, f"docker {cmd} {DOCKER_CONTAINER}: {tail or r.returncode}"
            return True, ""
        except FileNotFoundError as e:
            return False, f"{e}"
        except subprocess.TimeoutExpired:
            return False, "docker: таймаут"
        except Exception as exc:
            return False, f"{type(exc).__name__}: {exc}"[:800]

    argv = _systemctl_argv("start" if want_running else "stop")
    if not argv:
        return (
            False,
            "Немає sudo/systemctl/docker compose — керування тунелем недоступне.",
        )
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=45)
        err = (r.stderr or r.stdout or "").strip()
        if r.returncode != 0:
            tail = err[:1200] if err else f"код виходу {r.returncode}"
            return False, f"{' '.join(argv)}: {tail}"
        return True, ""
    except FileNotFoundError as e:
        return False, str(e)
    except subprocess.TimeoutExpired:
        return False, "systemctl: таймаут"
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"[:800]
