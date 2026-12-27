# -*- coding: utf-8 -*-
import logging

from aiogram.types import CallbackQuery, Message

from bot_app.auth import (
    is_allowed,
    is_user2_callback_allowed,
    is_user2_id,
    is_user2_message_allowed,
)
from bot_app.dispatcher import dp
from config import ADMIN_ID
from storage.user_paths import ensure_user_dirs

logger = logging.getLogger(__name__)

_ROOT_MENU_TEXTS = frozenset(
    {
        "📝 Нотатки",
        "⏰ Нагадування",
        "🌤 Погода",
        "🔄 Конвертер",
        "🛠 Адмін",
        "\U0001f6e0 Адмін",
        "Torrents",
        "\U0001f4e5 Torrents",
        "💸 Журнал витрат",
        "\U0001f4d6 Журнали",
        "🚗 Авто",
    }
)


@dp.message.outer_middleware()
async def whitelist_middleware(handler, message: Message, data: dict):
    if not message.from_user:
        return
    event_update = data.get("event_update")
    if event_update is not None:
        print(f"DEBUG: Incoming update: {event_update.update_id}")
    uid = message.from_user.id
    txt = (message.text or message.caption or "")[:120]
    entity_types = ",".join(e.type for e in (message.entities or [])) or "-"
    logger.info(
        "GLOBAL TRACE: user_id=%s text=%r entities=%s",
        uid,
        txt,
        entity_types,
    )
    logger.info("Middleware allow check for %s", uid)
    logger.info("Middleware check: user_id=%s", uid)
    if not is_allowed(uid):
        logger.info("Middleware denied user_id=%s", uid)
        return
    ensure_user_dirs(uid)
    # Якщо користувач натиснув кнопку головного меню — виходимо з будь-якого FSM-стану.
    # Це прибирає "залипання" в майстрах (наприклад, у створенні нотатки).
    if message.text and message.text.strip() in _ROOT_MENU_TEXTS:
        state = data.get("state")
        if state is not None:
            await state.clear()
        if uid == ADMIN_ID:
            from bot_app.handlers_claude import leave_mode

            leave_mode()
    if is_user2_id(uid) and not is_user2_message_allowed(message):
        return
    return await handler(message, data)


@dp.callback_query.outer_middleware()
async def whitelist_cq_middleware(handler, query: CallbackQuery, data: dict):
    if not query.from_user:
        return
    event_update = data.get("event_update")
    if event_update is not None:
        print(f"DEBUG: Incoming update: {event_update.update_id}")
    uid = query.from_user.id
    logger.info("Middleware callback check: user_id=%s", uid)
    if not is_allowed(uid):
        return
    ensure_user_dirs(uid)
    if is_user2_id(uid) and not is_user2_callback_allowed(query):
        print(f"DEBUG: Middleware blocked callback {query.data} for user {query.from_user.id}")
        await query.answer("Немає доступу", show_alert=True)
        return
    return await handler(query, data)
