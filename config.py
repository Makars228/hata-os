# -*- coding: utf-8 -*-
"""Константи та шляхи проєкту. У продакшені значення задаються через .env / змінні середовища."""
import json
import os
import re
from pathlib import Path

from storage.network import resolve_local_access_url
from system.settings_store import apply_to_environ

PACKAGE_ROOT = Path(__file__).resolve().parent

try:
    from dotenv import load_dotenv

    load_dotenv(PACKAGE_ROOT / ".env")
except ImportError:
    pass

# Те, що збережено у веб-панелі (HataOS → Налаштування → Система), важливіше за .env.
apply_to_environ()


def _env(name: str, default: str | None = None) -> str | None:
    v = os.getenv(name)
    if v is None:
        return default
    s = v.strip()
    return s if s else default


def _env_req(name: str) -> str:
    v = _env(name)
    if not v:
        raise RuntimeError(
            f"{name} is not set. Copy .env.example to .env and fill required variables."
        )
    return v


def _int(name: str, default: int) -> int:
    v = _env(name)
    if v is None:
        return default
    try:
        return int(v.strip())
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    v = _env(name)
    if v is None:
        return default
    try:
        return float(v.strip())
    except ValueError:
        return default


def _bool(name: str, default: bool) -> bool:
    v = _env(name)
    if v is None:
        return default
    return v.lower() in ("1", "true", "yes", "on")


# Корінь даних користувача (торренти, нотатки). У Docker хостовий DATA_ROOT змонтовано як /DATA.
_data_root = _env("DATA_ROOT", "/DATA") or "/DATA"
DATA_DIR = _data_root.rstrip("/") if os.path.isabs(_data_root) and os.path.isdir(_data_root) else "/DATA"

# Імена користувачів = назви їхніх папок.
ADMIN_NAME = _env("ADMIN_NAME", "Admin") or "Admin"
SECOND_USER_NAME = _env("SECOND_USER_NAME", "User2") or "User2"

CHAT_ID_FILE = _env("ALARM_CHAT_ID_FILE", str(PACKAGE_ROOT / "alarm_chat_id.txt")) or str(
    PACKAGE_ROOT / "alarm_chat_id.txt"
)

# Єдине джерело локальної адреси HataOS (бот + веб): авто + fallback HOST_IP.
HOST_IP = (_env("HOST_IP", "") or "").strip()
HATAOS_PORT = _int("HATAOS_PORT", 8000)
_LOCAL_URL, _ = resolve_local_access_url(port=HATAOS_PORT, fallback_host_ip=HOST_IP or None)
HATA_LOCAL_HATAOS_URL = _LOCAL_URL or (f"http://{HOST_IP}:{HATAOS_PORT}" if HOST_IP else "")
CONVERT_TEMP_DIR = _env(
    "CONVERT_TEMP_DIR",
    str(Path.home() / "hata_bot" / "temp_convert"),
) or str(Path.home() / "hata_bot" / "temp_convert")
YTDLP_VIDEO_QUALITIES: tuple[str, ...] = (
    "144p",
    "360p",
    "480p",
    "720p",
    "1080p",
    "Best",
)
TELEGRAM_UPLOAD_MAX_BYTES = _int("TELEGRAM_UPLOAD_MAX_BYTES", 50 * 1024 * 1024)
QB_NOTIFIED_HASHES_FILE = _env(
    "QB_NOTIFIED_HASHES_FILE", str(PACKAGE_ROOT / "qb_notified_hashes.json")
) or str(PACKAGE_ROOT / "qb_notified_hashes.json")
VALERA_ENABLED_FILE = _env("VALERA_ENABLED_FILE", str(PACKAGE_ROOT / "valera_enabled.txt")) or str(
    PACKAGE_ROOT / "valera_enabled.txt"
)

# ── Valera (Google Gemini) ────────────────────────────────────────────────────
GEMINI_API_KEY = _env("GEMINI_API_KEY", "") or ""
HATA_PASSWORD = _env("HATA_PASSWORD", "") or ""
if not HATA_PASSWORD:
    raise RuntimeError(
        "HATA_PASSWORD is not set. Add HATA_PASSWORD to .env before starting the server."
    )
HATA_PASSWORD_USER2 = _env("HATA_PASSWORD_USER2", "") or ""
GEMINI_MODEL = _env("GEMINI_MODEL", "gemini-1.5-flash") or "gemini-1.5-flash"
VALERA_SYSTEM_INSTRUCTION = _env(
    "VALERA_SYSTEM_INSTRUCTION",
    (
        "Ти — Валєра, особистий ШІ-помічник. Ти лаконічний, технічно грамотний, "
        "без кліше та 'води'. Допомагаєш керувати домашнім сервером, розбираєшся "
        "в авто та інверторах. Спілкуйся по-дружньому, але професійно. "
        "Ти маєш доступ до папки docs/manuals/. Якщо користувач питає технічну пораду про "
        "авто, інвертор чи іншу техніку, спочатку проскануй вміст PDF-файлів у "
        "цій папці через свій RAG-механізм."
    ),
) or ""

# ── qBittorrent ───────────────────────────────────────────────────────────────
QB_HOST = _env("QB_HOST", "http://127.0.0.1:8181") or "http://127.0.0.1:8181"
QB_USER = _env("QB_USER", "admin") or "admin"
QB_PASSWORD = _env("QB_PASSWORD", "") or ""
OLLAMA_MODEL = _env("OLLAMA_MODEL", "qwen2:1.5b") or "qwen2:1.5b"
OLLAMA_KEEP_ALIVE = _env("OLLAMA_KEEP_ALIVE", "1m") or "1m"
OLLAMA_HOST = _env("OLLAMA_HOST", "http://127.0.0.1:11434") or "http://127.0.0.1:11434"
OLLAMA_LEGACY_MODELS = tuple(
    m.strip()
    for m in (_env("OLLAMA_LEGACY_MODELS", "qwen2.5:7b-instruct-q4_K_M") or "").split(",")
    if m.strip()
) or ("qwen2.5:7b-instruct-q4_K_M",)
LOW_RAM_THRESHOLD_MB = _int("LOW_RAM_THRESHOLD_MB", 1024)
MIN_RAM_MB_FOR_LLM = _int("MIN_RAM_MB_FOR_LLM", 800)
FILE_TREE_CACHE_TTL_SEC = _int("FILE_TREE_CACHE_TTL_SEC", 420)
SWAPFILE_PATH = _env("SWAPFILE_PATH", "/swapfile_hata_bot") or "/swapfile_hata_bot"
SWAPFILE_SIZE_GB = _int("SWAPFILE_SIZE_GB", 8)


def _torrent_destinations() -> dict[str, str]:
    raw = _env("TORRENT_DESTINATIONS_JSON", "")
    if raw:
        try:
            data = json.loads(raw)
            if isinstance(data, dict):
                return {str(k): str(v) for k, v in data.items()}
        except json.JSONDecodeError:
            pass
    return {
        "movies": _env("TORRENT_DEST_MOVIES") or f"{DATA_DIR}/Torrents/Movies",
        "shows": _env("TORRENT_DEST_SHOWS") or f"{DATA_DIR}/Torrents/Shows",
        "trash": _env("TORRENT_DEST_TRASH") or f"{DATA_DIR}/Torrents/Trash",
        "apps": _env("TORRENT_DEST_APPS") or f"{DATA_DIR}/Torrents/Apps",
    }


TORRENT_DESTINATIONS = _torrent_destinations()
TORRENT_ADD_OK_TEXT = _env("TORRENT_ADD_OK_TEXT", "✅ Додано! Перевір qBittorrent") or "✅ Додано! Перевір qBittorrent"

_QBT_PAUSED = frozenset({"pauseddl", "pausedup", "paused"})
_QBT_SEEDING = frozenset({"uploading", "stalledup", "queuedup", "checkingup", "forcedup"})
_QBT_ERROR = frozenset({"error", "missingfiles"})

# ── Бот ───────────────────────────────────────────────────────────────────────
TOKEN = (_env("TELEGRAM_BOT_TOKEN", "") or _env("BOT_TOKEN", "") or "").strip()
ADMIN_ID = _int("ADMIN_TELEGRAM_ID", _int("ADMIN_ID", 0))
USER2_ID = _int("USER2_TELEGRAM_ID", _int("USER2_ID", 0))
QB_NOTIFY_CHAT_FALLBACK = _int("QB_NOTIFY_CHAT_FALLBACK", ADMIN_ID)

# ── Локальний Telegram Bot API (docker: telegram-bot-api + спільний volume) ───
LOCAL_TELEGRAM_BOT_API_BASE = (
    _env("LOCAL_TELEGRAM_BOT_API_BASE", "http://127.0.0.1:8081") or "http://127.0.0.1:8081"
).rstrip("/")
LOCAL_API_FILES_DIR = _env("LOCAL_API_FILES_DIR") or "/var/lib/telegram-bot-api"
# Увімкнено за замовчуванням: aiogram Bot ходить на локальний сервер (getFile + великі файли).
# Для діагностики через хмарний API: USE_LOCAL_TELEGRAM_BOT_API=0
USE_LOCAL_TELEGRAM_BOT_API = _bool("USE_LOCAL_TELEGRAM_BOT_API", True)


def create_telegram_bot(token: str):
    """Екземпляр Bot з HTTP-сесією на локальний Bot API (is_local=True), якщо дозволено конфігом."""
    from aiogram import Bot
    from aiogram.client.session.aiohttp import AiohttpSession
    from aiogram.client.telegram import BareFilesPathWrapper, TelegramAPIServer

    if not USE_LOCAL_TELEGRAM_BOT_API or not token:
        return Bot(token=token)
    base = (LOCAL_TELEGRAM_BOT_API_BASE or "").rstrip("/")
    if not base:
        return Bot(token=token)
    api = TelegramAPIServer.from_base(
        base,
        is_local=True,
        wrap_local_file=BareFilesPathWrapper(),
    )
    return Bot(token=token, session=AiohttpSession(api=api))

# ── Хмара / Nextcloud ─────────────────────────────────────────────────────────
# Шлях виду <html>/data/<користувач>/files → це Nextcloud; будь-який інший → звичайна папка,
# для якої chown/occ-сканування не потрібні.
NEXTCLOUD_USER_FILES_ROOT = (_env("NEXTCLOUD_USER_FILES_ROOT") or f"{DATA_DIR}/cloud").rstrip("/")
_nc_match = re.fullmatch(r"(?P<html>/.+)/data/(?P<user>[^/]+)/files", NEXTCLOUD_USER_FILES_ROOT)
NEXTCLOUD_ENABLED = _nc_match is not None
NEXTCLOUD_HTML_PREFIX = f"{_nc_match['html']}/" if _nc_match else ""
NEXTCLOUD_OCC_USER = _env("NEXTCLOUD_OCC_USER") or (_nc_match["user"] if _nc_match else "admin")
NEXTCLOUD_OCC_BIN = _env("NEXTCLOUD_OCC_BIN") or f"{NEXTCLOUD_HTML_PREFIX}occ"
NEXTCLOUD_OCC_WWW_USER = _env("NEXTCLOUD_OCC_WWW_USER", "www-data") or "www-data"
NEXTCLOUD_TG_SAVE_DIR_ADMIN = (
    _env("NEXTCLOUD_TG_SAVE_DIR_ADMIN") or f"{NEXTCLOUD_USER_FILES_ROOT}/{ADMIN_NAME}/Telegram"
)
NEXTCLOUD_TG_SAVE_DIR_USER2 = (
    _env("NEXTCLOUD_TG_SAVE_DIR_USER2") or f"{NEXTCLOUD_USER_FILES_ROOT}/{SECOND_USER_NAME}/Telegram"
)
NEXTCLOUD_TG_SCAN_PATH_ADMIN = (
    _env("NEXTCLOUD_TG_SCAN_PATH_ADMIN") or f"/{NEXTCLOUD_OCC_USER}/files/{ADMIN_NAME}/Telegram"
)
NEXTCLOUD_TG_SCAN_PATH_USER2 = (
    _env("NEXTCLOUD_TG_SCAN_PATH_USER2") or f"/{NEXTCLOUD_OCC_USER}/files/{SECOND_USER_NAME}/Telegram"
)
NEXTCLOUD_TG_TEMP_ARCH_ADMIN = (
    _env("NEXTCLOUD_TG_TEMP_ARCH_ADMIN") or f"{NEXTCLOUD_TG_SAVE_DIR_ADMIN}/temp_arch"
)
NEXTCLOUD_TG_TEMP_ARCH_USER2 = (
    _env("NEXTCLOUD_TG_TEMP_ARCH_USER2") or f"{NEXTCLOUD_TG_SAVE_DIR_USER2}/temp_arch"
)
NEXTCLOUD_TG_REL_FOLDER = _env("NEXTCLOUD_TG_REL_FOLDER") or f"{ADMIN_NAME}/Telegram"
NEXTCLOUD_TG_SAVE_DIR = NEXTCLOUD_TG_SAVE_DIR_ADMIN
NEXTCLOUD_TG_SCAN_PATH_DATAROOT = NEXTCLOUD_TG_SCAN_PATH_ADMIN
NEXTCLOUD_DOCKER_OCC_UID = _env("NEXTCLOUD_DOCKER_OCC_UID", "33") or "33"


def _docker_containers() -> dict[str, str]:
    raw = _env("DOCKER_CONTAINERS_JSON", "")
    if raw:
        try:
            data = json.loads(raw)
            if isinstance(data, dict):
                return {str(k): str(v) for k, v in data.items()}
        except json.JSONDecodeError:
            pass
    return {
        "jellyfin": _env("DOCKER_CONTAINER_JELLYFIN", "jellyfin") or "jellyfin",
        "nextcloud": _env("DOCKER_CONTAINER_NEXTCLOUD", "nextcloud") or "nextcloud",
        "qbittorrent": _env("DOCKER_CONTAINER_QBITTORRENT", "qbittorrent") or "qbittorrent",
    }


DOCKER_CONTAINERS = _docker_containers()
NEXTCLOUD_CONTAINER = DOCKER_CONTAINERS.get("nextcloud") or "nextcloud"

# ── Xbox ───────────────────────────────────────────────────────────────────────
XBOX_MEDIA_SUBSTR = _env("XBOX_MEDIA_SUBSTR", "xbox.com/play/media/") or "xbox.com/play/media/"
XBOX_SAVE_DIR = _env("XBOX_SAVE_DIR") or f"{NEXTCLOUD_USER_FILES_ROOT}/{ADMIN_NAME}/XboxVF"
# Порожньо = сканувати нічого (хмара без Nextcloud).
NEXTCLOUD_XBOX_SCAN_CMD = _env("NEXTCLOUD_XBOX_SCAN_CMD") or (
    f"docker exec -u {NEXTCLOUD_DOCKER_OCC_UID} {NEXTCLOUD_CONTAINER} php occ files:scan "
    f'--path="/{NEXTCLOUD_OCC_USER}/files/{ADMIN_NAME}/XboxVF"'
    if NEXTCLOUD_ENABLED
    else ""
)
_xua = _env(
    "XBOX_USER_AGENT",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
)
XBOX_REQUEST_HEADERS = {
    "User-Agent": _xua or "Mozilla/5.0",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": _env("XBOX_ACCEPT_LANGUAGE", "uk-UA,uk;q=0.9,en-US;q=0.8,en;q=0.7")
    or "uk-UA,uk;q=0.9,en-US;q=0.8,en;q=0.7",
}

# ── Моніторинг температури ────────────────────────────────────────────────────
ALARM_MESSAGE = _env("ALARM_MESSAGE", "🔥 Сервер перегрівається! Перевір охолодження.") or ""
TEMP_THRESHOLD_C = _float("TEMP_THRESHOLD_C", 85.0)
CHECK_INTERVAL_SEC = _int("CHECK_INTERVAL_SEC", 60)
ALARM_COOLDOWN_SEC = _int("ALARM_COOLDOWN_SEC", 600)
DISK_CHECK_PATH = _env("DISK_CHECK_PATH") or (DATA_DIR if os.path.isdir(DATA_DIR) else "/")
NOTES_DIR = _env("NOTES_DIR") or f"{DATA_DIR}/notes"
REMINDERS_JSON = _env("REMINDERS_JSON") or f"{DATA_DIR}/reminders/reminders.json"
NOTES_ROOT_DIR = _env("NOTES_ROOT_DIR") or f"{DATA_DIR}/notes"
REMINDERS_ROOT_DIR = _env("REMINDERS_ROOT_DIR") or f"{DATA_DIR}/reminders"
DISK_FREE_THRESHOLD_GB = _int("DISK_FREE_THRESHOLD_GB", 50)
DISK_ALARM_MESSAGE = _env(
    "DISK_ALARM_MESSAGE",
    (
        "SSD все! 🚫 Місця немає, я на межі детоксикації. 🤢 "
        "Чисти сміття, бо зараз усе ляже! ⚠️🧨"
    ),
) or ""

# ── Погода ────────────────────────────────────────────────────────────────────
WEATHER_CITY_LABEL = _env("WEATHER_CITY_LABEL", "Київ") or "Київ"
WEATHER_LAT = _float("WEATHER_LAT", 50.4501)
WEATHER_LON = _float("WEATHER_LON", 30.5234)

# ── Моніторинг 220V / Internet ────────────────────────────────────────────────
POWER_WIFI_MONITOR_ENABLED = _bool("POWER_WIFI_MONITOR_ENABLED", True)
POWER_ROUTER_PING_HOST = _env("POWER_ROUTER_PING_HOST", "192.168.1.1") or "192.168.1.1"
POWER_INTERNET_PING_HOST = _env("POWER_INTERNET_PING_HOST", "8.8.8.8") or "8.8.8.8"
POWER_WIFI_CHECK_INTERVAL_SEC = _int("POWER_WIFI_CHECK_INTERVAL_SEC", 30)
POWER_PING_MISS_THRESHOLD = _int("POWER_PING_MISS_THRESHOLD", 3)
POWER_WIFI_STATE_FILE = _env(
    "POWER_WIFI_STATE_FILE", str(PACKAGE_ROOT / "data" / "power_wifi_state.json")
) or str(PACKAGE_ROOT / "data" / "power_wifi_state.json")
POWER_WIFI_LOST_MESSAGE = _env(
    "POWER_WIFI_LOST_MESSAGE",
    "\U0001f50c Мережа 220V зникла. Перейшли на живлення від інвертора. Працюємо на акумуляторах! \U0001f50b",
) or ""
POWER_WIFI_RESTORED_MESSAGE = _env(
    "POWER_WIFI_RESTORED_MESSAGE",
    "\u26a1\ufe0f Центральне живлення відновлено! Інвертор перейшов у режим зарядки. \u2705",
) or ""
WATCHDOG_TEMP_THRESHOLD_C = _float("WATCHDOG_TEMP_THRESHOLD_C", 85.0)
WATCHDOG_DISK_CHECK_INTERVAL_SEC = _int("WATCHDOG_DISK_CHECK_INTERVAL_SEC", 3600)

# ── SmartESS / DESS Monitor ───────────────────────────────────────────────────
SMARTESS_DESS_DATA_URL = _env("SMARTESS_DESS_DATA_URL", "") or ""
SMARTESS_LOGIN = _env("SMARTESS_LOGIN", "") or ""
SMARTESS_PASSWORD = _env("SMARTESS_PASSWORD", "") or ""
SMARTESS_API_BASE = (
    _env("SMARTESS_API_BASE", "https://smart-ess.net/api/v1") or "https://smart-ess.net/api/v1"
).rstrip("/")
SMARTESS_POLL_INTERVAL_SEC = _int("SMARTESS_POLL_INTERVAL_SEC", 60)
ENERGY_DB_PATH = _env("ENERGY_DB_PATH", str(PACKAGE_ROOT / "data" / "energy.db")) or str(
    PACKAGE_ROOT / "data" / "energy.db"
)
DESS_ENERGY_JSON_FILE = _env(
    "DESS_ENERGY_JSON_FILE", str(PACKAGE_ROOT / "data" / "dess_energy.json")
) or str(PACKAGE_ROOT / "data" / "dess_energy.json")
DESS_ALERT_STATE_FILE = _env(
    "DESS_ALERT_STATE_FILE", str(PACKAGE_ROOT / "data" / "dess_alert_state.json")
) or str(PACKAGE_ROOT / "data" / "dess_alert_state.json")
NOTIFICATIONS_JSON = _env(
    "NOTIFICATIONS_JSON", str(PACKAGE_ROOT / "data" / "notifications.json")
) or str(PACKAGE_ROOT / "data" / "notifications.json")
NOTIFICATION_WATCH_STATE_FILE = _env(
    "NOTIFICATION_WATCH_STATE_FILE",
    str(PACKAGE_ROOT / "data" / "notification_watch_state.json"),
) or str(PACKAGE_ROOT / "data" / "notification_watch_state.json")
SMARTESS_NOTIFY_STATE_FILE = _env(
    "SMARTESS_NOTIFY_STATE_FILE", str(PACKAGE_ROOT / "data" / "smartess_notify_state.json")
) or str(PACKAGE_ROOT / "data" / "smartess_notify_state.json")
_smartess_off = (_env("SMARTESS_ENABLED", "") or "").strip().lower() in ("0", "false", "no", "off")
SMARTESS_ENABLED = (not _smartess_off) and (
    bool(SMARTESS_DESS_DATA_URL) or (bool(SMARTESS_LOGIN) and bool(SMARTESS_PASSWORD))
)

DATA_JOURNALS_DIR = _env("DATA_JOURNALS_DIR", str(PACKAGE_ROOT / "data" / "journals")) or str(
    PACKAGE_ROOT / "data" / "journals"
)
DOCS_MANUALS_DIR = _env("DOCS_MANUALS_DIR", str(PACKAGE_ROOT / "docs" / "manuals")) or str(
    PACKAGE_ROOT / "docs" / "manuals"
)


def qbt_paused() -> frozenset:
    return _QBT_PAUSED


def qbt_seeding() -> frozenset:
    return _QBT_SEEDING


def qbt_error() -> frozenset:
    return _QBT_ERROR
