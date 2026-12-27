from __future__ import annotations

import csv
import fcntl
import io
import json
import logging
import pty
import shutil
import tempfile
import termios
import zipfile
import traceback
import math
import mimetypes
import asyncio
import os
import re
import signal
import secrets
import subprocess
import struct
import sys
import threading
import time
import uuid
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import quote

import psutil
import requests
from fastapi import BackgroundTasks, FastAPI, File, Form, HTTPException, Query, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, field_validator

from config import (
    ADMIN_NAME,
    CONVERT_TEMP_DIR,
    DESS_ENERGY_JSON_FILE,
    HATA_PASSWORD,
    HATA_PASSWORD_USER2,
    NEXTCLOUD_CONTAINER,
    NEXTCLOUD_DOCKER_OCC_UID,
    NEXTCLOUD_ENABLED,
    NEXTCLOUD_OCC_USER,
    NEXTCLOUD_USER_FILES_ROOT,
    NOTIFICATION_WATCH_STATE_FILE,
    POWER_WIFI_STATE_FILE,
    REMINDERS_JSON,
    TELEGRAM_UPLOAD_MAX_BYTES,
    TORRENT_DESTINATIONS,
    WEATHER_CITY_LABEL,
    WEATHER_LAT,
    WEATHER_LON,
)
from storage import journals as journals_store
from storage import car as car_store
from system import car_ocr
from storage import nextcloud as nc_storage
from storage import notes_fs
from storage import reminders_store
from storage.network import resolve_local_access_url_with_source
from storage.notifications import add_notification, list_notifications
from system.weather_core import format_weather_hour_line, wmo_weather_emoji
from system.convert_ops import (
    docx_to_pdf,
    image_convert,
    normalize_ytdlp_quality,
    prune_stale_convert_sessions,
    rm_tree,
    video_reencode_mp4_browser_safe,
    ytdlp_quality_max_height,
    yt_dlp_download,
)
from system.hardware import cpu_model, server_name
from system.tunnel_runtime import tunnel_active as _tunnel_active, tunnel_set_running as _tunnel_set_running

try:
    from integrations.qbittorrent import qbc
except Exception:  # pragma: no cover
    qbc = None

from HataOS.setup_api import router as setup_router

APP_ROOT = Path(__file__).resolve().parent
STATIC_DIR = APP_ROOT / "static"
# Корінь локального файлового оглядача: уся доступна ФС від / (CasaOS: /DATA, /mnt тощо).
SYSTEM_FILES_ROOT = Path("/").resolve()
WEATHER_SETTINGS_FILE = APP_ROOT.parent / "data" / "weather_settings.json"
DESS_ENERGY_JSON_PATH = Path(DESS_ENERGY_JSON_FILE).resolve()
DESS_ENERGY_JSON_PATH.parent.mkdir(parents=True, exist_ok=True)
DASHBOARD_TILES_FILE = APP_ROOT.parent / "data" / "dashboard_tiles.json"
print(f"HataOS читає DESS JSON з {DESS_ENERGY_JSON_PATH}")
TERMINAL_TIMEOUT_SEC = 20
_SHELL_CANDIDATES = (
    (os.environ.get("SHELL") or "").strip(),
    "/bin/bash",
    "/usr/bin/bash",
    "/bin/sh",
)
TERMINAL_DEFAULT_SHELL = next((s for s in _SHELL_CANDIDATES if s and Path(s).exists()), "/bin/sh")
TERMINAL_PATH = os.environ.get(
    "HATA_TERMINAL_PATH",
    "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
)
NEXTCLOUD_ROOT = Path(NEXTCLOUD_USER_FILES_ROOT).resolve()
ACCESS_LOG_FILE = APP_ROOT / "access.log"
ALLOWED_HOSTS = [
    "localhost",
    "127.0.0.1",
    "*.trycloudflare.com",
    "*.cfargotunnel.com",
    "*.ngrok-free.app",
    "*.ngrok.io",
    "*.serveousercontent.com",
    "*",
]

_NEXTCLOUD_UPLOAD_MAX_BYTES = 500 * 1024 * 1024

WALLPAPER_DIR = STATIC_DIR / "wallpapers"
WALLPAPER_BASENAME = "hata_wallpaper"
UPLOADS_DIR = STATIC_DIR / "uploads"
MAX_WALLPAPER_BYTES = 40 * 1024 * 1024
_WALLPAPER_EXTS = frozenset({".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif", ".heic", ".heif"})
_WINDOW_BG_RE = re.compile(
    r"^rgba?\(\s*\d+\s*,\s*\d+\s*,\s*\d+(?:\s*,\s*(?:\d+|\d*\.\d+))?\s*\)$",
    re.I,
)

# Прод: uvicorn має слухати 0.0.0.0 (див. hata-os.service та start_hataos.sh), інакше LAN не дістанеться до API.
_HATAOS_PORT = int(os.environ.get("HATAOS_PORT", "8000"))
_HOST_IP = (os.environ.get("HOST_IP", "") or "").strip()
_CORS_EXTRA_ORIGINS = [o.strip() for o in os.environ.get("HATAOS_CORS_EXTRA_ORIGINS", "").split(",") if o.strip()]
# Локальна підмережа 192.168.x.x, loopback, типові хости Cloudflare Tunnel / Workers.
_CORS_ORIGIN_REGEX = (
    r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$"
    r"|^https?://192\.168\.\d{1,3}\.\d{1,3}(:\d+)?$"
    r"|^https?://10\.\d{1,3}\.\d{1,3}\.\d{1,3}(:\d+)?$"
    r"|^https?://172\.(1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}(:\d+)?$"
    r"|^https://[a-zA-Z0-9.-]+\.trycloudflare\.com(:\d+)?$"
    r"|^https://[a-zA-Z0-9.-]+\.cfargotunnel\.com(:\d+)?$"
    r"|^https://[a-zA-Z0-9.-]+\.workers\.dev(:\d+)?$"
    r"|^https://[a-zA-Z0-9.-]+\.serveousercontent\.com(:\d+)?$"
    r"|^https://[a-zA-Z0-9.-]+\.(ngrok-free\.app|ngrok\.io|loca\.lt)(:\d+)?$"
)

logger = logging.getLogger("hataos")

app = FastAPI(title="HataOS Core", version="4.0.0")

Path(CONVERT_TEMP_DIR).mkdir(parents=True, exist_ok=True)
try:
    os.chmod(CONVERT_TEMP_DIR, 0o777)
except OSError:
    pass


@app.get("/health")
async def health_live() -> dict[str, str]:
    """Liveness для Docker healthcheck; без Bearer (не входить у список закритих шляхів у middleware)."""
    return {"status": "ok"}


@app.exception_handler(RequestValidationError)
async def _log_request_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    """422 у лог — відрізнити від справжнього 404 (немає маршруту). Тіло вже прочитане під час валідації."""
    logger.warning(
        "validation_error method=%s path=%s errors=%s",
        request.method,
        request.url.path,
        exc.errors(),
    )
    return JSONResponse(status_code=422, content={"detail": exc.errors()})


class SystemFileBatchPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    action: Literal["copy", "move", "delete"]
    paths: list[str]
    dest: str | None = None


class NextcloudBatchPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    action: Literal["copy", "move", "delete"]
    paths: list[str]
    dest_dir: str | None = None


class CrossFsPayload(BaseModel):
    """Копіювання / переміщення між коренем ФС (Сервер) та datadirectory Nextcloud (Хмара)."""

    model_config = ConfigDict(extra="ignore")

    action: Literal["copy", "move"]
    source_kind: Literal["system", "nextcloud"]
    dest_kind: Literal["system", "nextcloud"]
    paths: list[str]
    dest_dir: str | None = None


class ZipCreatePayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    kind: Literal["system", "nextcloud"]
    paths: list[str]
    dest_dir: str | None = None
    archive_name: str


class UnzipPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    kind: Literal["system", "nextcloud"]
    path: str


@app.middleware("http")
async def log_incoming_url(request: Request, call_next):
    print(f"INCOMING: {request.method} {request.url.path}", flush=True)
    return await call_next(request)


app.add_middleware(
    CORSMiddleware,
    allow_origins=_CORS_EXTRA_ORIGINS,
    allow_origin_regex=_CORS_ORIGIN_REGEX,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Content-Range", "Accept-Ranges", "Content-Length", "Content-Disposition"],
)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=ALLOWED_HOSTS)
app.include_router(setup_router)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


async def _pip_upgrade_ytdlp_background() -> None:
    """Оновлення yt-dlp у фоні після старту (не блокує прийом запитів)."""
    await asyncio.sleep(3)
    try:
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "pip",
            "install",
            "-U",
            "yt-dlp",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=600)
        txt = (out or b"").decode("utf-8", errors="replace").strip()
        tail = txt[-800:] if len(txt) > 800 else txt
        if proc.returncode == 0:
            logger.info("startup: pip install -U yt-dlp OK — %s", tail or "(без виводу)")
            logger.info(
                "HataOS startup: фонове оновлення yt-dlp завершено успішно (pip install -U yt-dlp)."
            )
        else:
            logger.warning("startup: pip install -U yt-dlp rc=%s — %s", proc.returncode, tail)
    except asyncio.TimeoutError:
        logger.warning("startup: pip install -U yt-dlp перевищив 600 с")
    except Exception as exc:
        logger.warning("startup: pip install -U yt-dlp: %s", exc)


@app.on_event("startup")
async def _hataos_startup_prune_convert_temp() -> None:
    """Очистка застарілих тек temp_convert/hataos після невдалих/забутих конвертацій."""
    await asyncio.to_thread(prune_stale_convert_sessions)
    asyncio.create_task(_pip_upgrade_ytdlp_background())


class NotesPayload(BaseModel):
    filename: str
    text: str


class NewNotePayload(BaseModel):
    topic: str
    text: str


class ReminderPayload(BaseModel):
    kind: str
    text: str
    hour: int | None = None
    minute: int | None = None
    day: int | None = None
    weekday: str | None = None
    fire_at: str | None = None
    alarm_mode: bool = False


class JournalEntryPayload(BaseModel):
    journal_name: str
    amount: float
    description: str
    category: str = "general"
    date_iso: str | None = None


class JournalCreatePayload(BaseModel):
    name: str


class UISettingsPayload(BaseModel):
    window_bg: str | None = None
    wallpaper_path: str | None = None
    panel_style: str | None = None
    dash_preferences_json: str | None = None
    custom_accent_color: str | None = None


class DashboardTileModel(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    title: str
    url: str
    icon_class: str = "fa-solid fa-link"

    @field_validator("url")
    @classmethod
    def _url_must_be_http(cls, v: str) -> str:
        s = (v or "").strip()
        if not s.startswith(("http://", "https://")):
            raise ValueError("Посилання має починатися з http:// або https://")
        return s

    @field_validator("title")
    @classmethod
    def _title_strip(cls, v: str) -> str:
        s = (v or "").strip()
        if not s:
            raise ValueError("Заголовок не може бути порожнім")
        return s


class DashboardTilesState(BaseModel):
    model_config = ConfigDict(extra="ignore")

    tiles: list[DashboardTileModel]


class NextcloudMkdirPayload(BaseModel):
    path: str


class NextcloudMovePayload(BaseModel):
    source: str
    destination: str


class ConvertUrlPayload(BaseModel):
    url: str
    format: str = "mp4"  # mp3 | mp4
    quality: str = "Best"  # для відео: 144p…1080p, Best


class TerminalPayload(BaseModel):
    command: str


class TorrentActionPayload(BaseModel):
    torrent_hash: str
    action: str  # pause|resume|delete


class NotificationPayload(BaseModel):
    type: str = "ui"
    message: str


class SystemFileActionPayload(BaseModel):
    action: Literal["copy", "move"]
    src: str
    dest: str


def _client_ip(request: Request) -> str:
    return (
        request.headers.get("cf-connecting-ip")
        or request.headers.get("x-real-ip")
        or request.headers.get("x-forwarded-for", "").split(",")[0].strip()
        or (request.client.host if request.client else "unknown")
    )


import logging.handlers

_access_logger = logging.getLogger("hataos_access")
_access_logger.setLevel(logging.INFO)
ACCESS_LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
_access_handler = logging.handlers.RotatingFileHandler(
    ACCESS_LOG_FILE, maxBytes=2 * 1024 * 1024, backupCount=2, encoding="utf-8"
)
_access_logger.addHandler(_access_handler)

def _append_access_log(request: Request, ok: bool, reason: str) -> None:
    if request.url.path == "/api/status" or request.url.path == "/api/v1/status":
        return
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    ip = _client_ip(request)
    path = request.url.path
    status = "OK" if ok else "DENY"
    line = f"{ts}\t{status}\tip={ip}\tpath={path}\treason={reason}"
    _access_logger.info(line)


def _unauthorized_response() -> JSONResponse:
    return JSONResponse(
        {"detail": "Unauthorized"},
        status_code=401,
        headers={"WWW-Authenticate": "Bearer"},
    )


def _hata_accepted_bearer_tokens() -> frozenset[str]:
    keys = {HATA_PASSWORD.strip()}
    if HATA_PASSWORD_USER2:
        keys.add(HATA_PASSWORD_USER2.strip())
    return frozenset(x for x in keys if x)


def _is_authorized(request: Request) -> tuple[bool, str]:
    accepted = _hata_accepted_bearer_tokens()
    auth = request.headers.get("authorization", "")
    if not auth.lower().startswith("bearer "):
        return False, "missing bearer token"
    token = auth.split(" ", 1)[1].strip()
    if token not in accepted:
        return False, "wrong key"
    return True, "authorized"


def _is_ws_token_authorized(token: str | None) -> bool:
    if not token:
        return False
    return token.strip() in _hata_accepted_bearer_tokens()


def _pty_resize(fd: int, cols: int, rows: int) -> None:
    packed = struct.pack("HHHH", max(1, rows), max(1, cols), 0, 0)
    fcntl.ioctl(fd, termios.TIOCSWINSZ, packed)


def _tail_text_file(path: Path, *, limit_lines: int = 200) -> str:
    if not path.exists():
        return f"[logs] Файл не знайдено: {path}\n"
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except Exception as exc:
        return f"[logs] Помилка читання {path}: {exc}\n"
    lines = text.splitlines()
    tail = lines[-limit_lines:] if len(lines) > limit_lines else lines
    out = "\n".join(tail)
    return (out + ("\n" if out and not out.endswith("\n") else "")) or "[logs] Лог порожній.\n"


_NC_DL_TOKENS: dict[str, dict[str, Any]] = {}
_NC_DL_LOCK = threading.Lock()
_NC_DL_TTL_SEC = 600


def _prune_nc_dl_tokens() -> None:
    now = time.time()
    with _NC_DL_LOCK:
        dead = [k for k, v in _NC_DL_TOKENS.items() if v["exp"] < now]
        for k in dead:
            _NC_DL_TOKENS.pop(k, None)


def _issue_nc_download_token(rel_path: str) -> str:
    _prune_nc_dl_tokens()
    tok = secrets.token_urlsafe(32)
    with _NC_DL_LOCK:
        _NC_DL_TOKENS[tok] = {"path": rel_path.strip(), "exp": time.time() + _NC_DL_TTL_SEC}
    return tok


def _resolve_nc_download_token(tok: str | None) -> str | None:
    """Повертає відносний шлях файлу, якщо токен існує й не прострочений (без одноразового зняття — для Range-запитів)."""
    if not tok or not tok.strip():
        return None
    _prune_nc_dl_tokens()
    with _NC_DL_LOCK:
        rec = _NC_DL_TOKENS.get(tok.strip())
        if not rec:
            return None
        if time.time() > rec["exp"]:
            _NC_DL_TOKENS.pop(tok.strip(), None)
            return None
        return str(rec["path"])


_NOTES_DL_TOKENS: dict[str, dict[str, Any]] = {}
_NOTES_DL_LOCK = threading.Lock()
_NOTES_DL_TTL_SEC = 600


def _prune_notes_dl_tokens() -> None:
    now = time.time()
    with _NOTES_DL_LOCK:
        dead = [k for k, v in _NOTES_DL_TOKENS.items() if v["exp"] < now]
        for k in dead:
            _NOTES_DL_TOKENS.pop(k, None)


def _issue_notes_download_token(basename: str) -> str:
    """Тимчасовий токен для GET /notes/download без Bearer (мобільні браузери)."""
    _prune_notes_dl_tokens()
    tok = secrets.token_urlsafe(24)
    with _NOTES_DL_LOCK:
        _NOTES_DL_TOKENS[tok] = {"basename": basename, "exp": time.time() + _NOTES_DL_TTL_SEC}
    return tok


def _peek_notes_download_token_valid(tok: str) -> bool:
    """Чи існує непрострочений токен (для middleware без зняття запису)."""
    if not tok or not tok.strip():
        return False
    _prune_notes_dl_tokens()
    with _NOTES_DL_LOCK:
        rec = _NOTES_DL_TOKENS.get(tok.strip())
        if not rec:
            return False
        if time.time() > rec["exp"]:
            return False
        return True


def _resolve_notes_download_token(tok: str) -> str | None:
    """Повертає basename .txt або None."""
    if not tok or not tok.strip():
        return None
    _prune_notes_dl_tokens()
    with _NOTES_DL_LOCK:
        rec = _NOTES_DL_TOKENS.get(tok.strip())
        if not rec:
            return None
        if time.time() > rec["exp"]:
            _NOTES_DL_TOKENS.pop(tok.strip(), None)
            return None
        return str(rec["basename"])


def _attachment_disposition_utf8(filename: str) -> str:
    """Content-Disposition attachment з підтримкою кирилиці (RFC 5987 filename*)."""
    fn = (filename or "note.txt").strip() or "note.txt"
    ascii_fallback = fn.encode("ascii", "replace").decode("ascii").replace('"', "_")
    if not ascii_fallback.strip("_.") or ascii_fallback.replace("_", "").strip() == "":
        ascii_fallback = "note.txt"
    enc = quote(fn, safe="")
    return f'attachment; filename="{ascii_fallback}"; filename*=UTF-8\'\'{enc}'


def _public_base_url(request: Request) -> str:
    proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    if not proto:
        proto = request.url.scheme or "http"
    host = (request.headers.get("x-forwarded-host") or "").split(",")[0].strip()
    if not host:
        host = (request.headers.get("host") or "").strip() or (request.url.netloc or "localhost")
    return f"{proto}://{host}".rstrip("/")


@app.middleware("http")
async def auth_and_proxy_headers(request: Request, call_next):
    print(f"Incoming request: {request.url}")
    path = request.url.path
    needs_auth = (
        path == "/"
        or path.startswith("/api/v1/")
        or path == "/api/notifications"
        or path == "/api/status"
    )
    if needs_auth:
        ok, reason = _is_authorized(request)
        if not ok and path == "/api/v1/nextcloud/file":
            qp_tok = request.query_params.get("token")
            if qp_tok and _resolve_nc_download_token(qp_tok):
                ok, reason = True, "nc_download_token"
        if not ok and path == "/api/v1/notes/download":
            qp_ntok = request.query_params.get("token")
            if qp_ntok and _peek_notes_download_token_valid(qp_ntok.strip()):
                ok, reason = True, "notes_dl_token"
        _append_access_log(request, ok=ok, reason=reason)
        if not ok and (
            path.startswith("/api/v1/")
            or path in ("/api/status", "/api/notifications")
        ):
            return _unauthorized_response()

    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "SAMEORIGIN"
    response.headers["Referrer-Policy"] = "same-origin"
    response.headers["Cache-Control"] = "no-store"
    response.headers["Vary"] = "Authorization, CF-Connecting-IP, X-Forwarded-For, X-Forwarded-Proto"
    if request.headers.get("x-forwarded-proto", "").lower() == "https":
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    return response


def _resolve_cloud_path(subpath: str | None) -> Path:
    rel = (subpath or "").strip().replace("\\", "/").lstrip("/")
    candidate = (NEXTCLOUD_ROOT / rel).resolve()
    try:
        candidate.relative_to(NEXTCLOUD_ROOT)
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Невірний шлях.") from exc
    return candidate


def _resolve_under_system_home(subpath: str | None) -> Path:
    """Відносний шлях від SYSTEM_FILES_ROOT (корінь оглядача, зараз «/»).

    Підтримує «DATA», «mnt/…», «home/user» тощо; рядки на кшталт «/DATA» нормалізуються
    до «DATA». Немає обмеження лише на /home — усе всередині кореня ФС дозволено.
    """
    raw = (subpath or "").strip().replace("\x00", "").replace("\\", "/")
    rel = raw.lstrip("/")
    try:
        candidate = (SYSTEM_FILES_ROOT / rel).resolve(strict=False)
    except (OSError, RuntimeError) as exc:
        raise HTTPException(status_code=400, detail="Невірний шлях.") from exc
    try:
        candidate.relative_to(SYSTEM_FILES_ROOT)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Шлях поза дозволеною текою.") from exc
    return candidate


def _fs_dest_inside_src(src: Path, dest_dir: Path) -> bool:
    """True, якщо текa призначення знаходиться всередині src (заборонено для теки-джерела)."""
    try:
        dest_dir.resolve().relative_to(src.resolve())
        return True
    except ValueError:
        return False


@app.post("/api/v1/files/system/batch")
@app.post("/api/v1/files/system/batch/")
async def api_system_files_batch(payload: SystemFileBatchPayload) -> dict[str, Any]:
    """Масове копіювання / переміщення / видалення в межах SYSTEM_FILES_ROOT."""
    print(f"DEBUG: Batch request received (system): {payload.model_dump()}")

    def _run() -> dict[str, Any]:
        paths_raw = [str(p).strip() for p in payload.paths if str(p).strip()]
        if not paths_raw:
            raise ValueError("Немає шляхів.")
        if payload.action == "delete":
            for src_rel in sorted(paths_raw, key=lambda s: s.count("/"), reverse=True):
                p = _resolve_under_system_home(src_rel)
                if p.resolve() == SYSTEM_FILES_ROOT.resolve():
                    raise ValueError(
                        f"Не можна видалити корінь оглядача ({SYSTEM_FILES_ROOT}).",
                    )
                if not p.exists():
                    continue
                if p.is_dir():
                    shutil.rmtree(p)
                else:
                    p.unlink()
            return {"ok": True, "count": len(paths_raw)}
        dest_rel = (payload.dest or "").strip()
        dest_dir = _resolve_under_system_home(dest_rel or None)
        if not dest_dir.is_dir():
            raise ValueError("Призначення має бути існуючою текою.")
        ordered = sorted(paths_raw, key=lambda s: s.count("/"), reverse=True)
        for src_rel in ordered:
            src_path = _resolve_under_system_home(src_rel)
            if not src_path.exists():
                raise ValueError(f"Не знайдено: {src_rel}")
            target = dest_dir / src_path.name
            if target.exists():
                raise ValueError(
                    f"У теці призначення вже є елемент з такою назвою: {src_path.name}",
                )
            try:
                if src_path.resolve() == target.resolve():
                    raise ValueError("Джерело і призначення збігаються.")
            except OSError as exc:
                raise ValueError(f"Неможливо перевірити шлях: {exc.strerror or exc}") from exc
            if src_path.is_dir() and _fs_dest_inside_src(src_path, dest_dir):
                raise ValueError(
                    "Тека призначення не може бути всередині копійованої чи переміщуваної теки.",
                )
            if src_path.is_file():
                if payload.action == "copy":
                    shutil.copy2(str(src_path), str(target))
                else:
                    shutil.move(str(src_path), str(target))
            elif payload.action == "copy":
                shutil.copytree(str(src_path), str(target), symlinks=False, dirs_exist_ok=False)
            else:
                shutil.move(str(src_path), str(target))
        return {"ok": True, "count": len(paths_raw)}

    try:
        return await asyncio.to_thread(_run)
    except ValueError as exc:
        msg = str(exc)
        status = 404 if msg.startswith("Не знайдено") else (409 if "вже є" in msg else 400)
        raise HTTPException(status_code=status, detail=msg) from exc


@app.post("/api/v1/nextcloud/batch")
@app.post("/api/v1/nextcloud/batch/")
async def api_nextcloud_batch(payload: NextcloudBatchPayload) -> dict[str, Any]:
    """Масові операції на локальному дереві Nextcloud (аналог WebDAV COPY/MOVE/DELETE)."""
    print(f"DEBUG: Batch request received (nextcloud): {payload.model_dump()}")

    def _run() -> dict[str, Any]:
        paths_raw = [str(x).strip() for x in payload.paths if str(x).strip()]
        if not paths_raw:
            raise ValueError("Немає шляхів.")
        if payload.action == "delete":
            for rel in sorted(paths_raw, key=lambda s: s.count("/"), reverse=True):
                try:
                    nc_storage.nc_delete_rel(rel)
                except FileNotFoundError:
                    pass
                except ValueError:
                    pass
            result: dict[str, Any] = {"ok": True, "count": len(paths_raw)}
        else:
            dest = (payload.dest_dir if payload.dest_dir is not None else "").strip().replace("\\", "/").lstrip("/")
            dest_folder = nc_storage.nc_data_resolve(dest or None)
            if not dest_folder.is_dir():
                raise ValueError("Тека призначення не існує.")
            ordered = sorted(paths_raw, key=lambda s: s.count("/"), reverse=True)
            for src_rel in ordered:
                src_p = nc_storage.nc_data_resolve(src_rel)
                name = src_p.name
                dst_rel = f"{dest}/{name}".replace("//", "/") if dest else name
                if payload.action == "copy":
                    nc_storage.nc_copy_rel(src_rel, dst_rel)
                elif payload.action == "move":
                    nc_storage.nc_move_rel(src_rel, dst_rel)
                else:
                    raise ValueError("Невідома дія.")
            result = {"ok": True, "count": len(paths_raw)}
        # Локальні зміни на диску: підсумковий files:scan для дерева користувача в БД Nextcloud.
        nc_storage.nc_occ_scan(nc_storage.nc_root())
        return result

    try:
        return await asyncio.to_thread(_run)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc) or "Не знайдено.") from exc
    except FileExistsError:
        raise HTTPException(
            status_code=409,
            detail="У теці призначення вже є елемент з такою назвою.",
        ) from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _upload_relpath_safe(raw: str) -> str:
    """Безпечний відносний шлях з webkitRelativePath (без .. та абсолютних сегментів)."""
    s = (raw or "").replace("\\", "/").strip().lstrip("/")
    parts = [x for x in s.split("/") if x and x not in (".", "..")]
    return "/".join(parts)


def _path_for_fs_kind(kind: Literal["system", "nextcloud"], rel: str) -> Path:
    if kind == "system":
        return _resolve_under_system_home(rel)
    return nc_storage.nc_data_resolve(rel)


def _safe_unzip_to_dir(zip_path: Path, dest_dir: Path) -> int:
    """Розпакувати .zip у dest_dir; захист від Zip Slip. Повертає кількість файлів."""
    dest_base = dest_dir.resolve()
    dest_base.mkdir(parents=True, exist_ok=True)
    n_files = 0
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            name = (info.filename or "").replace("\\", "/").lstrip("/")
            if not name:
                continue
            parts = [x for x in name.split("/") if x and x != ".."]
            if not parts:
                continue
            rel = "/".join(parts)
            target = (dest_base / rel).resolve()
            try:
                target.relative_to(dest_base)
            except ValueError as exc:
                raise ValueError(f"Небезпечний запис у архіві: {info.filename!r}") from exc
            if name.endswith("/") or info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src, target.open("wb") as out:
                shutil.copyfileobj(src, out)
            n_files += 1
    return n_files


def _cross_fs_transfer_run(payload: CrossFsPayload) -> dict[str, Any]:
    paths_raw = [str(p).strip() for p in payload.paths if str(p).strip()]
    if not paths_raw:
        raise ValueError("Немає шляхів.")
    if payload.source_kind == payload.dest_kind:
        raise ValueError("Для операцій у межах одного сховища використовуйте звичайний batch.")

    dest_rel = (payload.dest_dir or "").strip().replace("\\", "/").lstrip("/")
    if payload.dest_kind == "system":
        dest_dir = _resolve_under_system_home(dest_rel or None)
    else:
        dest_dir = nc_storage.nc_data_resolve(dest_rel or None)
    if not dest_dir.is_dir():
        raise ValueError("Тека призначення має існувати.")

    ordered = sorted(paths_raw, key=lambda s: s.count("/"), reverse=True)
    for src_rel in ordered:
        if payload.source_kind == "system":
            src_path = _resolve_under_system_home(src_rel)
        else:
            src_path = nc_storage.nc_data_resolve(src_rel)
        if not src_path.exists():
            raise ValueError(f"Не знайдено: {src_rel}")
        target = dest_dir / src_path.name
        if target.exists():
            raise ValueError(
                f"У теці призначення вже є елемент з такою назвою: {src_path.name}",
            )
        if src_path.is_dir() and _fs_dest_inside_src(src_path, dest_dir):
            raise ValueError(
                "Тека призначення не може бути всередині копійованої чи переміщуваної теки.",
            )
        src_parent_nc: Path | None = None
        if payload.source_kind == "nextcloud":
            src_parent_nc = src_path.parent

        if payload.action == "copy":
            if src_path.is_file():
                shutil.copy2(str(src_path), str(target))
            else:
                shutil.copytree(str(src_path), str(target), symlinks=False, dirs_exist_ok=False)
            if payload.dest_kind == "nextcloud":
                if target.is_file():
                    nc_storage.nc_chown_path(target)
                else:
                    nc_storage.nc_chown_tree(target)
        else:
            shutil.move(str(src_path), str(target))
            if payload.dest_kind == "nextcloud":
                if target.is_file():
                    nc_storage.nc_chown_path(target)
                else:
                    nc_storage.nc_chown_tree(target)
            if payload.source_kind == "nextcloud" and src_parent_nc is not None:
                nc_storage.nc_occ_scan(src_parent_nc)

    if payload.dest_kind == "nextcloud":
        nc_storage.nc_occ_scan(dest_dir)
    return {"ok": True, "count": len(paths_raw)}


@app.post("/api/v1/files/cross")
@app.post("/api/v1/files/cross/")
async def api_files_cross_transfer(payload: CrossFsPayload) -> dict[str, Any]:
    """Рекурсивне копіювання / переміщення між «Сервер» (/) та «Хмара» (Nextcloud datadirectory)."""

    def _run() -> dict[str, Any]:
        return _cross_fs_transfer_run(payload)

    try:
        return await asyncio.to_thread(_run)
    except ValueError as exc:
        msg = str(exc)
        status = 404 if msg.startswith("Не знайдено") else (409 if "вже є" in msg else 400)
        raise HTTPException(status_code=status, detail=msg) from exc


def _zip_create_run(payload: ZipCreatePayload) -> dict[str, Any]:
    paths_raw = [str(p).strip() for p in payload.paths if str(p).strip()]
    if not paths_raw:
        raise ValueError("Обери хоча б один файл або папку.")
    name = Path(payload.archive_name or "archive.zip").name.strip() or "archive.zip"
    if not name.lower().endswith(".zip"):
        name = f"{name}.zip"
    dest_rel = (payload.dest_dir or "").strip().replace("\\", "/").lstrip("/")
    if payload.kind == "system":
        dest_parent = _resolve_under_system_home(dest_rel or None)
    else:
        dest_parent = nc_storage.nc_data_resolve(dest_rel or None)
    if not dest_parent.is_dir():
        raise ValueError("Тека для архіву не існує.")
    archive_path = (dest_parent / name).resolve()
    try:
        if payload.kind == "system":
            archive_path.relative_to(SYSTEM_FILES_ROOT.resolve())
        else:
            archive_path.relative_to(nc_storage.nc_root())
    except ValueError as exc:
        raise ValueError("Некоректний шлях архіву.") from exc
    if archive_path.exists():
        raise ValueError("Файл з такою назвою вже існує.")

    def _add_to_zip(zf: zipfile.ZipFile, abs_path: Path, arcname: str) -> None:
        if abs_path.is_dir():
            for root, dirs, files in os.walk(abs_path):
                for fn in files:
                    fp = Path(root) / fn
                    rel = str(fp.relative_to(abs_path)).replace("\\", "/")
                    inner = f"{arcname}/{rel}" if arcname else rel
                    zf.write(fp, inner, compress_type=zipfile.ZIP_DEFLATED)
        else:
            zf.write(abs_path, arcname, compress_type=zipfile.ZIP_DEFLATED)

    with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel in paths_raw:
            p = _path_for_fs_kind(payload.kind, rel)
            if not p.exists():
                raise ValueError(f"Не знайдено: {rel}")
            _add_to_zip(zf, p, p.name)

    if payload.kind == "nextcloud":
        nc_storage.nc_chown_path(archive_path)
        nc_storage.nc_occ_scan(dest_parent)
    if payload.kind == "system":
        rel_out = str(archive_path.resolve().relative_to(SYSTEM_FILES_ROOT)).replace("\\", "/")
    else:
        rel_out = str(archive_path.resolve().relative_to(nc_storage.nc_root())).replace("\\", "/")
    return {"ok": True, "path": rel_out, "name": name}


def _unzip_run(payload: UnzipPayload) -> dict[str, Any]:
    zip_p = _path_for_fs_kind(payload.kind, payload.path.strip())
    if not zip_p.is_file():
        raise ValueError("Файл .zip не знайдено.")
    if zip_p.suffix.lower() != ".zip":
        raise ValueError("Очікується архів .zip.")
    dest_dir = zip_p.parent
    n = _safe_unzip_to_dir(zip_p, dest_dir)
    if payload.kind == "nextcloud":
        nc_storage.nc_chown_tree(dest_dir)
        nc_storage.nc_occ_scan(dest_dir)
    return {"ok": True, "extracted_files": n, "into": str(dest_dir)}


@app.post("/api/v1/files/archive/zip")
@app.post("/api/v1/files/archive/zip/")
async def api_files_archive_zip(payload: ZipCreatePayload) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(_zip_create_run, payload)
    except ValueError as exc:
        msg = str(exc)
        status = 404 if msg.startswith("Не знайдено") else (409 if "вже існує" in msg else 400)
        raise HTTPException(status_code=status, detail=msg) from exc


@app.post("/api/v1/files/archive/unzip")
@app.post("/api/v1/files/archive/unzip/")
async def api_files_archive_unzip(payload: UnzipPayload) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(_unzip_run, payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _system_quick_folders() -> list[dict[str, str]]:
    specs = [
        ("Корінь (/)", ""),
        ("DATA (CasaOS)", "DATA"),
        ("mnt", "mnt"),
    ]
    project = APP_ROOT.parent
    home = project.parent
    if home != home.parent:
        rel_home = home.relative_to("/").as_posix()
        specs += [
            (f"home / {home.name}", rel_home),
            ("Завантажене", f"{rel_home}/Завантажене"),
            ("Downloads", f"{rel_home}/Downloads"),
        ]
    specs.append((project.name, project.relative_to("/").as_posix()))
    seen: set[str] = set()
    out: list[dict[str, str]] = []
    for label, sub in specs:
        if not sub:
            out.append({"label": label, "path": ""})
            continue
        key = sub.replace("\\", "/")
        if key in seen:
            continue
        p = SYSTEM_FILES_ROOT / sub
        if p.is_dir():
            seen.add(key)
            out.append({"label": label, "path": key})
    return out


def list_system_files(path: str | None) -> tuple[str, list[dict[str, Any]]]:
    """
    Вміст теки під SYSTEM_FILES_ROOT через os.scandir.
    Повертає (current_path відносно кореня, items).
    Елементи без прав доступу (або з помилкою stat) не ламають список — лише пропускаються.
    Якщо саму теку не вдалося відкрити для читання — items=[].
    """
    try:
        p = _resolve_under_system_home(path)
    except HTTPException:
        raise
    try:
        rel_base = str(p.resolve().relative_to(SYSTEM_FILES_ROOT)).replace("\\", "/")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Шлях поза дозволеною текою.") from exc
    if rel_base == ".":
        rel_base = ""
    if not p.exists() or not p.is_dir():
        return rel_base, []

    image_ext = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".avif"}
    video_ext = {".mp4", ".webm", ".mkv", ".mov", ".avi"}
    rp = rel_base.strip().strip("/").replace("\\", "/")
    items: list[dict[str, Any]] = []
    try:
        with os.scandir(p) as scan_it:
            entries = list(scan_it)
    except OSError:
        return rel_base, []

    def _sort_key(e: os.DirEntry[str]) -> tuple[bool, str]:
        try:
            is_d = e.is_dir(follow_symlinks=True)
        except OSError:
            is_d = False
        return (not is_d, e.name.lower())

    entries.sort(key=_sort_key)
    for entry in entries:
        name = entry.name
        try:
            is_dir = entry.is_dir(follow_symlinks=True)
            rel = f"{rp}/{name}" if rp else name
            st = entry.stat(follow_symlinks=True)
            size = None if is_dir else int(st.st_size)
        except OSError:
            continue
        lower = Path(name).suffix.lower()
        items.append(
            {
                "name": name,
                "path": rel,
                "is_dir": is_dir,
                "size": size,
                "is_image": (not is_dir) and lower in image_ext,
                "is_video": (not is_dir) and lower in video_ext,
            }
        )
    return rel_base, items


def _fs_to_scan_path(path: Path) -> str:
    """
    <html>/data/<user>/files[/sub] -> /<user>/files[/sub]
    """
    rel = path.resolve().relative_to(NEXTCLOUD_ROOT)
    suffix = str(rel).replace("\\", "/")
    base = f"/{NEXTCLOUD_OCC_USER}/files"
    return f"{base}/{suffix}".rstrip("/") if suffix else base


_occ_scan_lock = threading.Lock()

def _occ_scan(path: Path) -> None:
    if not NEXTCLOUD_ENABLED:
        return
    scan_path = _fs_to_scan_path(path if path.is_dir() else path.parent)
    cmd = (
        f"docker exec -u {NEXTCLOUD_DOCKER_OCC_UID} {NEXTCLOUD_CONTAINER} "
        f'php occ files:scan --path="{scan_path}"'
    )
    with _occ_scan_lock:
        try:
            subprocess.check_output(cmd, shell=True, stderr=subprocess.STDOUT, timeout=240, text=True)
        except Exception as e:
            logger.error(f"Error running occ scan for {scan_path}: {e}")


def _get_cpu_temperature_c() -> float | None:
    try:
        temps = psutil.sensors_temperatures()
        if not temps:
            return None
        if "coretemp" in temps:
            vals = [x.current for x in temps["coretemp"] if x.current is not None]
            return max(vals) if vals else None
        best: float | None = None
        for entries in temps.values():
            for entry in entries:
                if entry.current is not None:
                    best = entry.current if best is None else max(best, entry.current)
        return best
    except Exception:
        return None


_network_failure_notified_session = False


def _network_status_block() -> dict[str, object]:
    global _network_failure_notified_session
    port = _HATAOS_PORT
    local_access_url, diagnostic, ip_source = resolve_local_access_url_with_source(
        port=port,
        fallback_host_ip=_HOST_IP or None,
    )
    lan_resolved = bool(local_access_url)
    if lan_resolved:
        ip = local_access_url.replace("http://", "").split(":", 1)[0]
        _network_failure_notified_session = False
        local_ip: str | None = ip
    else:
        local_access_url = ""
        local_ip = None
        if not _network_failure_notified_session:
            add_notification(
                "system",
                f"Помилка мережі HataOS: не визначено LAN IPv4 для віджета. Деталі: {diagnostic}",
            )
            _network_failure_notified_session = True
    return {
        "local_ip": local_ip,
        "port": port,
        "local_access_url": local_access_url,
        "ip_source": ip_source,
        "lan_resolved": lan_resolved,
        "tunnel_active": _tunnel_active(),
    }


def _build_uptime() -> str:
    try:
        uptime_sec = max(0, int(time.time() - psutil.boot_time()))
    except Exception:
        return "Н/Д"
    days, rem = divmod(uptime_sec, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, _ = divmod(rem, 60)
    return f"{days}д {hours}г {minutes}хв" if days else f"{hours}г {minutes}хв"


def _read_power_wifi_state() -> dict[str, object]:
    path = Path(POWER_WIFI_STATE_FILE)
    state: dict[str, object] = {
        "power_lost_at": None,
        "internet_lost_at": None,
        "grid_voltage": None,
        "battery_percent": None,
        "load_watts": None,
        "grid_voltage_history": [],
    }
    if not path.exists():
        return state
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return state
    if isinstance(payload, dict):
        state.update(payload)
    return state


def _build_energy_block(power_state: dict[str, object]) -> dict[str, object]:
    ess: dict[str, object] | None = None
    hist_ess: list[float] = []
    try:
        from storage import energy_data as _ed

        _ed.ensure_energy_db()
        ess = _ed.get_latest_sample(max_age_sec=180)
        hist_ess = _ed.get_voltage_history(24)
    except Exception:
        ess = None
        hist_ess = []

    grid_online = power_state.get("power_lost_at") is None
    voltage = power_state.get("grid_voltage")
    battery = power_state.get("battery_percent")
    load = power_state.get("load_watts")
    history = power_state.get("grid_voltage_history")

    if isinstance(ess, dict):
        if ess.get("v_ac_input") is not None:
            voltage = ess["v_ac_input"]
        if ess.get("soc") is not None:
            battery = ess["soc"]
        if ess.get("p_load") is not None:
            load = ess["p_load"]
        try:
            vg = ess.get("v_ac_input")
            if vg is not None:
                grid_online = float(vg) > 30.0
        except (TypeError, ValueError):
            pass

    if hist_ess and len(hist_ess) >= 2:
        history = hist_ess
    if not isinstance(history, list) or not history:
        history = []

    def num(value: object, digits: int) -> float | None:
        # None = даних немає (інвертор не підключено); вигаданих чисел не підставляємо.
        return round(float(value), digits) if isinstance(value, (int, float)) else None

    percent = num(battery, 0)
    return {
        "grid": {"is_online": grid_online, "voltage_v": num(voltage, 1), "lost_at": power_state.get("power_lost_at")},
        "battery": {"percent": None if percent is None else max(0, min(100, int(percent)))},
        "load": {"watts": num(load, 0)},
        "voltage_history": [float(v) for v in history[:60]],
    }


def _eval_system_notifications(server: dict[str, object], disk: Any) -> None:
    """Пороги для журналу HataOS: ЦП > 80°C, вільно на / < 10 ГБ (з гістерезисом)."""
    wpath = Path(NOTIFICATION_WATCH_STATE_FILE)
    wpath.parent.mkdir(parents=True, exist_ok=True)
    try:
        st = json.loads(wpath.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, TypeError):
        st = {}
    if not isinstance(st, dict):
        st = {}
    cpu_hot = bool(st.get("cpu_hot"))
    disk_low = bool(st.get("disk_low"))
    changed = False
    temp = server.get("cpu_temp_c")
    if temp is not None:
        try:
            t = float(temp)
        except (TypeError, ValueError):
            t = None
        if t is not None:
            if t > 80.0:
                if not cpu_hot:
                    add_notification("system", f"Перегрів ЦП: {t:.1f}°C (поріг 80°C)")
                    cpu_hot = True
                    changed = True
            elif t <= 75.0 and cpu_hot:
                cpu_hot = False
                changed = True
    try:
        free_gb = float(disk.free) / (1024**3)
    except Exception:
        free_gb = None
    if free_gb is not None:
        if free_gb < 10.0:
            if not disk_low:
                add_notification(
                    "system",
                    f"Критично мало місця на диску: {free_gb:.1f} ГБ вільно (поріг 10 ГБ, розділ /)",
                )
                disk_low = True
                changed = True
        elif free_gb >= 12.0 and disk_low:
            disk_low = False
            changed = True
    if changed:
        st = {"cpu_hot": cpu_hot, "disk_low": disk_low}
        wpath.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")


def _split_torrents() -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    if qbc is None:
        return [], []
    try:
        torrents = qbc.torrents_info()
    except Exception:
        return [], []
    active: list[dict[str, object]] = []
    done: list[dict[str, object]] = []
    for t in torrents:
        progress = round(float(getattr(t, "progress", 0) or 0) * 100.0, 1)
        eta_val = int(getattr(t, "eta", 0) or 0)
        if eta_val <= 0 or eta_val >= 8640000:
            eta_text = "Н/Д"
        else:
            hh, rem = divmod(eta_val, 3600)
            mm, _ = divmod(rem, 60)
            eta_text = f"{hh}г {mm}хв" if hh else f"{mm}хв"
        item = {
            "hash": getattr(t, "hash", ""),
            "name": getattr(t, "name", "невідомо"),
            "progress": progress,
            "state": getattr(t, "state", "невідомо"),
            "speed_down": int(getattr(t, "dlspeed", 0) or 0),
            "eta_text": eta_text,
            "size": int(getattr(t, "size", 0) or 0),
        }
        (done if progress >= 100.0 else active).append(item)
    return active[:50], done[:50]


def _read_weather_settings() -> tuple[float, float, str]:
    fallback = (float(WEATHER_LAT), float(WEATHER_LON), WEATHER_CITY_LABEL)
    if not WEATHER_SETTINGS_FILE.exists():
        return fallback
    try:
        data = json.loads(WEATHER_SETTINGS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return fallback
    if not isinstance(data, dict):
        return fallback
    lat, lon = data.get("latitude"), data.get("longitude")
    if not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)):
        return fallback
    name = data.get("name")
    return float(lat), float(lon), name if isinstance(name, str) and name else fallback[2]


def _fetch_weather_for(lat: float, lon: float, city: str) -> dict[str, object]:
    try:
        res = requests.get(
            "https://api.open-meteo.com/v1/forecast",
            params={
                "latitude": lat,
                "longitude": lon,
                "timezone": "Europe/Kyiv",
                "current": "temperature_2m,relative_humidity_2m,surface_pressure,weather_code,wind_speed_10m",
            },
            timeout=(4, 8),
        )
        res.raise_for_status()
        cur = res.json().get("current", {})
        pressure_hpa = cur.get("surface_pressure")
        pressure_mmhg = (
            None if pressure_hpa is None else int(round(float(pressure_hpa) * 0.75006156))
        )
        wind_kmh = cur.get("wind_speed_10m")
        wind_ms = None if wind_kmh is None else float(wind_kmh) / 3.6
        weather_code = cur.get("weather_code")
        temp_v = cur.get("temperature_2m")
        hum_v = cur.get("relative_humidity_2m")
        w_rounded = round(wind_ms, 1) if wind_ms is not None else None
        return {
            "city": city,
            "temperature_c": temp_v,
            "temp": temp_v,
            "humidity": hum_v,
            "pressure_hpa": pressure_hpa,
            "pressure_mmhg": pressure_mmhg,
            "pressure": pressure_mmhg,
            "wind_m_s": w_rounded,
            "wind_speed": w_rounded,
            "weather_code": weather_code,
            "emoji": wmo_weather_emoji(int(weather_code)) if weather_code is not None else "🌤️",
            "updated_at": datetime.now().strftime("%H:%M"),
            "lat": lat,
            "lon": lon,
        }
    except Exception:
        return {
            "city": city,
            "temperature_c": None,
            "temp": None,
            "humidity": None,
            "pressure_hpa": None,
            "pressure_mmhg": None,
            "pressure": None,
            "wind_m_s": None,
            "wind_speed": None,
            "weather_code": None,
            "emoji": "🌤️",
            "updated_at": datetime.now().strftime("%H:%M"),
            "lat": lat,
            "lon": lon,
        }


def _fetch_weather_now() -> dict[str, object]:
    lat, lon, city = _read_weather_settings()
    return _fetch_weather_for(lat, lon, city)


def _build_geo_label(item: dict[str, object], fallback: str) -> str:
    name = str(item.get("name") or fallback).strip()
    admin1 = str(item.get("admin1") or "").strip()
    admin2 = str(item.get("admin2") or "").strip()
    country = str(item.get("country") or "").strip()
    suffix_parts = [x for x in [admin2, admin1, country] if x]
    return f"{name}, {', '.join(suffix_parts)}" if suffix_parts else name


def _geocode_city_options(city: str, limit: int = 5) -> list[dict[str, object]]:
    q = city.strip()
    if not q:
        return []
    def _request(name: str) -> list[dict[str, object]]:
        res = requests.get(
            "https://geocoding-api.open-meteo.com/v1/search",
            params={"name": name, "count": max(10, min(20, limit * 2)), "language": "uk", "format": "json"},
            timeout=(5, 20),
        )
        res.raise_for_status()
        data = res.json().get("results", [])
        out: list[dict[str, object]] = []
        for row in data:
            try:
                lat = float(row["latitude"])
                lon = float(row["longitude"])
            except Exception:
                continue
            label = _build_geo_label(row, q)
            out.append(
                {
                    "name": str(row.get("name") or q),
                    "admin1": row.get("admin1"),
                    "admin2": row.get("admin2"),
                    "country": row.get("country"),
                    "lat": lat,
                    "lon": lon,
                    "label": label,
                }
            )
        return out[:limit]

    try:
        primary = _request(q)
        if primary:
            return primary
        # Як у боті: fallback з країною для малих населених пунктів.
        return _request(f"{q} Ukraine")
    except Exception:
        return []


def _parse_coords_text(raw: str) -> tuple[float, float] | None:
    text = raw.strip()
    if not text:
        return None
    parts = [p.strip() for p in text.split(",")]
    if len(parts) != 2:
        return None
    try:
        lat = float(parts[0])
        lon = float(parts[1])
    except ValueError:
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    return lat, lon


def _safe_lat_lon(lat: float | None, lon: float | None) -> tuple[float, float] | None:
    if lat is None or lon is None:
        return None
    try:
        la = float(lat)
        lo = float(lon)
    except Exception:
        return None
    if not (math.isfinite(la) and math.isfinite(lo)):
        return None
    if not (-90 <= la <= 90 and -180 <= lo <= 180):
        return None
    return la, lo


def _coerce_optional_float(v: object) -> float | None:
    """Query-параметри часто приходять рядком; FastAPI інакше може відповісти 422."""
    if v is None:
        return None
    if isinstance(v, bool):
        return None
    s = str(v).strip()
    if s == "":
        return None
    try:
        f = float(s.replace(",", "."))
    except (TypeError, ValueError):
        return None
    if not math.isfinite(f):
        return None
    return f


def _now_kyiv() -> datetime:
    """Локальний «зараз» для розбиття today/tomorrow (узгоджено з Open-Meteo timezone)."""
    try:
        return datetime.now(ZoneInfo("Europe/Kyiv"))
    except Exception:  # pragma: no cover
        try:
            from backports.zoneinfo import ZoneInfo as ZoneInfoBr  # type: ignore[import-not-found]

            return datetime.now(ZoneInfoBr("Europe/Kyiv"))
        except Exception:
            try:
                import pytz

                return datetime.now(pytz.timezone("Europe/Kyiv"))
            except Exception:
                return datetime.utcnow()


def _resolve_weather_geo(
    *,
    city: str | None,
    coords: str | None,
    lat_raw: object,
    lon_raw: object,
) -> tuple[float, float, str]:
    """
    Координати для прогнозу. Завжди повертає валідну трійку;
    останній fallback — data/weather_settings.json або місто з config.
    """
    la = _coerce_optional_float(lat_raw)
    lo = _coerce_optional_float(lon_raw)
    pair = _safe_lat_lon(la, lo)
    if pair is not None:
        a, b = pair
        return (a, b, f"{a:.5f}, {b:.5f}")
    if coords:
        parsed = _parse_coords_text(coords)
        if parsed is not None:
            a, b = parsed
            return (a, b, f"{a:.5f}, {b:.5f}")
    city_name = (city or "").strip()
    if city_name:
        options = _geocode_city_options(city_name, limit=5)
        if options:
            first = options[0]
            return (float(first["lat"]), float(first["lon"]), str(first["label"]))
    s_lat, s_lon, s_name = _read_weather_settings()
    return (s_lat, s_lon, s_name)


def _parse_uploads_wallpaper_filename(public_path: str) -> str | None:
    """Повертає безпечне ім'я файлу в uploads/ або None."""
    u = (public_path or "").strip()
    if not u.startswith("/static/uploads/"):
        return None
    name = u[len("/static/uploads/") :]
    if not name or "/" in name or "\\" in name or ".." in name:
        return None
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,200}", name):
        return None
    return name


def _delete_uploads_wallpaper_file(public_path: str) -> None:
    fname = _parse_uploads_wallpaper_filename(public_path)
    if not fname:
        return
    path = (UPLOADS_DIR / fname).resolve()
    try:
        path.relative_to(UPLOADS_DIR.resolve())
    except ValueError:
        return
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _legacy_wallpaper_public_url() -> str | None:
    if not WALLPAPER_DIR.is_dir():
        return None
    paths = sorted(WALLPAPER_DIR.glob(f"{WALLPAPER_BASENAME}.*"))
    if not paths:
        return None
    rel = paths[0].relative_to(STATIC_DIR).as_posix()
    return f"/static/{rel}"


def _wallpaper_public_url() -> str | None:
    journals_store.ensure_journals_db()
    stored = (journals_store.ui_settings_get("wallpaper_path") or "").strip()
    if stored:
        fname = _parse_uploads_wallpaper_filename(stored)
        if fname and (UPLOADS_DIR / fname).is_file():
            return f"/static/uploads/{fname}"
        if stored.startswith("/static/"):
            disk = (STATIC_DIR / stored[len("/static/") :]).resolve()
            try:
                disk.relative_to(STATIC_DIR.resolve())
            except ValueError:
                return _legacy_wallpaper_public_url()
            if disk.is_file():
                return stored
    return _legacy_wallpaper_public_url()


def _clear_wallpaper_files() -> None:
    if not WALLPAPER_DIR.is_dir():
        return
    for p in WALLPAPER_DIR.glob(f"{WALLPAPER_BASENAME}.*"):
        try:
            p.unlink()
        except OSError:
            pass


def _validate_window_bg(value: str) -> str:
    v = (value or "").strip()
    if not v:
        return "rgba(15,23,42,0.6)"
    if _WINDOW_BG_RE.fullmatch(v):
        return v
    if re.fullmatch(r"#[0-9a-fA-F]{3,8}", v):
        return v
    raise HTTPException(status_code=400, detail="Недозволений формат window_bg (очікується rgba(...) або #hex).")


def _validate_panel_style(value: str | None) -> str:
    s = (value or "").strip().lower()
    if not s:
        return "frost"
    if s not in ("solid", "frost", "clear"):
        raise HTTPException(
            status_code=400,
            detail="panel_style має бути solid, frost або clear.",
        )
    return s


_ACCENT_HEX_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")


def _validate_custom_accent_color(value: str | None) -> str:
    """Порожній рядок — скинути акцент до дефолту в UI."""
    if value is None:
        return ""
    v = (value or "").strip()
    if not v:
        return ""
    if not _ACCENT_HEX_RE.fullmatch(v):
        raise HTTPException(
            status_code=400,
            detail="custom_accent_color має бути у форматі #rgb або #rrggbb.",
        )
    if len(v) == 4:
        r, g, b = v[1], v[2], v[3]
        v = f"#{r}{r}{g}{g}{b}{b}"
    return v.lower()


def _validate_dash_preferences_json(value: str | None) -> str:
    """Обмежений JSON для порядку/видимості віджетів головного екрану."""
    if value is None:
        return ""
    raw = (value or "").strip()
    if not raw:
        return ""
    if len(raw) > 16_384:
        raise HTTPException(status_code=400, detail="dash_preferences_json завеликий.")
    try:
        obj: Any = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise HTTPException(
            status_code=400,
            detail="dash_preferences_json не є валідним JSON.",
        ) from exc
    if not isinstance(obj, dict):
        raise HTTPException(status_code=400, detail="dash_preferences_json має бути об'єктом.")
    return raw


def _load_dashboard_tiles_raw() -> list[dict[str, Any]]:
    if not DASHBOARD_TILES_FILE.is_file():
        return []
    try:
        raw_any: Any = json.loads(DASHBOARD_TILES_FILE.read_text(encoding="utf-8"))
        if isinstance(raw_any, list):
            return [x for x in raw_any if isinstance(x, dict)]
        if isinstance(raw_any, dict):
            t = raw_any.get("tiles")
            if isinstance(t, list):
                return [x for x in t if isinstance(x, dict)]
    except (OSError, json.JSONDecodeError):
        pass
    return []


def _save_dashboard_tiles(tiles: list[dict[str, Any]]) -> None:
    DASHBOARD_TILES_FILE.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "tiles": tiles,
        "updated": datetime.now(ZoneInfo("Europe/Kyiv")).isoformat(),
    }
    tmp = DASHBOARD_TILES_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(DASHBOARD_TILES_FILE)


@app.get("/api/v1/ui/settings")
async def api_ui_settings_get() -> dict[str, str | None]:
    journals_store.ensure_journals_db()
    all_s = journals_store.ui_settings_get_all()
    window_bg = (all_s.get("window_bg") or "").strip() or "rgba(15,23,42,0.6)"
    url = _wallpaper_public_url()
    panel_style = (all_s.get("panel_style") or "").strip().lower() or "frost"
    if panel_style not in ("solid", "frost", "clear"):
        panel_style = "frost"
    dash_j = (all_s.get("dash_preferences_json") or "").strip() or None
    accent = (all_s.get("custom_accent_color") or "").strip() or None
    return {
        "window_bg": window_bg,
        "wallpaper_url": url,
        "panel_style": panel_style,
        "dash_preferences_json": dash_j,
        "custom_accent_color": accent,
    }


@app.post("/api/v1/ui/settings")
async def api_ui_settings_post(payload: UISettingsPayload) -> dict[str, str | None]:
    if (
        payload.window_bg is None
        and payload.wallpaper_path is None
        and payload.panel_style is None
        and payload.dash_preferences_json is None
        and payload.custom_accent_color is None
    ):
        raise HTTPException(status_code=400, detail="Немає полів для оновлення.")
    journals_store.ensure_journals_db()
    updates: dict[str, str] = {}
    if payload.window_bg is not None:
        updates["window_bg"] = _validate_window_bg(payload.window_bg)
    if payload.wallpaper_path is not None:
        raw = (payload.wallpaper_path or "").strip()
        if not raw:
            prev = (journals_store.ui_settings_get("wallpaper_path") or "").strip()
            _delete_uploads_wallpaper_file(prev)
            updates["wallpaper_path"] = ""
            _clear_wallpaper_files()
        else:
            if not raw.startswith("/static/uploads/"):
                raise HTTPException(
                    status_code=400,
                    detail="wallpaper_path має починатися з /static/uploads/",
                )
            fname = _parse_uploads_wallpaper_filename(raw)
            if not fname or not (UPLOADS_DIR / fname).is_file():
                raise HTTPException(status_code=400, detail="Файл шпалер не знайдено в uploads/.")
            prev = (journals_store.ui_settings_get("wallpaper_path") or "").strip()
            if prev and prev != raw:
                _delete_uploads_wallpaper_file(prev)
            updates["wallpaper_path"] = raw
            _clear_wallpaper_files()
    if payload.panel_style is not None:
        updates["panel_style"] = _validate_panel_style(payload.panel_style)
    if payload.dash_preferences_json is not None:
        validated = _validate_dash_preferences_json(payload.dash_preferences_json)
        updates["dash_preferences_json"] = validated
    if payload.custom_accent_color is not None:
        updates["custom_accent_color"] = _validate_custom_accent_color(
            payload.custom_accent_color
        )
    if updates:
        journals_store.ui_settings_set_many(updates)
    return await api_ui_settings_get()


@app.get("/api/v1/dashboard/tiles")
async def api_dashboard_tiles_get() -> dict[str, Any]:
    raw = _load_dashboard_tiles_raw()
    clean: list[dict[str, str]] = []
    for item in raw:
        tid = str(item.get("id") or "").strip()
        title = str(item.get("title") or "").strip()
        url = str(item.get("url") or "").strip()
        if not tid or not title or not url.startswith(("http://", "https://")):
            continue
        icon = str(item.get("icon_class") or "fa-solid fa-link").strip() or "fa-solid fa-link"
        clean.append({"id": tid, "title": title, "url": url, "icon_class": icon})
    return {"tiles": clean}


@app.put("/api/v1/dashboard/tiles")
async def api_dashboard_tiles_put(payload: DashboardTilesState) -> dict[str, Any]:
    out = [t.model_dump() for t in payload.tiles]
    _save_dashboard_tiles(out)
    return {"ok": True, "tiles": out}


@app.get("/api/v1/wallpaper")
async def api_wallpaper_info() -> dict[str, str | None]:
    return {"url": _wallpaper_public_url()}


@app.post("/api/v1/wallpaper")
async def api_wallpaper_upload(file: UploadFile = File(...)) -> dict[str, str]:
    journals_store.ensure_journals_db()
    UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    ext = Path(file.filename or "wallpaper.jpg").suffix.lower()
    if ext not in _WALLPAPER_EXTS:
        ext = ".jpg"
    prev = (journals_store.ui_settings_get("wallpaper_path") or "").strip()
    if prev:
        _delete_uploads_wallpaper_file(prev)
    _clear_wallpaper_files()
    unique = f"wall_{int(time.time())}_{uuid.uuid4().hex[:10]}{ext}"
    dest = UPLOADS_DIR / unique
    written = 0
    chunk_size = 1024 * 1024
    try:
        with dest.open("wb") as out:
            while True:
                chunk = await file.read(chunk_size)
                if not chunk:
                    break
                written += len(chunk)
                if written > MAX_WALLPAPER_BYTES:
                    raise HTTPException(
                        status_code=413,
                        detail="Файл завеликий для завантаження (ліміт 40 МБ).",
                    )
                out.write(chunk)
    except HTTPException:
        dest.unlink(missing_ok=True)
        raise
    except OSError as exc:
        dest.unlink(missing_ok=True)
        raise HTTPException(status_code=500, detail=f"Не вдалося зберегти файл: {exc}") from exc
    if written == 0:
        dest.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail="Порожній файл.")
    public_url = f"/static/uploads/{unique}"
    journals_store.ui_settings_set("wallpaper_path", public_url)
    return {"url": public_url}


@app.delete("/api/v1/wallpaper")
async def api_wallpaper_delete() -> dict[str, str]:
    journals_store.ensure_journals_db()
    prev = (journals_store.ui_settings_get("wallpaper_path") or "").strip()
    if prev:
        _delete_uploads_wallpaper_file(prev)
    journals_store.ui_settings_set("wallpaper_path", "")
    _clear_wallpaper_files()
    return {"status": "ok"}


def _safe_convert_upload_name(name: str) -> str:
    base = Path(name or "file").name
    if not base or base in (".", "..") or "/" in base or "\\" in base or ".." in base:
        return "upload.bin"
    return base[:220]


def _classify_convert_upload(filename: str, content_type: str) -> str:
    name = (filename or "").lower()
    mime = (content_type or "").lower()
    if name.endswith((".doc", ".docx")) or "wordprocessingml.document" in mime or mime == "application/msword":
        return "word"
    if mime.startswith("image/"):
        return "image"
    for ext in (
        ".jpg",
        ".jpeg",
        ".png",
        ".webp",
        ".gif",
        ".bmp",
        ".tif",
        ".tiff",
        ".avif",
        ".heic",
        ".heif",
    ):
        if name.endswith(ext):
            return "image"
    if mime.startswith("video/") or name.endswith((".mp4", ".webm", ".mov", ".mkv", ".avi")):
        return "video"
    return "unsupported"


@app.post("/api/v1/convert/file")
async def api_convert_file(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    image_target: str = Form("png"),
) -> FileResponse:
    """Зображення → JPG/PNG (Pillow), Word .doc/.docx → PDF (LibreOffice). Тимчасові файли в CONVERT_TEMP_DIR/hataos/."""
    session = Path(CONVERT_TEMP_DIR) / "hataos" / uuid.uuid4().hex
    session.mkdir(parents=True, exist_ok=True)
    try:
        raw_name = _safe_convert_upload_name(file.filename or "")
        kind = _classify_convert_upload(raw_name, file.content_type or "")
        if kind == "video":
            rm_tree(session)
            raise HTTPException(
                status_code=400,
                detail="Відео в швидкому конвертері не підтримується — використай Telegram-бота.",
            )
        if kind == "unsupported":
            rm_tree(session)
            raise HTTPException(
                status_code=400,
                detail="Підтримуються зображення та документи Word (.doc, .docx).",
            )

        in_path = session / raw_name
        written = 0
        chunk_size = 1024 * 1024
        with in_path.open("wb") as out:
            while True:
                chunk = await file.read(chunk_size)
                if not chunk:
                    break
                written += len(chunk)
                if written > TELEGRAM_UPLOAD_MAX_BYTES:
                    rm_tree(session)
                    raise HTTPException(
                        status_code=413,
                        detail=f"Файл завеликий (ліміт {TELEGRAM_UPLOAD_MAX_BYTES // (1024 * 1024)} МБ).",
                    )
                out.write(chunk)
        if written == 0:
            rm_tree(session)
            raise HTTPException(status_code=400, detail="Порожній файл.")

        fmt = (image_target or "png").strip().lower()
        if fmt == "jpeg":
            fmt = "jpg"
        if fmt not in ("jpg", "png"):
            fmt = "png"

        if kind == "word":
            out_path = await asyncio.to_thread(docx_to_pdf, in_path, session)
            out_name = out_path.name
        else:
            ext = fmt
            out_path = session / f"{in_path.stem}.{ext}"
            await asyncio.to_thread(image_convert, in_path, out_path, target=ext)
            out_name = out_path.name

        background_tasks.add_task(rm_tree, session)
        return FileResponse(
            str(out_path),
            filename=out_name,
            media_type="application/octet-stream",
        )
    except HTTPException:
        raise
    except Exception as exc:
        rm_tree(session)
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post("/api/v1/convert/url")
async def api_convert_url(
    background_tasks: BackgroundTasks,
    payload: ConvertUrlPayload,
) -> FileResponse:
    """Завантаження з YouTube тощо через yt-dlp у temp_convert; mp3 (аудіо) або mp4 (відео)."""
    raw_url = (payload.url or "").strip()
    if not raw_url.startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="Потрібне посилання http/https.")
    fmt = (payload.format or "mp4").strip().lower()
    if fmt not in ("mp3", "mp4"):
        raise HTTPException(status_code=400, detail="Формат: mp3 або mp4.")
    audio_mp3 = fmt == "mp3"
    quality = normalize_ytdlp_quality(payload.quality) if not audio_mp3 else "Best"
    max_h = ytdlp_quality_max_height(quality) if not audio_mp3 else None
    session = Path(CONVERT_TEMP_DIR) / "hataos" / uuid.uuid4().hex
    session.mkdir(parents=True, exist_ok=True)
    try:

        def _download() -> Path:
            return yt_dlp_download(
                raw_url, session, audio_mp3=audio_mp3, quality=quality
            )

        out_path = await asyncio.to_thread(_download)
        if not audio_mp3:
            safe_mp4 = session / f"{out_path.stem}_browser_safe.mp4"
            await asyncio.to_thread(
                video_reencode_mp4_browser_safe,
                out_path,
                safe_mp4,
                max_video_height=max_h,
            )
            try:
                out_path.unlink(missing_ok=True)
            except OSError:
                pass
            out_path = safe_mp4
    except subprocess.CalledProcessError as exc:
        rm_tree(session)
        err = (exc.stderr or exc.stdout or str(exc)) or ""
        tail = err.strip()[-1200:] if err else "yt-dlp завершився з помилкою."
        try:
            add_notification(
                "converter",
                (
                    "HataOS POST /api/v1/convert/url (CalledProcessError)\n"
                    f"{traceback.format_exc()}\n\nstderr/stdout:\n{err}"
                )[-10000:],
            )
        except Exception:
            pass
        raise HTTPException(status_code=502, detail=tail) from None
    except subprocess.TimeoutExpired:
        rm_tree(session)
        raise HTTPException(status_code=504, detail="Таймаут завантаження (yt-dlp).") from None
    except RuntimeError as exc:
        rm_tree(session)
        if str(exc) == "TikTok Timeout":
            raise HTTPException(status_code=504, detail="TikTok Timeout") from exc
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        rm_tree(session)
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except HTTPException:
        raise
    except Exception as exc:
        rm_tree(session)
        try:
            add_notification(
                "converter",
                f"HataOS POST /api/v1/convert/url\n{traceback.format_exc()}"[-10000:],
            )
        except Exception:
            pass
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    media = "audio/mpeg" if audio_mp3 else "video/mp4"
    background_tasks.add_task(rm_tree, session)
    return FileResponse(
        str(out_path),
        filename=out_path.name,
        media_type=media,
    )


@app.get("/api/v1/files/system/list")
async def api_system_files_list(path: str | None = Query(None)) -> dict[str, Any]:
    rel_base, items = list_system_files(path)
    return {
        "ok": True,
        "home": str(SYSTEM_FILES_ROOT),
        "current_path": rel_base,
        "items": items,
        "quick_folders": _system_quick_folders(),
    }


@app.post("/api/v1/files/system/upload")
async def api_system_files_upload(
    path: str = Form(""),
    files: list[UploadFile] = File(...),
) -> dict[str, object]:
    """Завантаження файлів і дерева (webkitRelativePath у полі filename)."""
    if not files:
        raise HTTPException(status_code=400, detail="Немає файлів.")
    try:
        target_dir = _resolve_under_system_home(path.strip() or None)
    except HTTPException:
        raise
    target_dir.mkdir(parents=True, exist_ok=True)
    uploaded: list[str] = []
    chunk_size = 1024 * 1024
    root = SYSTEM_FILES_ROOT.resolve()
    try:
        for f in files:
            rel = _upload_relpath_safe(f.filename or "file.bin")
            if not rel:
                continue
            dst = (target_dir / rel).resolve()
            try:
                dst.relative_to(root)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail="Невірна назва файлу.") from exc
            dst.parent.mkdir(parents=True, exist_ok=True)
            written = 0
            with dst.open("wb") as out:
                while True:
                    chunk = await f.read(chunk_size)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > _NEXTCLOUD_UPLOAD_MAX_BYTES:
                        dst.unlink(missing_ok=True)
                        raise HTTPException(
                            status_code=413,
                            detail=f"Файл завеликий (ліміт {_NEXTCLOUD_UPLOAD_MAX_BYTES // (1024 * 1024)} МБ).",
                        )
                    out.write(chunk)
            uploaded.append(rel)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    return {"status": "ok", "uploaded": uploaded}


@app.get("/api/v1/files/system/file")
async def api_system_files_download(path: str = Query(..., min_length=1)) -> FileResponse:
    p = _resolve_under_system_home(path.strip())
    if not p.is_file():
        raise HTTPException(status_code=404, detail="Файл не знайдено.")
    media, _ = mimetypes.guess_type(str(p))
    safe = p.name.replace('"', "")
    return FileResponse(
        str(p),
        media_type=media or "application/octet-stream",
        filename=safe,
        headers={"Accept-Ranges": "bytes", "Cache-Control": "private, no-store"},
    )


@app.get("/api/v1/files/system/folder-zip")
async def api_system_folder_zip(
    path: str = Query(..., min_length=1),
    background_tasks: BackgroundTasks = None,
) -> FileResponse:
    folder = _resolve_under_system_home(path.strip())
    if not folder.is_dir():
        raise HTTPException(status_code=404, detail="Папку не знайдено.")

    def _build_zip(src: Path) -> Path:
        tmp = tempfile.NamedTemporaryFile(prefix="hataos_", suffix=".zip", delete=False)
        tmp_path = Path(tmp.name)
        tmp.close()
        with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for root, _dirs, files in os.walk(src):
                for fn in files:
                    fp = Path(root) / fn
                    rel = str(fp.relative_to(src)).replace("\\", "/")
                    zf.write(fp, rel)
        return tmp_path

    zip_path = await asyncio.to_thread(_build_zip, folder)
    filename = f"{folder.name or 'folder'}.zip"
    if background_tasks is not None:
        background_tasks.add_task(lambda p=str(zip_path): Path(p).unlink(missing_ok=True))
    return FileResponse(
        str(zip_path),
        media_type="application/zip",
        filename=filename,
        headers={"Cache-Control": "private, no-store"},
    )


@app.delete("/api/v1/files/system/item")
async def api_system_files_delete(path: str = Query(..., min_length=1)) -> dict[str, str]:
    p = _resolve_under_system_home(path.strip())
    if p.resolve() == SYSTEM_FILES_ROOT.resolve():
        raise HTTPException(
            status_code=400,
            detail=f"Не можна видалити корінь оглядача ({SYSTEM_FILES_ROOT}).",
        )
    if not p.exists():
        raise HTTPException(status_code=404, detail="Не знайдено.")

    def _unlink() -> None:
        if p.is_dir():
            shutil.rmtree(p)
        else:
            p.unlink()

    await asyncio.to_thread(_unlink)
    return {"status": "ok"}


@app.post("/api/v1/files/system/action")
async def api_system_files_action(payload: SystemFileActionPayload) -> dict[str, Any]:
    """Копіювання або переміщення файлу чи теки в межах SYSTEM_FILES_ROOT; dest — відносний шлях до теки призначення."""
    src_rel = (payload.src or "").strip()
    dest_rel = (payload.dest or "").strip()
    if not src_rel:
        raise HTTPException(status_code=400, detail="Параметр src порожній.")
    try:
        src_path = _resolve_under_system_home(src_rel)
        dest_dir = _resolve_under_system_home(dest_rel or None)
    except HTTPException:
        raise
    if not src_path.exists():
        raise HTTPException(status_code=404, detail="Джерело не знайдено.")
    if not src_path.is_file() and not src_path.is_dir():
        raise HTTPException(status_code=400, detail="Джерело має бути файлом або текою.")
    if not dest_dir.is_dir():
        raise HTTPException(status_code=400, detail="Призначення має бути існуючою текою.")
    target = dest_dir / src_path.name
    try:
        if src_path.resolve() == target.resolve():
            raise HTTPException(status_code=400, detail="Джерело і призначення збігаються.")
    except HTTPException:
        raise
    except OSError as exc:
        raise HTTPException(
            status_code=400, detail=f"Неможливо перевірити шлях: {exc.strerror or exc}"
        ) from exc
    if target.exists():
        raise HTTPException(
            status_code=400, detail="У теці призначення вже є елемент з такою назвою."
        )
    if src_path.is_dir() and _fs_dest_inside_src(src_path, dest_dir):
        raise HTTPException(
            status_code=400,
            detail="Тека призначення не може бути всередині копійованої чи переміщуваної теки.",
        )

    def _io() -> None:
        if src_path.is_file():
            if payload.action == "copy":
                shutil.copy2(str(src_path), str(target))
            else:
                shutil.move(str(src_path), str(target))
        elif payload.action == "copy":
            shutil.copytree(str(src_path), str(target), symlinks=False, dirs_exist_ok=False)
        else:
            shutil.move(str(src_path), str(target))

    try:
        await asyncio.to_thread(_io)
    except OSError as exc:
        op = "скопіювати" if payload.action == "copy" else "перемістити"
        hint = exc.strerror or str(exc)
        raise HTTPException(
            status_code=400,
            detail=f"Не вдалося {op} (можливо зайнято або немає прав на запис): {hint}",
        ) from exc
    rel_target = str(target.resolve().relative_to(SYSTEM_FILES_ROOT)).replace("\\", "/")
    return {"ok": True, "path": rel_target}


@app.get("/", response_class=FileResponse)
async def index() -> FileResponse:
    # Без цього телефони (Samsung тощо) довго тримають старий index.html без нових кнопок UI.
    return FileResponse(
        STATIC_DIR / "index.html",
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate",
            "Pragma": "no-cache",
        },
    )


@app.get("/api/v1/energy/dess")
async def api_dess_energy_file() -> dict[str, Any]:
    if not DESS_ENERGY_JSON_PATH.is_file():
        return {"ok": False, "updated_at": None, "energy": None}
    try:
        raw = json.loads(DESS_ENERGY_JSON_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, TypeError):
        return {"ok": False, "updated_at": None, "energy": None}
    if not isinstance(raw, dict):
        return {"ok": False, "updated_at": None, "energy": None}
    energy = raw.get("energy")
    if not isinstance(energy, dict):
        return {"ok": False, "updated_at": raw.get("updated_at"), "energy": None}
    updated = raw.get("updated_at")
    return {
        "ok": True,
        "updated_at": updated if isinstance(updated, str) else None,
        "energy": energy,
    }


def _notifications_response(limit: int) -> dict[str, Any]:
    lim = max(1, min(int(limit), 50))
    return {"ok": True, "items": list_notifications(limit=lim)}


@app.get("/api/v1/notifications")
async def api_notifications_v1(limit: int = 30) -> dict[str, Any]:
    return _notifications_response(limit)


@app.get("/api/notifications")
async def api_notifications_alias(limit: int = 30) -> dict[str, Any]:
    return _notifications_response(limit)


@app.post("/api/v1/notifications")
async def api_notifications_create(payload: NotificationPayload) -> dict[str, Any]:
    msg = (payload.message or "").strip()
    if not msg:
        raise HTTPException(status_code=400, detail="Порожнє повідомлення.")
    item = add_notification((payload.type or "ui").strip(), msg)
    return {"ok": True, "item": item}


_cached_weather: dict[str, object] = {}
_cached_weather_time: float = 0.0

def _collect_status() -> dict[str, object]:
    global _cached_weather, _cached_weather_time
    power = _read_power_wifi_state()
    memory = psutil.virtual_memory()
    cpu_percent = psutil.cpu_percent(interval=0.15)
    disk = psutil.disk_usage("/")
    battery = psutil.sensors_battery()
    cpu_temp = _get_cpu_temperature_c()
    active, completed = _split_torrents()
    server_block: dict[str, object] = {
        "name": server_name(),
        "uptime": _build_uptime(),
        "cpu_temp_c": None if cpu_temp is None else round(float(cpu_temp), 1),
        "cpu_percent": round(float(cpu_percent), 1),
        "memory_percent": round(float(memory.percent), 1),
        "memory_used_mb": int(memory.used / (1024 * 1024)),
        "memory_total_mb": int(memory.total / (1024 * 1024)),
        "disk_percent": round(float(disk.percent), 1),
        "disk_used_gb": round(float(disk.used) / (1024 * 1024 * 1024), 1),
        "disk_total_gb": round(float(disk.total) / (1024 * 1024 * 1024), 1),
        "cpu_model": cpu_model(),
        "laptop_battery_percent": None if battery is None else int(battery.percent),
        "laptop_battery_plugged": None if battery is None else bool(battery.power_plugged),
    }
    try:
        _eval_system_notifications(server_block, disk)
    except Exception:
        pass
    net = _network_status_block()
    
    current_time = time.time()
    if current_time - _cached_weather_time > 600 or not _cached_weather:
        _cached_weather = _fetch_weather_now()
        _cached_weather_time = current_time

    return {
        "server": server_block,
        "network": net,
        "local_access_url": net.get("local_access_url"),
        "energy": _build_energy_block(power),
        "weather": _cached_weather,
        "torrents": {"active": active, "completed": completed},
    }

@app.get("/api/v1/status")
async def api_status() -> dict[str, object]:
    return await asyncio.to_thread(_collect_status)


@app.get("/api/status", include_in_schema=False)
async def api_status_alias() -> dict[str, object]:
    """Сумісність: старі клієнти / проксі без /v1."""
    return await api_status()


@app.post("/api/v1/system/tunnel/toggle")
async def api_tunnel_toggle() -> dict[str, object]:
    active = _tunnel_active()
    ok, err = _tunnel_set_running(not active)
    if not ok:
        raise HTTPException(status_code=500, detail=err or "Не вдалося змінити стан тунелю.")
    time.sleep(0.4)
    new_active = _tunnel_active()
    return {"ok": True, "tunnel_active": new_active}


@app.post("/api/v1/tunnel/toggle", include_in_schema=False)
async def api_tunnel_toggle_alias() -> dict[str, object]:
    """Сумісність зі старим шляхом (кеш фронту)."""
    return await api_tunnel_toggle()


@app.get("/api/v1/torrents")
async def api_torrents() -> dict[str, object]:
    active, completed = await asyncio.to_thread(_split_torrents)
    return {"active": active, "completed": completed, "categories": TORRENT_DESTINATIONS}


@app.post("/api/v1/torrents/action")
async def api_torrent_action(payload: TorrentActionPayload) -> dict[str, str]:
    if qbc is None:
        raise HTTPException(status_code=503, detail="qBittorrent недоступний.")
    h = payload.torrent_hash.strip()
    if not h:
        raise HTTPException(status_code=400, detail="Порожній hash.")
    action = payload.action.strip().lower()
    try:
        if action == "pause":
            await asyncio.to_thread(qbc.torrents_pause, torrent_hashes=h)
        elif action == "resume":
            await asyncio.to_thread(qbc.torrents_resume, torrent_hashes=h)
        elif action == "delete":
            await asyncio.to_thread(qbc.torrents_delete, torrent_hashes=h, delete_files=True)
        else:
            raise HTTPException(status_code=400, detail="Невідома дія.")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Помилка qBittorrent: {exc}") from exc
    return {"status": "ok"}


@app.post("/api/v1/torrents/upload")
async def api_torrent_upload(category: str = Form(...), torrent_file: UploadFile = File(...)) -> dict[str, str]:
    if qbc is None:
        raise HTTPException(status_code=503, detail="qBittorrent недоступний.")
    cat = category.strip().lower()
    if cat not in TORRENT_DESTINATIONS:
        raise HTTPException(status_code=400, detail="Невідома категорія.")
    if not torrent_file.filename.lower().endswith(".torrent"):
        raise HTTPException(status_code=400, detail="Файл має бути .torrent")
    content = await torrent_file.read()
    if not content:
        raise HTTPException(status_code=400, detail="Порожній файл.")
    try:
        await asyncio.to_thread(
            qbc.torrents_add,
            torrent_files=content,
            use_auto_tmm=False,
            save_path=TORRENT_DESTINATIONS[cat],
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Не вдалося додати торрент: {exc}") from exc
    return {"status": "ok"}


@app.get("/api/v1/journals")
async def api_journals() -> dict[str, object]:
    journals_store.ensure_journals_db()
    now = datetime.now()
    journals_with_counts = journals_store.list_journals_with_counts()
    return {
        "journals": journals_with_counts,
        "totals": journals_store.monthly_income_expense_totals(now.year, now.month),
        "latest_entries": journals_store.latest_entries_global(limit=10),
    }


@app.get("/api/v1/journals/budget-expenses-by-category")
async def api_budget_expenses_by_category(year: int | None = None, month: int | None = None) -> dict[str, object]:
    """Витрати лише з журналу «Бюджет», згруповані за category (для веб-звіту)."""
    now = datetime.now()
    y = int(year or now.year)
    m = int(month or now.month)
    rows = journals_store.monthly_budget_expense_by_category(y, m)
    return {"year": y, "month": m, "categories": rows}


@app.get("/api/v1/journals/month-report")
async def api_journals_month_report(year: int | None = None, month: int | None = None) -> dict[str, object]:
    now = datetime.now()
    y = int(year or now.year)
    m = int(month or now.month)
    totals = journals_store.monthly_income_expense_totals(y, m)
    month_name_uk = [
        "січень", "лютий", "березень", "квітень", "травень", "червень",
        "липень", "серпень", "вересень", "жовтень", "листопад", "грудень",
    ][max(1, min(12, m)) - 1]
    return {
        "year": y,
        "month": m,
        "month_name": month_name_uk,
        "income": totals["income"],
        "expense": totals["expense"],
        "balance": totals["balance"],
        "formatted": (
            f"Звіт за {month_name_uk} {y}: "
            f"Дохід: +{totals['income']:.2f} грн, "
            f"Витрати: {totals['expense']:.2f} грн, "
            f"Залишок: {totals['balance']:+.2f} грн."
        ),
    }


@app.get("/api/v1/journals/entries")
async def api_journal_entries(journal_name: str, page: int = 0, page_size: int = 10) -> dict[str, object]:
    entries, total = journals_store.entries_page(journal_name, page=page, page_size=page_size)
    return {"entries": entries, "total": total, "page": page, "page_size": page_size}


@app.post("/api/v1/journals/entry")
async def api_add_journal_entry(payload: JournalEntryPayload) -> dict[str, object]:
    journals_store.ensure_journals_db()
    entry_id = journals_store.add_entry(
        payload.journal_name,
        amount=payload.amount,
        description=payload.description,
        category=payload.category,
        date_iso=payload.date_iso,
    )
    return {"status": "ok", "entry_id": entry_id}


@app.post("/api/v1/journals/create")
async def api_create_journal(payload: JournalCreatePayload) -> dict[str, str]:
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Порожня назва журналу.")
    try:
        journals_store.create_new_journal(name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"status": "ok"}


@app.delete("/api/v1/journals")
async def api_delete_journal(name: str) -> dict[str, str]:
    try:
        ok = await asyncio.to_thread(journals_store.delete_journal, name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not ok:
        raise HTTPException(status_code=400, detail="Журнал не можна видалити.")
    return {"status": "ok"}


@app.delete("/api/v1/journals/entry")
async def api_delete_journal_entry(journal_name: str, entry_id: int) -> dict[str, str]:
    ok = journals_store.delete_entry_by_id(journal_name, entry_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Запис не знайдено.")
    return {"status": "ok"}


@app.get("/api/v1/journals/export")
async def api_export_journal(journal_name: str) -> StreamingResponse:
    rows = journals_store.latest_entries(journal_name, limit=5000)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["id", "date", "amount", "description", "category"])
    for r in rows:
        writer.writerow([r["id"], r["date"], r["amount"], r["description"], r["category"]])
    out = io.BytesIO(buf.getvalue().encode("utf-8"))
    filename = f"{journal_name}_export.csv"
    return StreamingResponse(out, media_type="text/csv", headers={"Content-Disposition": f"attachment; filename={filename}"})


# ---------------------------------------------------------------- 🚗 Авто (storage/car.py)

class CarMileagePayload(BaseModel):
    km: int
    force: bool = False


class CarFuelPayload(BaseModel):
    date: str
    liters: float
    amount: float
    fuel_type: str = car_store.DEFAULT_FUEL
    receipt_no: str | None = None
    source: str = "web"


class CarServiceDonePayload(BaseModel):
    item_id: int
    km: int


class CarServiceEditPayload(BaseModel):
    interval_km: int | None = None
    last_km: int | None = None


@app.get("/api/v1/car/summary")
async def api_car_summary() -> dict[str, object]:
    car_store.ensure_db()
    now = datetime.now()
    return {
        "mileage": car_store.last_mileage(),
        "service": car_store.service_status(),
        "fuel_month": car_store.fuel_month_stats(now.year, now.month),
        "fuel": car_store.list_fuel(100),
        "mileage_log": car_store.list_mileage(30),
        "service_log": car_store.service_log(30),
        "fuel_types": list(car_store.FUEL_TYPES),
        "ocr_available": car_ocr.tesseract_available(),
    }


@app.post("/api/v1/car/mileage")
async def api_car_add_mileage(payload: CarMileagePayload) -> dict[str, object]:
    warn = car_store.check_mileage(payload.km)
    if warn and not payload.force:
        return {"status": "confirm", "warning": warn}
    entry_id = car_store.add_mileage(payload.km, source="web")
    car_store.kv_set("prompt_pending", None)
    return {"status": "ok", "id": entry_id}


@app.delete("/api/v1/car/mileage")
async def api_car_delete_mileage(entry_id: int) -> dict[str, str]:
    if not car_store.delete_mileage(entry_id):
        raise HTTPException(status_code=404, detail="Запис не знайдено.")
    return {"status": "ok"}


@app.post("/api/v1/car/fuel")
async def api_car_add_fuel(payload: CarFuelPayload) -> dict[str, object]:
    try:
        entry_id = car_store.add_fuel(
            payload.date, payload.liters, payload.amount, payload.fuel_type,
            receipt_no=payload.receipt_no, source=payload.source,
        )
    except car_store.DuplicateReceipt:
        raise HTTPException(status_code=409, detail="Цей чек уже записано.")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"status": "ok", "id": entry_id}


@app.put("/api/v1/car/fuel/{entry_id}")
async def api_car_update_fuel(entry_id: int, payload: CarFuelPayload) -> dict[str, str]:
    try:
        ok = car_store.update_fuel(entry_id, payload.date, payload.liters, payload.amount, payload.fuel_type)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not ok:
        raise HTTPException(status_code=404, detail="Запис не знайдено.")
    return {"status": "ok"}


@app.delete("/api/v1/car/fuel")
async def api_car_delete_fuel(entry_id: int) -> dict[str, str]:
    if not car_store.delete_fuel(entry_id):
        raise HTTPException(status_code=404, detail="Запис не знайдено.")
    return {"status": "ok"}


@app.post("/api/v1/car/fuel/ocr")
async def api_car_fuel_ocr(file: UploadFile = File(...)) -> dict[str, object]:
    if not car_ocr.tesseract_available():
        raise HTTPException(status_code=503, detail="Tesseract не встановлено на сервері.")
    data = await file.read()
    if len(data) > 15 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Файл завеликий.")
    with tempfile.TemporaryDirectory() as td:
        img = Path(td) / "receipt.img"
        img.write_bytes(data)
        try:
            parsed = await asyncio.to_thread(car_ocr.recognize_receipt, img)
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Помилка розпізнавання: {exc}") from exc
    parsed["duplicate"] = car_store.receipt_exists(parsed.get("receipt_no"))
    return parsed


@app.post("/api/v1/car/service/done")
async def api_car_service_done(payload: CarServiceDonePayload) -> dict[str, object]:
    km_now = car_store.current_km()
    if km_now is None or payload.km > km_now:
        car_store.add_mileage(payload.km, source="service")
    item = car_store.mark_service_done(payload.item_id, payload.km)
    if not item:
        raise HTTPException(status_code=404, detail="Пункт не знайдено.")
    return {"status": "ok", "item": item}


@app.put("/api/v1/car/service/{item_id}")
async def api_car_service_edit(item_id: int, payload: CarServiceEditPayload) -> dict[str, str]:
    if payload.interval_km is not None and payload.interval_km <= 0:
        raise HTTPException(status_code=400, detail="Інтервал має бути більше 0.")
    if not car_store.update_service_item(item_id, payload.interval_km, payload.last_km):
        raise HTTPException(status_code=404, detail="Пункт не знайдено.")
    return {"status": "ok"}


@app.get("/api/v1/notes/list")
async def api_notes_list(page: int = 0, page_size: int = 10) -> dict[str, object]:
    names = notes_fs.list_note_basenames()
    p = max(0, int(page))
    ps = max(1, int(page_size))
    start = p * ps
    return {"items": names[start : start + ps], "total": len(names), "page": p, "page_size": ps}


@app.get("/api/v1/notes/read")
async def api_notes_read(filename: str) -> dict[str, str]:
    try:
        return {"filename": filename, "text": notes_fs.read_note_file(filename)}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Нотатку не знайдено.") from exc


@app.get("/api/v1/notes/search")
async def api_notes_search(query: str) -> dict[str, object]:
    return {"items": notes_fs.search_note_basenames(query)}


@app.post("/api/v1/notes/new")
async def api_notes_new(payload: NewNotePayload) -> dict[str, str]:
    filename = notes_fs.create_note_file(payload.topic, payload.text)
    return {"status": "ok", "filename": filename}


@app.post("/api/v1/notes/update")
async def api_notes_update(payload: NotesPayload) -> dict[str, str]:
    try:
        notes_fs.replace_note_contents(payload.filename, payload.text)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Нотатку не знайдено.") from exc
    return {"status": "ok"}


@app.delete("/api/v1/notes/delete")
async def api_notes_delete(filename: str) -> dict[str, str]:
    try:
        notes_fs.delete_note_file(filename)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Нотатку не знайдено.") from exc
    return {"status": "ok"}


@app.get("/api/v1/notes/download-url")
async def api_notes_download_url(request: Request, filename: str = Query(..., min_length=1)) -> dict[str, Any]:
    """Тимчасове посилання з ?token= для завантаження без заголовка Authorization (наприклад, мобільний браузер)."""
    try:
        notes_fs.read_note_file(filename)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Нотатку не знайдено.") from exc
    tok = _issue_notes_download_token(filename)
    base = _public_base_url(request)
    url = f"{base}/api/v1/notes/download?token={quote(tok, safe='')}"
    return {"url": url, "expires_in": _NOTES_DL_TTL_SEC}


@app.get("/api/v1/notes/download")
async def api_notes_download(
    filename: str | None = Query(None),
    token: str | None = Query(None),
) -> PlainTextResponse:
    basename: str | None = None
    if token and token.strip():
        basename = _resolve_notes_download_token(token.strip())
        if not basename:
            raise HTTPException(
                status_code=401, detail="Недійсний або прострочений токен завантаження."
            )
    elif filename is not None and str(filename).strip():
        basename = str(filename).strip()
    else:
        raise HTTPException(status_code=400, detail="Потрібен query-параметр filename або token.")
    try:
        text = notes_fs.read_note_file(basename)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Нотатку не знайдено.") from exc
    cd = _attachment_disposition_utf8(basename)
    return Response(
        content=text.encode("utf-8"),
        media_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": cd},
    )


@app.get("/api/v1/reminders")
async def api_get_reminders() -> dict[str, object]:
    reminders = reminders_store.load_reminders()
    return {"file": REMINDERS_JSON, "reminders": reminders}


@app.post("/api/v1/reminders")
async def api_add_reminder(payload: ReminderPayload) -> dict[str, object]:
    kind = payload.kind.strip().lower()
    if kind not in {"daily", "once", "monthly", "weekly"}:
        raise HTTPException(status_code=400, detail="Невідомий тип нагадування.")
    reminder: dict[str, object] = {
        "id": reminders_store.new_reminder_id(),
        "kind": kind,
        "text": payload.text.strip(),
        "enabled": True,
        "done": False,
        "alarm_mode": bool(payload.alarm_mode),
        "created_at": reminders_store.created_ts(),
    }
    if kind == "once":
        if not payload.fire_at:
            raise HTTPException(status_code=400, detail="Для одиничного потрібен fire_at.")
        reminder["fire_at"] = payload.fire_at
    elif kind == "daily":
        reminder["hour"] = int(payload.hour or 0)
        reminder["minute"] = int(payload.minute or 0)
    elif kind == "monthly":
        reminder["day"] = int(payload.day or 1)
        reminder["hour"] = int(payload.hour or 0)
        reminder["minute"] = int(payload.minute or 0)
    elif kind == "weekly":
        reminder["weekday"] = (payload.weekday or "mon").lower()
        reminder["hour"] = int(payload.hour or 0)
        reminder["minute"] = int(payload.minute or 0)
    reminders = reminders_store.load_reminders()
    reminders.append(reminder)
    reminders_store.save_reminders(reminders)
    return {"status": "ok", "reminder": reminder}


@app.delete("/api/v1/reminders")
async def api_delete_reminder(reminder_id: str) -> dict[str, str]:
    rid = reminder_id.strip()
    if not rid:
        raise HTTPException(status_code=400, detail="Порожній ID нагадування.")
    reminders = reminders_store.load_reminders()
    ok = reminders_store.delete_by_id(reminders, rid)
    if not ok:
        raise HTTPException(status_code=404, detail="Нагадування не знайдено.")
    reminders_store.save_reminders(reminders)
    return {"status": "ok"}


@app.get("/api/v1/weather/forecast")
async def api_weather_forecast(
    city: str | None = None,
    coords: str | None = None,
    lat: Annotated[str | float | None, Query()] = None,
    lon: Annotated[str | float | None, Query()] = None,
) -> dict[str, object]:
    lat_c = _coerce_optional_float(lat)
    lon_c = _coerce_optional_float(lon)
    print(
        f"Weather forecast request: raw lat={lat!r} lon={lon!r} "
        f"coerced lat={lat_c!r} lon={lon_c!r} coords={coords!r} city={city!r}"
    )
    la, lo, place_name = _resolve_weather_geo(
        city=city, coords=coords, lat_raw=lat, lon_raw=lon
    )
    print(f"Weather forecast resolved: lat={la} lon={lo} place={place_name!r}")

    try:
        res = requests.get(
            "https://api.open-meteo.com/v1/forecast",
            params={
                "latitude": la,
                "longitude": lo,
                "hourly": "temperature_2m,relative_humidity_2m,surface_pressure,weather_code,wind_speed_10m",
                "timezone": "Europe/Kyiv",
                "forecast_days": 2,
            },
            timeout=(4, 10),
        )
        res.raise_for_status()
        data = res.json()
    except Exception as exc:
        logging.warning("Open-Meteo forecast недоступний: %s", exc)
        return {"city": place_name, "today": [], "tomorrow": []}
    hourly = data.get("hourly", {})
    times = hourly.get("time", [])
    temps = hourly.get("temperature_2m", [])
    hum = hourly.get("relative_humidity_2m", [])
    pres = hourly.get("surface_pressure", [])
    codes = hourly.get("weather_code", [])
    winds = hourly.get("wind_speed_10m", [])
    rows = []
    for i, t in enumerate(times):
        pressure_hpa = pres[i] if i < len(pres) else None
        pressure_mmhg = (
            None if pressure_hpa is None else int(round(float(pressure_hpa) * 0.75006156))
        )
        temp_i = temps[i] if i < len(temps) else None
        hum_i = hum[i] if i < len(hum) else None
        code_i = codes[i] if i < len(codes) else None
        w_kmh = winds[i] if i < len(winds) else None
        wind_ms = None if w_kmh is None else float(w_kmh) / 3.6
        ts = str(t)
        hhmm = ts[11:16] if len(ts) >= 16 else "--:--"
        line: str | None = None
        try:
            if (
                temp_i is not None
                and hum_i is not None
                and pressure_hpa is not None
                and wind_ms is not None
                and code_i is not None
            ):
                line = format_weather_hour_line(
                    hhmm,
                    temp_c=float(temp_i),
                    weather_code=int(code_i),
                    humidity=int(round(float(hum_i))),
                    pressure_hpa=float(pressure_hpa),
                    wind_ms=float(wind_ms),
                )
        except Exception:
            line = None
        rows.append(
            {
                "time": t,
                "temp": temp_i,
                "humidity": hum_i,
                "pressure_hpa": pressure_hpa,
                "pressure_mmhg": pressure_mmhg,
                "weather_code": code_i,
                "wind_m_s": round(wind_ms, 1) if wind_ms is not None else None,
                "line": line if line else f"🕒 {hhmm} • —",
            }
        )
    # Дати «сьогодні/завтра» в Europe/Kyiv — як у hourly від Open-Meteo.
    now_kyiv = _now_kyiv()
    today_key = now_kyiv.strftime("%Y-%m-%d")
    tomorrow_key = (now_kyiv.date() + timedelta(days=1)).isoformat()
    today = [r for r in rows if str(r["time"]).startswith(today_key)]
    tomorrow = [r for r in rows if str(r["time"]).startswith(tomorrow_key)]
    return {"city": place_name, "today": today, "tomorrow": tomorrow}


@app.get("/api/v1/weather/geocode")
async def api_weather_geocode(city: str) -> dict[str, object]:
    query = city.strip()
    print(f"Weather request for: {query or '(empty geocode query)'}")
    if not query:
        return {"query": "", "options": []}
    try:
        options = _geocode_city_options(query, limit=5)
    except Exception:
        options = []
    return {"query": query, "options": options}


@app.get("/api/v1/weather/current")
async def api_weather_current(
    city: str | None = None,
    coords: str | None = None,
    lat: Annotated[str | float | None, Query()] = None,
    lon: Annotated[str | float | None, Query()] = None,
) -> dict[str, object]:
    print(
        f"Weather current request: raw lat={lat!r} lon={lon!r} coords={coords!r} city={city!r}"
    )
    la, lo, place_name = _resolve_weather_geo(
        city=city, coords=coords, lat_raw=lat, lon_raw=lon
    )
    print(f"Weather current resolved: lat={la} lon={lo} place={place_name!r}")
    return _fetch_weather_for(la, lo, place_name)


@app.post("/api/v1/terminal")
async def api_terminal(payload: TerminalPayload) -> dict[str, str]:
    command = payload.command.strip()
    if not command:
        raise HTTPException(status_code=400, detail="Порожня команда.")
    try:
        env = os.environ.copy()
        env["PATH"] = TERMINAL_PATH
        output = subprocess.check_output(
            ["/bin/bash", "-lc", command],
            stderr=subprocess.STDOUT,
            timeout=TERMINAL_TIMEOUT_SEC,
            text=True,
            env=env,
        )
        return {"output": output or "(команда виконана без виводу)"}
    except subprocess.CalledProcessError as exc:
        return {"output": exc.output or f"Команда завершилась з кодом {exc.returncode}"}
    except subprocess.TimeoutExpired:
        return {"output": "Таймаут виконання команди."}


@app.websocket("/api/v1/ws/terminal")
async def ws_terminal(websocket: WebSocket):
    print(f"WS Attempt from {websocket.client.host if websocket.client else 'unknown'}", flush=True)
    token = (websocket.query_params.get("token") or "").strip()
    client = f"{websocket.client.host}:{websocket.client.port}" if websocket.client else "unknown"
    logger.info("ws_terminal connect attempt client=%s path=%s", client, websocket.url.path)
    if not _is_ws_token_authorized(token):
        logger.warning("ws_terminal unauthorized client=%s", client)
        await websocket.close(code=1008, reason="Unauthorized")
        return
    await websocket.accept()
    logger.info("ws_terminal accepted client=%s", client)

    master_fd, slave_fd = pty.openpty()
    env = os.environ.copy()
    env["PATH"] = TERMINAL_PATH
    env["TERM"] = "xterm-256color"
    proc = subprocess.Popen(
        [TERMINAL_DEFAULT_SHELL, "-i"],
        stdin=slave_fd,
        stdout=slave_fd,
        stderr=slave_fd,
        preexec_fn=os.setsid,
        env=env,
        cwd=str(Path.home()),
        close_fds=True,
    )
    os.close(slave_fd)
    loop = asyncio.get_running_loop()
    _pty_resize(master_fd, cols=120, rows=32)

    async def _pump_pty_to_ws() -> None:
        try:
            while True:
                try:
                    chunk = await loop.run_in_executor(None, os.read, master_fd, 4096)
                except OSError:
                    break
                if not chunk:
                    break
                await websocket.send_bytes(chunk)
        except Exception as e:
            logger.debug("ws_terminal pump exception: %s", e)

    sender = asyncio.create_task(_pump_pty_to_ws())
    try:
        while True:
            data = await websocket.receive()
            if "text" in data:
                text_data = data["text"]
                if text_data.startswith("{") and '"type":"resize"' in text_data.replace(" ", ""):
                    try:
                        payload = json.loads(text_data)
                        cols = int(payload.get("cols", 120))
                        rows = int(payload.get("rows", 32))
                        _pty_resize(master_fd, cols=cols, rows=rows)
                    except Exception:
                        pass
                    continue
                os.write(master_fd, text_data.encode("utf-8", errors="replace"))
            elif "bytes" in data:
                os.write(master_fd, data["bytes"])
    except WebSocketDisconnect:
        logger.info("ws_terminal disconnect client=%s", client)
    finally:
        sender.cancel()
        try:
            os.close(master_fd)
        except Exception:
            pass
        try:
            await asyncio.wait_for(sender, timeout=3.0)
        except (asyncio.CancelledError, asyncio.TimeoutError):
            pass
        except Exception:
            logger.debug("ws_terminal sender task cleanup", exc_info=True)
        try:
            pgid = os.getpgid(proc.pid)
            os.killpg(pgid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError, OSError):
            try:
                proc.terminate()
            except ProcessLookupError:
                pass
        try:
            await asyncio.wait_for(asyncio.to_thread(proc.wait), timeout=4.0)
        except asyncio.TimeoutError:
            try:
                pgid = os.getpgid(proc.pid)
                os.killpg(pgid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError, OSError):
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
            try:
                await asyncio.to_thread(proc.wait)
            except Exception:
                pass
        except Exception:
            pass
        try:
            await websocket.close()
        except Exception:
            pass
        logger.info("ws_terminal closed client=%s", client)


@app.websocket("/api/v1/ws/logs")
async def ws_logs(websocket: WebSocket):
    token = (websocket.query_params.get("token") or "").strip()
    client = f"{websocket.client.host}:{websocket.client.port}" if websocket.client else "unknown"
    logger.info("ws_logs connect attempt client=%s path=%s", client, websocket.url.path)
    if not _is_ws_token_authorized(token):
        logger.warning("ws_logs unauthorized client=%s", client)
        await websocket.close(code=4401, reason="Unauthorized")
        return
    await websocket.accept()
    logger.info("ws_logs accepted client=%s", client)
    target = ACCESS_LOG_FILE
    await websocket.send_text(_tail_text_file(target, limit_lines=250))

    pos = target.stat().st_size if target.exists() else 0
    try:
        while True:
            await asyncio.sleep(1.0)
            if not target.exists():
                continue
            with target.open("r", encoding="utf-8", errors="replace") as f:
                f.seek(pos)
                chunk = f.read()
                pos = f.tell()
            if chunk:
                await websocket.send_text(chunk)
    except WebSocketDisconnect:
        logger.info("ws_logs disconnect client=%s", client)
    finally:
        try:
            await websocket.close()
        except Exception:
            pass


@app.get("/api/v1/cloud/list")
async def api_cloud_list(path: str | None = None) -> dict[str, object]:
    current = _resolve_cloud_path(path)
    if not current.exists():
        raise HTTPException(status_code=404, detail="Папку не знайдено.")
    if not current.is_dir():
        raise HTTPException(status_code=400, detail="Шлях не є папкою.")

    items: list[dict[str, object]] = []
    for child in sorted(current.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower())):
        rel = str(child.relative_to(NEXTCLOUD_ROOT)).replace("\\", "/")
        mime, _ = mimetypes.guess_type(str(child))
        items.append(
            {
                "name": child.name,
                "path": rel,
                "is_dir": child.is_dir(),
                "size": None if child.is_dir() else child.stat().st_size,
                "mime": mime,
                "is_image": bool(mime and mime.startswith("image/")),
            }
        )

    rel_current = str(current.relative_to(NEXTCLOUD_ROOT)).replace("\\", "/")
    return {
        "current_path": rel_current,
        "items": items,
        "quick_folders": [
            {"label": "Фільми", "path": f"{ADMIN_NAME}/Telegram/Movies"},
            {"label": "Серіали", "path": f"{ADMIN_NAME}/Telegram/Shows"},
            {"label": "Документи", "path": f"{ADMIN_NAME}/Telegram"},
        ],
    }


@app.post("/api/v1/cloud/upload")
async def api_cloud_upload(path: str = Form(""), files: list[UploadFile] = File(...)) -> dict[str, object]:
    target_dir = _resolve_cloud_path(path)
    target_dir.mkdir(parents=True, exist_ok=True)
    uploaded = []
    for f in files:
        safe_name = Path(f.filename or "file.bin").name
        if not safe_name:
            continue
        dst = (target_dir / safe_name).resolve()
        try:
            dst.relative_to(NEXTCLOUD_ROOT)
        except Exception as exc:
            raise HTTPException(status_code=400, detail="Невірна назва файлу.") from exc
        content = await f.read()
        dst.write_bytes(content)
        uploaded.append(safe_name)
    await asyncio.to_thread(_occ_scan, target_dir)
    return {"status": "ok", "uploaded": uploaded}


@app.delete("/api/v1/cloud/delete")
async def api_cloud_delete(target: str) -> dict[str, str]:
    node = _resolve_cloud_path(target)
    if not node.exists():
        raise HTTPException(status_code=404, detail="Файл або папку не знайдено.")
    if node.is_dir():
        for root, dirs, files in os.walk(node, topdown=False):
            for fn in files:
                Path(root, fn).unlink(missing_ok=True)
            for dn in dirs:
                Path(root, dn).rmdir()
        node.rmdir()
    else:
        node.unlink()
    await asyncio.to_thread(_occ_scan, node.parent)
    return {"status": "ok"}


@app.get("/api/v1/cloud/file")
async def api_cloud_file(path: str) -> FileResponse:
    p = _resolve_cloud_path(path)
    if not p.is_file():
        raise HTTPException(status_code=404, detail="Файл не знайдено.")
    media, _ = mimetypes.guess_type(str(p))
    return FileResponse(p, media_type=media or "application/octet-stream", filename=p.name)


@app.get("/api/v1/nextcloud/ls")
async def api_nextcloud_ls(path: str | None = None) -> dict[str, object]:
    try:
        return await asyncio.to_thread(nc_storage.nc_list_dir, path)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Папку не знайдено.") from None
    except NotADirectoryError:
        raise HTTPException(status_code=400, detail="Шлях не є папкою.") from None


@app.post("/api/v1/nextcloud/upload")
async def api_nextcloud_upload(
    path: str = Form(""),
    files: list[UploadFile] = File(...),
) -> dict[str, object]:
    if not files:
        raise HTTPException(status_code=400, detail="Немає файлів.")
    try:
        target_dir = nc_storage.nc_data_resolve(path)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    target_dir.mkdir(parents=True, exist_ok=True)
    uploaded: list[str] = []
    chunk_size = 1024 * 1024
    root = nc_storage.nc_root()
    try:
        for f in files:
            rel = _upload_relpath_safe(f.filename or "file.bin")
            if not rel:
                continue
            dst = (target_dir / rel).resolve()
            try:
                dst.relative_to(root)
            except Exception as exc:
                raise HTTPException(status_code=400, detail="Невірна назва файлу.") from exc
            dst.parent.mkdir(parents=True, exist_ok=True)
            written = 0
            with dst.open("wb") as out:
                while True:
                    chunk = await f.read(chunk_size)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > _NEXTCLOUD_UPLOAD_MAX_BYTES:
                        dst.unlink(missing_ok=True)
                        raise HTTPException(
                            status_code=413,
                            detail=f"Файл завеликий (ліміт {_NEXTCLOUD_UPLOAD_MAX_BYTES // (1024 * 1024)} МБ).",
                        )
                    out.write(chunk)
            await asyncio.to_thread(nc_storage.nc_chown_path, dst)
            uploaded.append(rel)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    await asyncio.to_thread(nc_storage.nc_chown_path, target_dir)
    await asyncio.to_thread(nc_storage.nc_occ_scan, target_dir)
    return {"status": "ok", "uploaded": uploaded}


@app.get("/api/v1/nextcloud/get-link")
async def api_nextcloud_get_link(request: Request, path: str) -> dict[str, str | int]:
    """Тимчасове посилання для завантаження без Bearer (токен у query); дійсне кілька хвилин.

    Для великого відео в браузері використовуй цей URL як src у <video>: браузер робить Range-запити
    (стрим), а не тягне весь файл одним відповіддю. Не використовуй fetch().blob() для відео —
    це вантажить увесь файл у RAM і часто дає TypeError: Failed to fetch через таймаут (Aspire / Cloudflare quick tunnel).
    """
    try:
        p = nc_storage.nc_data_resolve(path)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not p.is_file():
        raise HTTPException(status_code=404, detail="Файл не знайдено.")
    root = nc_storage.nc_root()
    rel_stored = str(p.resolve().relative_to(root)).replace("\\", "/")
    tok = _issue_nc_download_token(rel_stored)
    base = _public_base_url(request)
    url = f"{base}/api/v1/nextcloud/file?token={quote(tok, safe='')}"
    return {"url": url, "expires_in": _NC_DL_TTL_SEC}


@app.get("/api/v1/nextcloud/file")
async def api_nextcloud_file(
    path: str | None = None,
    token: str | None = None,
) -> FileResponse:
    rel: str
    if token and token.strip():
        got = _resolve_nc_download_token(token.strip())
        if not got:
            raise HTTPException(status_code=401, detail="Недійсне або прострочене посилання.")
        rel = got
    else:
        if not path or not str(path).strip():
            raise HTTPException(status_code=400, detail="Потрібен path або token.")
        rel = str(path).strip()
    try:
        p = nc_storage.nc_data_resolve(rel)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not p.is_file():
        raise HTTPException(status_code=404, detail="Файл не знайдено.")
    media, _ = mimetypes.guess_type(str(p))
    return FileResponse(
        path=str(p),
        media_type=media or "application/octet-stream",
        filename=p.name,
        headers={"Accept-Ranges": "bytes", "Cache-Control": "private, no-store"},
    )


@app.get("/api/v1/nextcloud/thumbnail")
async def api_nextcloud_thumbnail(path: str, w: int = 64) -> Response:
    """JPEG-мініатюра з локального файлу (Pillow), типово до 64 px по довшому боку."""
    w = max(32, min(int(w), 256))
    try:
        data = await asyncio.to_thread(nc_storage.nc_thumbnail_jpeg, path, max_px=w)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Файл не знайдено.") from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return Response(
        content=data,
        media_type="image/jpeg",
        headers={"Cache-Control": "private, max-age=86400"},
    )


@app.get("/api/v1/nextcloud/raw")
async def api_nextcloud_raw(path: str) -> FileResponse:
    """Оригінал файлу (inline). FileResponse підтримує HTTP Range — зручно для невеликих прев’ю; для відео краще get-link + /file?token=."""
    try:
        p = nc_storage.nc_data_resolve(path)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not p.is_file():
        raise HTTPException(status_code=404, detail="Файл не знайдено.")
    media, _ = mimetypes.guess_type(str(p))
    safe = p.name.replace('"', "")
    return FileResponse(
        path=str(p),
        media_type=media or "application/octet-stream",
        filename=safe,
        content_disposition_type="inline",
        headers={"Accept-Ranges": "bytes", "Cache-Control": "private, no-store"},
    )


@app.delete("/api/v1/nextcloud/item")
async def api_nextcloud_delete(path: str) -> dict[str, str]:
    try:
        await asyncio.to_thread(nc_storage.nc_delete_rel, path)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Не знайдено.") from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"status": "ok"}


@app.post("/api/v1/nextcloud/mkdir")
async def api_nextcloud_mkdir(payload: NextcloudMkdirPayload) -> dict[str, str]:
    try:
        await asyncio.to_thread(nc_storage.nc_mkdir_rel, payload.path.strip())
    except FileExistsError:
        raise HTTPException(status_code=409, detail="Папка вже існує.") from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"status": "ok"}


@app.post("/api/v1/nextcloud/move")
async def api_nextcloud_move(payload: NextcloudMovePayload) -> dict[str, str]:
    try:
        await asyncio.to_thread(
            nc_storage.nc_move_rel,
            payload.source.strip(),
            payload.destination.strip(),
        )
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Джерело не знайдено.") from None
    except FileExistsError:
        raise HTTPException(status_code=409, detail="Ціль вже існує.") from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"status": "ok"}


@app.post("/api/v1/nextcloud/copy")
async def api_nextcloud_copy(payload: NextcloudMovePayload) -> dict[str, str]:
    """Копія файлу/теки: source та destination — повні відносні шляхи в datadirectory."""
    try:
        await asyncio.to_thread(
            nc_storage.nc_copy_rel,
            payload.source.strip(),
            payload.destination.strip(),
        )
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Джерело не знайдено.") from None
    except FileExistsError:
        raise HTTPException(status_code=409, detail="Ціль вже існує.") from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"status": "ok"}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "HataOS.app:app",
        host="0.0.0.0",
        port=_HATAOS_PORT,
        reload=False,
    )
