# -*- coding: utf-8 -*-
from aiogram.types import CallbackQuery, Message

from config import ADMIN_ID, USER2_ID

_USER2_BLOCKED_TEXTS = frozenset(
    {
        "🛠 Адмін",
        "\U0001f6e0 Адмін",  # як у ReplyKeyboard (інколи без FE0F)
        "Torrents",
        "\U0001f4e5 Torrents",
        "🚗 Авто",
    }
)
_USER2_BLOCKED_COMMAND_PREFIXES = (
    "/cmd",
    "/apps",
    "/torrents",
    "/ai",
    "/ai_setup",
    "/car",
)
_USER2_BLOCKED_CALLBACK_PREFIXES = ("adm:", "tr:", "qm:", "car:")


def is_allowed(user_id: int) -> bool:
    return user_id in {ADMIN_ID, USER2_ID}


def is_user2_id(user_id: int) -> bool:
    return user_id == USER2_ID and USER2_ID != 0


def is_admin(message: Message) -> bool:
    return message.from_user is not None and message.from_user.id == ADMIN_ID


def is_admin_cq(query: CallbackQuery) -> bool:
    return query.from_user is not None and query.from_user.id == ADMIN_ID


def can_use_full_admin(message: Message) -> bool:
    return is_admin(message)


def is_user2_message_allowed(message: Message) -> bool:
    user = message.from_user
    if not user or not is_user2_id(user.id):
        return False
    if message.text:
        txt = message.text.strip()
        txt_low = txt.lower()
        if txt in _USER2_BLOCKED_TEXTS:
            return False
        if any(txt_low.startswith(cmd) for cmd in _USER2_BLOCKED_COMMAND_PREFIXES):
            return False
        return True
    # Дозволяємо медіа-повідомлення (потрібно для конвертера).
    return bool(
        message.document
        or message.photo
        or message.video
        or message.audio
        or message.voice
    )


def is_user2_callback_allowed(query: CallbackQuery) -> bool:
    user = query.from_user
    if not user or not is_user2_id(user.id):
        return False
    data = query.data or ""
    return not data.startswith(_USER2_BLOCKED_CALLBACK_PREFIXES)
