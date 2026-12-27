# -*- coding: utf-8 -*-
"""Налаштування, які змінюються у веб-панелі HataOS (без правки коду та .env).

Зберігаються у data/settings.json (права 0600, у git не потрапляє).
Пріоритет: settings.json → .env / змінні середовища → типове значення у config.py.
Порожнє значення у settings.json означає «взяти типове».

Модуль навмисно не імпортує config: config сам викликає apply_to_environ() на старті.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
SETTINGS_FILE = ROOT / "data" / "settings.json"


def _f(key: str, label: str, kind: str = "text", hint: str = "", placeholder: str = "") -> dict[str, str]:
    return {"key": key, "label": label, "type": kind, "hint": hint, "placeholder": placeholder}


# type: text | password | int | float | bool | url | path
SCHEMA: list[dict[str, Any]] = [
    {
        "id": "general",
        "title": "🖥 Сервер",
        "fields": [
            _f("SERVER_NAME", "Назва сервера", hint="Порожньо — модель заліза визначиться сама."),
            _f("HATA_PASSWORD", "Пароль входу в HataOS", "password", "Не коротше 8 символів."),
            _f("TEMP_THRESHOLD_C", "Тривога при температурі ЦП, °C", "float", placeholder="85"),
            _f("ALARM_MESSAGE", "Текст тривоги про перегрів", placeholder="🔥 Сервер перегрівається!"),
            _f("DISK_CHECK_PATH", "Диск, за яким стежити", "path", placeholder="/DATA"),
            _f("DISK_FREE_THRESHOLD_GB", "Попередити, коли вільно менше, ГБ", "int", placeholder="50"),
        ],
    },
    {
        "id": "telegram",
        "title": "✈️ Telegram-бот",
        "test": "telegram",
        "fields": [
            _f("TELEGRAM_BOT_TOKEN", "Токен бота", "password", "Створи бота у @BotFather і встав токен."),
            _f("ADMIN_TELEGRAM_ID", "Твій Telegram ID", "int", "Число. Дізнатися можна у @userinfobot."),
            _f("ADMIN_NAME", "Твоє ім'я (назва папки)", placeholder="Admin"),
            _f("USER2_TELEGRAM_ID", "Telegram ID другого користувача", "int",
               "Необов'язково. Матиме лише нотатки, нагадування, журнали, погоду й конвертер."),
            _f("SECOND_USER_NAME", "Ім'я другого користувача (назва папки)", placeholder="User2"),
        ],
    },
    {
        "id": "qbittorrent",
        "title": "📥 qBittorrent",
        "test": "qbittorrent",
        "detect": "qbittorrent",
        "fields": [
            _f("QB_HOST", "Адреса веб-інтерфейсу", "url", placeholder="http://127.0.0.1:8181"),
            _f("QB_USER", "Логін", placeholder="admin"),
            _f("QB_PASSWORD", "Пароль", "password"),
            _f("TORRENT_DEST_MOVIES", "Папка: фільми", "path", "Шлях має бачити сам qBittorrent."),
            _f("TORRENT_DEST_SHOWS", "Папка: серіали", "path"),
            _f("TORRENT_DEST_APPS", "Папка: програми", "path"),
            _f("TORRENT_DEST_TRASH", "Папка: різне", "path"),
        ],
    },
    {
        "id": "dess",
        "title": "🔌 Інвертор (DESS Monitor / SmartESS)",
        "test": "dess",
        "fields": [
            _f("DESS_USER", "Логін DESS Monitor", hint="Той самий акаунт, що на dessmonitor.com."),
            _f("DESS_PASS", "Пароль DESS Monitor", "password"),
            _f("DESS_STATION_ID", "PN або SN пристрою", hint="Порожньо — візьметься перший інвертор акаунта."),
        ],
    },
    {
        "id": "weather",
        "title": "🌤 Погода (місто за замовчуванням)",
        "fields": [
            _f("WEATHER_CITY_LABEL", "Місто", placeholder="Київ"),
            _f("WEATHER_LAT", "Широта", "float", placeholder="50.4501"),
            _f("WEATHER_LON", "Довгота", "float", placeholder="30.5234"),
        ],
    },
    {
        "id": "nextcloud",
        "title": "☁️ Хмара / Nextcloud",
        "fields": [
            _f("NEXTCLOUD_USER_FILES_ROOT", "Папка файлів користувача", "path",
               "Для Nextcloud шлях закінчується на /data/<користувач>/files. "
               "Порожньо — звичайна папка «cloud» без Nextcloud."),
            _f("NEXTCLOUD_OCC_USER", "Користувач Nextcloud", hint="Порожньо — береться зі шляху."),
            _f("DOCKER_CONTAINER_NEXTCLOUD", "Ім'я Docker-контейнера", placeholder="nextcloud"),
        ],
    },
    {
        "id": "tunnel",
        "title": "🌍 Доступ ззовні",
        "fields": [
            _f("HATA_PUBLIC_URL", "Постійна публічна адреса", "url", "Необов'язково."),
        ],
    },
]

FIELDS: dict[str, dict[str, str]] = {f["key"]: f for g in SCHEMA for f in g["fields"]}
SECRET_KEYS = frozenset(k for k, f in FIELDS.items() if f["type"] == "password")


def load() -> dict[str, str]:
    """Збережені значення. Невідомі ключі ігноруються."""
    try:
        raw = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        print(f"[settings] {SETTINGS_FILE} не прочитався ({exc}) — беру значення з .env")
        return {}
    if not isinstance(raw, dict):
        return {}
    return {k: str(v) for k, v in raw.items() if k in FIELDS and v is not None}


def write_private_json(path: Path, data: Any) -> None:
    """Атомарний запис із правами 0600 і збереженням власника наявного файлу/теки."""
    path.parent.mkdir(parents=True, exist_ok=True)
    owner = (path if path.exists() else path.parent).stat()
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.unlink(missing_ok=True)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    try:
        os.chown(tmp, owner.st_uid, owner.st_gid)
    except OSError:
        pass
    tmp.replace(path)


def apply_to_environ() -> None:
    os.environ.update(load())


def validate(key: str, value: Any) -> str:
    """Повертає очищене значення або кидає ValueError з поясненням українською."""
    field = FIELDS.get(key)
    if field is None:
        raise ValueError(f"Невідоме налаштування: {key}")
    if isinstance(value, bool):
        value = "1" if value else "0"
    text = str(value if value is not None else "").strip()
    label = field["label"]
    if len(text) > 1000 or any(ord(c) < 32 for c in text):
        raise ValueError(f"«{label}»: недопустимі символи або задовге значення.")
    if key == "HATA_PASSWORD" and len(text) < 8:
        raise ValueError("Пароль HataOS має бути не коротшим за 8 символів.")
    if not text:
        return ""
    kind = field["type"]
    if kind in ("int", "float"):
        text = text.replace(",", ".")
        try:
            number = int(text) if kind == "int" else float(text)
        except ValueError:
            raise ValueError(f"«{label}»: потрібне число.") from None
        if number != number or number in (float("inf"), float("-inf")):
            raise ValueError(f"«{label}»: потрібне число.")
    elif kind == "url" and not re.match(r"^https?://[^\s/]+", text):
        raise ValueError(f"«{label}»: адреса має починатися з http:// або https://.")
    elif kind == "path" and not text.startswith("/"):
        raise ValueError(f"«{label}»: потрібен повний шлях, що починається з «/».")
    if key in ("ADMIN_NAME", "SECOND_USER_NAME") and not re.fullmatch(r"\w[\w \-]{0,39}", text):
        raise ValueError(f"«{label}»: лише літери, цифри, пробіл, «-» та «_».")
    if key in ("NEXTCLOUD_OCC_USER", "DOCKER_CONTAINER_NEXTCLOUD") and not re.fullmatch(r"\w[\w.@\-]*", text):
        raise ValueError(f"«{label}»: недопустимі символи.")
    if key == "NEXTCLOUD_USER_FILES_ROOT" and re.search(r"[\"'`$\\;|&<>]", text):
        raise ValueError(f"«{label}»: недопустимі символи.")
    return text


def effective(key: str, saved: dict[str, str] | None = None) -> str:
    saved = load() if saved is None else saved
    return (saved[key] if key in saved else os.getenv(key, "")).strip()


def update(values: dict[str, Any]) -> list[str]:
    """Зберігає змінені поля, повертає їхні ключі. Порожній пароль = «не змінювати»."""
    saved = load()
    changed: list[str] = []
    for key, value in values.items():
        if key in SECRET_KEYS and not str(value or "").strip():
            continue
        clean = validate(key, value)
        if clean != effective(key, saved):
            saved[key] = clean
            changed.append(key)
    if changed or not SETTINGS_FILE.exists():
        write_private_json(SETTINGS_FILE, saved)
    return changed


def public_view() -> list[dict[str, Any]]:
    """Схема з поточними значеннями; паролі ніколи не віддаються — лише факт «задано»."""
    saved = load()
    groups = []
    for group in SCHEMA:
        fields = []
        for field in group["fields"]:
            value = effective(field["key"], saved)
            secret = field["key"] in SECRET_KEYS
            fields.append({**field, "value": "" if secret else value, "is_set": bool(value)})
        groups.append({**group, "fields": fields})
    return groups
