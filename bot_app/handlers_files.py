# -*- coding: utf-8 -*-
"""Завантаження файлів з локального Telegram Bot API у робочі копії.

Усі великі файли обробляються лише через шлях на спільному volume (shutil/sudo_copy),
без bot.download_file() — інакше спрацьовує ліміт хмарного API (~20 МБ).
"""
from __future__ import annotations

import os
from pathlib import Path

from config import LOCAL_API_FILES_DIR

def is_under_local_bot_api_storage(resolved_path: str) -> bool:
    """True, якщо resolved_path лежить у дереві LOCAL_API_FILES_DIR (спільний volume)."""
    if not resolved_path:
        return False
    try:
        real = Path(resolved_path).resolve()
        base = Path(LOCAL_API_FILES_DIR).resolve()
        real.relative_to(base)
        return True
    except (ValueError, OSError):
        return False


# Шлях сховища всередині контейнера telegram-bot-api.
LOCAL_BOT_API_CANONICAL_PREFIX = "/var/lib/telegram-bot-api"


def api_path_indicates_local_disk(api_file_path: str | None) -> bool:
    """file_path з getFile у локальному режимі часто починається з /var/lib/telegram-bot-api/…"""
    if not api_file_path:
        return False
    p = api_file_path.replace("\\", "/")
    if p.startswith(LOCAL_BOT_API_CANONICAL_PREFIX + "/") or p == LOCAL_BOT_API_CANONICAL_PREFIX:
        return True
    root = LOCAL_API_FILES_DIR.rstrip("/")
    return p.startswith(root + "/") or p == root


async def copy_from_resolved_tg_path(src_resolved: str, dest: str) -> tuple[bool, str]:
    """Копіює з локального сховища Bot API. Не викликати для шляхів поза volume."""
    from storage.files import sudo_copy

    if not src_resolved or not os.path.isfile(src_resolved):
        return False, "Джерело не існує або не файл"
    if not is_under_local_bot_api_storage(src_resolved):
        return (
            False,
            "Шлях поза LOCAL_API_FILES_DIR — очікується файл на диску локального Bot API",
        )
    return await sudo_copy(src_resolved, dest)
