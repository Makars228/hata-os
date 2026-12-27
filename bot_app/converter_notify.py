# -*- coding: utf-8 -*-
"""Журналювання помилок конвертера / yt-dlp у HataOS та коротке повідомлення в Telegram."""
from __future__ import annotations

import logging
import traceback

from aiogram.types import Message

logger = logging.getLogger(__name__)

TG_SHORT_MSG = "⚠️ Помилка завантаження. Деталі в журналі HataOS."


def log_converter_failure(tag: str, *, extra: str = "") -> None:
    """Викликати всередині except — записує traceback у notifications.json."""
    try:
        from storage.notifications import add_notification

        tb = traceback.format_exc()
        if not tb.strip():
            tb = "(немає traceback)"
        body = f"[{tag}]\n{extra}\n\n{tb}".strip()
        add_notification("converter", body[-10000:])
    except Exception as e:
        logger.warning("log_converter_failure: не вдалося записати в журнал: %s", e)


async def reply_converter_failure(message: Message, *, tag: str, extra: str = "") -> None:
    log_converter_failure(tag, extra=extra)
    await message.answer(TG_SHORT_MSG)
