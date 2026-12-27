# -*- coding: utf-8 -*-
"""API сторінки «Налаштування → Система»: значення, перевірка підключень, батареї, перезапуск.

Доступ лише з головним паролем (HATA_PASSWORD): тут токени й паролі всіх сервісів.
"""
from __future__ import annotations

import logging
import os
import secrets
import shutil
import signal
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Literal

import requests
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

import battery_soc
from config import HATA_PASSWORD
from system import settings_store
from system.hardware import detect_server_name

logger = logging.getLogger("hataos.setup")

_TIMEOUT = 8
_QB_PORTS = (8080, 8181, 8090, 8085, 8081, 8088, 8112, 9090)
# Порядок важливий: сам HataOS — останнім.
_SYSTEMD_UNITS = ("hata-bot.service", "dess-hataos-telegram.service", "hata-os.service")
_CONTAINERS = ("hata-bot", "hata-dess")


def require_admin(request: Request) -> None:
    token = request.headers.get("authorization", "").partition(" ")[2].strip()
    if not secrets.compare_digest(token.encode(), HATA_PASSWORD.strip().encode()):
        raise HTTPException(status_code=403, detail="Налаштування системи доступні лише адміну.")


router = APIRouter(prefix="/api/v1/setup", dependencies=[Depends(require_admin)])


class ValuesPayload(BaseModel):
    values: dict[str, Any] = Field(default_factory=dict)


class Battery(BaseModel):
    name: str = Field("", max_length=80)
    voltage: float = Field(gt=0, le=1000)
    ah: float = Field(gt=0, le=10000)
    count: int = Field(1, ge=1, le=100)


class BatteryPayload(BaseModel):
    inverter_name: str = Field("", max_length=80)
    inverter_rated_w: float = Field(gt=0, le=200000)
    idle_w: float = Field(40, ge=0, le=2000)
    system_voltage: Literal[12, 24, 48]
    chemistry: Literal["lifepo4", "lead"]
    batteries: list[Battery] = Field(min_length=1, max_length=50)
    usable_pct: float = Field(gt=0, le=100)
    capacity_wh: float | None = Field(None, gt=0, le=1_000_000)


# ── Значення ─────────────────────────────────────────────────────────────────


@router.get("/settings")
def get_settings() -> dict[str, Any]:
    return {
        "groups": settings_store.public_view(),
        "first_run": not settings_store.SETTINGS_FILE.exists(),
        "detected_server_name": detect_server_name(),
    }


@router.put("/settings")
def put_settings(payload: ValuesPayload) -> dict[str, Any]:
    try:
        changed = settings_store.update(payload.values)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"Не вдалося зберегти: {exc.strerror}") from exc
    return {"ok": True, "changed": changed, "restart_needed": bool(changed)}


# ── Батареї ──────────────────────────────────────────────────────────────────


@router.get("/battery")
def get_battery() -> dict[str, Any]:
    raw = battery_soc.raw_settings()
    cfg = battery_soc.settings()
    chemistry = raw.get("chemistry") if raw.get("chemistry") in battery_soc.CHEMISTRY else "lifepo4"
    return {
        "configured": bool(raw),
        "inverter_name": raw.get("inverter_name") or "",
        "inverter_rated_w": cfg["inverter_rated_w"],
        "idle_w": cfg["idle_w"],
        "system_voltage": raw.get("system_voltage") or 24,
        "chemistry": chemistry,
        "batteries": raw.get("batteries") or [],
        "usable_pct": raw.get("usable_pct") or battery_soc.CHEMISTRY[chemistry]["usable_pct"],
        "capacity_wh": raw.get("capacity_wh"),
        "effective_capacity_wh": round(cfg["capacity_wh"]),
        "discharge_efficiency": cfg["discharge_efficiency"],
        "chemistries": {
            k: {"title": v["title"], "usable_pct": v["usable_pct"], "voltage": v["cell_nominal"]}
            for k, v in battery_soc.CHEMISTRY.items()
        },
    }


@router.put("/battery")
def put_battery(payload: BatteryPayload) -> dict[str, Any]:
    old = battery_soc.raw_settings()
    data = dict(old)
    if (old.get("chemistry"), old.get("system_voltage")) != (payload.chemistry, payload.system_voltage):
        # Інша система — власна крива напруги й пороги від старої більше не підходять.
        for key in ("points", "full_voltage", "trust_voltage_below"):
            data.pop(key, None)
    data.update(payload.model_dump())
    try:
        settings_store.write_private_json(battery_soc.SETTINGS_FILE, data)
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"Не вдалося зберегти: {exc.strerror}") from exc
    return {"ok": True, "effective_capacity_wh": round(battery_soc.settings()["capacity_wh"])}


# ── Перевірка підключень ─────────────────────────────────────────────────────


def _merged(values: dict[str, Any], *keys: str) -> dict[str, str]:
    """Поточні значення + ще не збережені з форми (порожній пароль = збережений)."""
    saved = settings_store.load()
    out = {}
    for key in keys:
        given = str(values.get(key) or "").strip()
        if key in values and (given or key not in settings_store.SECRET_KEYS):
            try:
                out[key] = settings_store.validate(key, given)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        else:
            out[key] = settings_store.effective(key, saved)
    return out


def _test_telegram(values: dict[str, Any]) -> str:
    token = _merged(values, "TELEGRAM_BOT_TOKEN")["TELEGRAM_BOT_TOKEN"]
    if not token:
        raise ValueError("Спершу впиши токен бота.")
    try:
        body = requests.get(f"https://api.telegram.org/bot{token}/getMe", timeout=_TIMEOUT).json()
    except (requests.RequestException, ValueError):
        # Текст винятку містить URL із токеном — назовні не віддаємо.
        raise ValueError("Не вдалося з'єднатися з Telegram.") from None
    if not body.get("ok"):
        raise ValueError("Telegram не прийняв токен.")
    return f"Бот знайдено: @{body['result'].get('username')}"


def _test_qbittorrent(values: dict[str, Any]) -> str:
    import qbittorrentapi

    v = _merged(values, "QB_HOST", "QB_USER", "QB_PASSWORD")
    client = qbittorrentapi.Client(
        host=v["QB_HOST"] or "http://127.0.0.1:8181",
        username=v["QB_USER"] or "admin",
        password=v["QB_PASSWORD"],
        REQUESTS_ARGS={"timeout": _TIMEOUT},
    )
    try:
        client.auth_log_in()
        return f"Підключено, qBittorrent {client.app_version()}"
    except qbittorrentapi.LoginFailed:
        raise ValueError("qBittorrent відповідає, але логін або пароль невірний.") from None
    except qbittorrentapi.Forbidden403Error:
        raise ValueError("qBittorrent тимчасово заблокував вхід (забагато спроб). Зачекай або перезапусти його.") from None
    except qbittorrentapi.APIError:
        raise ValueError("За цією адресою qBittorrent не відповідає.") from None


def _test_dess(values: dict[str, Any]) -> str:
    import dess_hataos_telegram as dess

    v = _merged(values, "DESS_USER", "DESS_PASS", "DESS_STATION_ID")
    if not v["DESS_USER"] or not v["DESS_PASS"]:
        raise ValueError("Впиши логін і пароль DESS Monitor.")
    try:
        client = dess.DessMonitorClient(v["DESS_USER"], v["DESS_PASS"], timeout=20)
        device = client.resolve_device(v["DESS_STATION_ID"])
        metrics = dess.parse_last_data(client.query_last_data(device))
    except requests.RequestException:
        raise ValueError("Сайт DESS Monitor не відповідає.") from None
    except Exception as exc:
        logger.warning("DESS test: %s", type(exc).__name__)
        raise ValueError("DESS Monitor не прийняв дані: перевір логін, пароль і PN/SN.") from None
    parts = [f"Інвертор знайдено (PN {device.get('pn')})"]
    if metrics.input_voltage_v is not None:
        parts.append(f"мережа {metrics.input_voltage_v:g} В")
    if metrics.battery_voltage_v is not None:
        parts.append(f"АКБ {metrics.battery_voltage_v:g} В")
    return ", ".join(parts)


_TESTS = {"telegram": _test_telegram, "qbittorrent": _test_qbittorrent, "dess": _test_dess}


@router.post("/test/{service}")
def test_service(service: str, payload: ValuesPayload) -> dict[str, Any]:
    check = _TESTS.get(service)
    if check is None:
        raise HTTPException(status_code=404, detail="Невідомий сервіс.")
    try:
        return {"ok": True, "message": check(payload.values)}
    except ValueError as exc:
        return {"ok": False, "message": str(exc)}


def _is_qbittorrent(url: str) -> bool:
    """Без входу qBittorrent на свій API відповідає 403 Forbidden, а з дозволом для LAN — версією."""
    try:
        r = requests.get(f"{url}/api/v2/app/webapiVersion", timeout=1.5, allow_redirects=False)
    except requests.RequestException:
        return False
    text = r.text.strip()[:40]
    return (r.status_code == 403 and text == "Forbidden") or (
        r.status_code == 200 and text.replace(".", "").isdigit()
    )


@router.post("/detect/qbittorrent")
def detect_qbittorrent() -> dict[str, Any]:
    hosts = ["127.0.0.1"] + (["host.docker.internal"] if Path("/.dockerenv").exists() else [])
    urls = [f"http://{h}:{p}" for h in hosts for p in _QB_PORTS]
    with ThreadPoolExecutor(max_workers=8) as pool:
        found = [u for u, ok in zip(urls, pool.map(_is_qbittorrent, urls)) if ok]
    if not found:
        return {"ok": False, "message": "qBittorrent на цьому сервері не знайдено. Впиши адресу вручну."}
    return {"ok": True, "message": f"Знайдено: {found[0]}", "values": {"QB_HOST": found[0]}}


# ── Перезапуск ───────────────────────────────────────────────────────────────


def _run(*cmd: str) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=20, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None


def _exit_self() -> None:
    os.kill(os.getpid(), signal.SIGTERM)


@router.post("/restart")
def restart_services() -> dict[str, Any]:
    """Перезапускає лише ті частини, які зараз справді працюють (systemd та/або Docker)."""
    in_docker = Path("/.dockerenv").exists()
    units: list[str] = []
    if not in_docker and shutil.which("systemctl"):
        for unit in _SYSTEMD_UNITS:
            res = _run("systemctl", "is-active", unit)
            if res and res.stdout.strip() in ("active", "activating"):
                units.append(unit)
    containers: list[str] = []
    if shutil.which("docker"):
        res = _run("docker", "ps", "--format", "{{.Names}}")
        running = set(res.stdout.split()) if res and res.returncode == 0 else set()
        containers = [c for c in _CONTAINERS if c in running]
    if containers:
        res = _run("docker", "restart", "-t", "5", *containers)
        if not res or res.returncode != 0:
            raise HTTPException(status_code=500, detail="Не вдалося перезапустити Docker-контейнери.")
    if units:
        # Окремий тимчасовий юніт: інакше systemd уб'є команду разом із HataOS.
        res = _run("systemd-run", "--collect", "--on-active=1s", "systemctl", "restart", *units)
        if not res or res.returncode != 0:
            raise HTTPException(
                status_code=500,
                detail="Немає прав на перезапуск. Виконай на сервері: sudo systemctl restart " + " ".join(units),
            )
    elif in_docker:
        # restart: unless-stopped підніме контейнер знову.
        threading.Timer(1.0, _exit_self).start()
    if not units and not containers and not in_docker:
        raise HTTPException(
            status_code=409,
            detail="HataOS запущено вручну, а не як сервіс — перезапусти його сам, щоб зміни запрацювали.",
        )
    return {"ok": True, "restarted": units + containers}
