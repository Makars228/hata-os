# -*- coding: utf-8 -*-
"""Режими адміна в чаті: «🤖 Claude» і «💻 Термінал». Лише для ADMIN_ID."""
from __future__ import annotations

import asyncio
import json
import logging
import secrets
from pathlib import Path
from time import monotonic

from aiogram import Bot, F
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)

from bot_app.auth import is_admin, is_admin_cq
from bot_app.dispatcher import dp
from bot_app.keyboards import main_menu_kb
from config import PACKAGE_ROOT, TOKEN
from integrations.claude_agent import ClaudeRun

logger = logging.getLogger(__name__)

STATE_FILE = Path(PACKAGE_ROOT) / "data" / "claude_chat.json"
ROOT_TTL_SEC = 30 * 60
APPROVAL_TTL_SEC = 10 * 60
MSG_LIMIT = 3900

BTN_NEW = "🆕 Нова розмова"
BTN_ROOT_OFF = "🔴 Root: вимкнено"
BTN_ROOT_ON = "🟢 Root: увімкнено"
BTN_EXIT = "❌ Вийти"
_BUTTONS = {BTN_NEW, BTN_ROOT_OFF, BTN_ROOT_ON, BTN_EXIT}


def _load() -> dict:
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


_saved = _load()
_mode: str | None = _saved.get("mode")
_session_id: str | None = _saved.get("session_id")
# Root лише в пам'яті: після перезапуску бота завжди вимкнений.
_root_until: float = 0.0
_root_timer: asyncio.Task | None = None
_job: asyncio.Task | None = None
_approvals: dict[str, asyncio.Future] = {}


def _save() -> None:
    try:
        STATE_FILE.write_text(
            json.dumps({"mode": _mode, "session_id": _session_id}), encoding="utf-8"
        )
    except OSError as e:
        logger.warning("claude_chat.json: %s", e)


def root_enabled() -> bool:
    return monotonic() < _root_until


def _set_root(on: bool) -> None:
    global _root_until, _root_timer
    _root_until = monotonic() + ROOT_TTL_SEC if on else 0.0
    if _root_timer:
        _root_timer.cancel()
        _root_timer = None


def _busy() -> bool:
    return _job is not None and not _job.done()


def leave_mode() -> None:
    """Вихід із режиму: root вимикається, поточна робота зупиняється."""
    global _mode
    if _mode is None:
        return
    _mode = None
    _set_root(False)
    if _busy():
        _job.cancel()
    _save()


def _claude_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=BTN_ROOT_ON if root_enabled() else BTN_ROOT_OFF)],
            [KeyboardButton(text=BTN_NEW), KeyboardButton(text=BTN_EXIT)],
        ],
        resize_keyboard=True,
        input_field_placeholder="Напиши, що зробити…",
    )


def _terminal_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=BTN_EXIT)]],
        resize_keyboard=True,
        input_field_placeholder="Команда…",
    )


def _redact(text: str) -> str:
    return text.replace(TOKEN, "<токен бота>") if TOKEN else text


def _chunks(text: str) -> list[str]:
    out = []
    while len(text) > MSG_LIMIT:
        cut = text.rfind("\n", MSG_LIMIT // 2, MSG_LIMIT)
        cut = cut if cut > 0 else MSG_LIMIT
        out.append(text[:cut])
        text = text[cut:].lstrip("\n")
    if text.strip():
        out.append(text)
    return out


def _in_mode(message: Message) -> bool:
    return _mode is not None and is_admin(message)


def _is_mode_text(message: Message) -> bool:
    return _in_mode(message) and bool(message.text) and not message.text.startswith("/")


@dp.callback_query(F.data == "adm:claude")
async def open_claude(query: CallbackQuery, state: FSMContext):
    global _mode
    if not is_admin_cq(query):
        await query.answer("Немає доступу", show_alert=True)
        return
    await query.answer()
    await state.clear()
    _mode = "claude"
    _save()
    tail = "Продовжуємо попередню розмову." if _session_id else "Це нова розмова."
    await query.message.answer(
        "🤖 Claude на зв'язку. Пиши звичайним текстом, що треба.\n"
        f"{tail}\n\n"
        "Дивитися файли й журнали він може сам, а на зміни питатиме дозвіл.\n"
        "Root вмикається кнопкою на 30 хвилин.",
        reply_markup=_claude_kb(),
        parse_mode=None,
    )


@dp.callback_query(F.data == "adm:term")
async def open_terminal(query: CallbackQuery, state: FSMContext):
    global _mode
    if not is_admin_cq(query):
        await query.answer("Немає доступу", show_alert=True)
        return
    await query.answer()
    await state.clear()
    leave_mode()
    _mode = "terminal"
    _save()
    await query.message.answer(
        "💻 Термінал. Кожне повідомлення виконується як команда від root, одразу й без "
        "підтвердження.\n\n"
        "cd діє лише в межах одного повідомлення: cd /DATA && ls",
        reply_markup=_terminal_kb(),
        parse_mode=None,
    )


# Кнопки клавіатури працюють незалежно від режиму: після рестарту вони лишаються на екрані.
@dp.message(F.text.in_(_BUTTONS), is_admin)
async def mode_buttons(message: Message, bot: Bot):
    global _session_id, _root_timer
    text = message.text
    if text == BTN_EXIT:
        leave_mode()
        await message.answer("Головне меню:", reply_markup=main_menu_kb(message.from_user.id))
        return
    if _mode != "claude":
        await message.answer(
            "Режим Claude закрито. Відкрий: Адмін → 🤖 Claude.",
            reply_markup=main_menu_kb(message.from_user.id),
        )
        return
    if text == BTN_NEW:
        if _busy():
            await message.answer("⏳ Claude ще працює. Спершу зупини його.")
            return
        _session_id = None
        _save()
        await message.answer("🆕 Почали нову розмову.", reply_markup=_claude_kb())
        return
    if text == BTN_ROOT_OFF:
        _set_root(True)
        _root_timer = asyncio.create_task(_root_expiry(bot, message.chat.id))
        await message.answer(
            "🟢 Root увімкнено на 30 хвилин. Кожну root-команду все одно підтверджуєш ти.",
            reply_markup=_claude_kb(),
        )
    else:
        _set_root(False)
        await message.answer("🔴 Root вимкнено.", reply_markup=_claude_kb())


async def _root_expiry(bot: Bot, chat_id: int) -> None:
    global _root_timer
    await asyncio.sleep(ROOT_TTL_SEC + 1)
    _root_timer = None
    if _mode == "claude":
        await bot.send_message(
            chat_id, "🔴 Минуло 30 хвилин, root вимкнено.", reply_markup=_claude_kb()
        )


@dp.message(StateFilter(None), _is_mode_text)
async def mode_text(message: Message, bot: Bot):
    global _job
    if _mode == "terminal":
        # Імпорт тут, щоб обробники handlers_other не зареєструвалися раніше за ці.
        from bot_app.handlers_other import run_shell_and_reply

        await run_shell_and_reply(message, message.text.strip(), _terminal_kb())
        return
    if _busy():
        await message.answer("⏳ Claude ще працює над попереднім. Зачекай або натисни «⏹ Зупинити».")
        return
    _job = asyncio.create_task(_run_claude(bot, message.chat.id, message.text))


async def _run_claude(bot: Bot, chat_id: int, prompt: str) -> None:
    global _session_id
    stop_kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="⏹ Зупинити", callback_data="adm:cc:stop")]]
    )
    status = None
    last_edit = 0.0

    async def progress(line: str) -> None:
        nonlocal last_edit
        if status is None or monotonic() - last_edit < 3:
            return
        last_edit = monotonic()
        try:
            await status.edit_text(
                _redact(f"⏳ Працюю…\n{line}"), reply_markup=stop_kb, parse_mode=None
            )
        except Exception as e:
            logger.debug("claude progress: %s", e)

    async def ask(title: str, note: str, body: str) -> bool:
        return await _ask_user(bot, chat_id, title, note, body)

    try:
        status = await bot.send_message(chat_id, "⏳ Думаю…", reply_markup=stop_kb)
        result = await ClaudeRun(ask, root_enabled, progress).run(prompt, _session_id)
        _session_id = result.session_id
        _save()
        text = _redact(("❌ " if result.is_error else "") + result.text)
        for part in _chunks(text):
            await bot.send_message(chat_id, part, parse_mode=None)
    except asyncio.CancelledError:
        await bot.send_message(chat_id, "⏹ Зупинено.")
    except Exception as e:
        logger.exception("Claude")
        await bot.send_message(chat_id, _redact(f"❌ Помилка: {e}")[:MSG_LIMIT], parse_mode=None)
    finally:
        if status is not None:
            try:
                await status.delete()
            except Exception:
                pass


async def _ask_user(bot: Bot, chat_id: int, title: str, note: str, body: str) -> bool:
    """Показує дію повністю (довгу — файлом) і чекає на кнопку. Без відповіді — відмова."""
    token = secrets.token_hex(8)
    future: asyncio.Future = asyncio.get_running_loop().create_future()
    _approvals[token] = future
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[
            InlineKeyboardButton(text="✅ Дозволити", callback_data=f"adm:cc:y:{token}"),
            InlineKeyboardButton(text="❌ Ні", callback_data=f"adm:cc:n:{token}"),
        ]]
    )
    body = _redact(body)
    head = f"❓ {title}" + (f"\n{_redact(note)[:500]}" if note else "")
    verdict = "⌛ Немає відповіді, відмовлено"
    asked = None
    try:
        if len(head) + len(body) > MSG_LIMIT:
            await bot.send_document(
                chat_id, BufferedInputFile(body.encode("utf-8"), filename="diya.txt")
            )
            shown = f"{head}\n\n⚠️ Текст довгий, повністю він у файлі вище."
        else:
            shown = f"{head}\n\n{body}"
        asked = await bot.send_message(chat_id, shown, reply_markup=kb, parse_mode=None)
        allowed = await asyncio.wait_for(future, APPROVAL_TTL_SEC)
        verdict = "✅ Дозволено" if allowed else "❌ Відмовлено"
        return allowed
    except asyncio.TimeoutError:
        return False
    except asyncio.CancelledError:
        verdict = "⏹ Скасовано"
        raise
    finally:
        _approvals.pop(token, None)
        if asked is not None:
            try:
                await asked.edit_text(f"{shown}\n\n{verdict}", reply_markup=None, parse_mode=None)
            except Exception as e:
                logger.debug("claude approval edit: %s", e)


@dp.callback_query(F.data.startswith("adm:cc:"))
async def claude_callbacks(query: CallbackQuery):
    if not is_admin_cq(query):
        await query.answer("Немає доступу", show_alert=True)
        return
    parts = query.data.split(":")
    if parts[2] == "stop":
        if _busy():
            _job.cancel()
            await query.answer("Зупиняю…")
        else:
            await query.answer("Вже нічого не виконується.")
        return
    future = _approvals.get(parts[3]) if len(parts) == 4 else None
    if future is None or future.done():
        await query.answer("Цей запит уже неактуальний.", show_alert=True)
        return
    future.set_result(parts[2] == "y")
    await query.answer()
