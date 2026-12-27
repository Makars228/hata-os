# -*- coding: utf-8 -*-
import asyncio
import math
import tempfile
import zipfile
from datetime import datetime
from html import escape
from pathlib import Path

from aiogram import F
from aiogram.filters import Command
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from bot_app.dispatcher import dp
from bot_app.keyboards import main_menu_kb
from bot_app.auth import is_admin
from storage import journals as journals_store
from storage.notes_fs import (
    create_note_file,
    delete_note_file,
    ensure_notes_dir,
    list_note_basenames,
    note_path,
    read_note_file,
    replace_note_contents,
    search_note_basenames,
)
from system.ai_rag import invalidate_local_file_caches

PAGE_SIZE = 8
_PREVIEW_LEN = 3500


@dp.message(Command("notes_backup"))
async def notes_backup(message: Message):
    if not is_admin(message):
        await message.answer("⛔ Доступ лише для адміністратора.", reply_markup=main_menu_kb())
        return
    uid = message.from_user.id if message.from_user else None
    notes_root = ensure_notes_dir(uid)
    journals_store.ensure_journals_db()
    jdb = journals_store.db_path()
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_zip = Path(tempfile.gettempdir()) / f"notes_backup_{ts}.zip"
    try:
        with zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED) as zf:
            for p in notes_root.rglob("*"):
                if p.is_file():
                    zf.write(p, arcname=f"notes/{p.relative_to(notes_root)}")
            if jdb.is_file():
                zf.write(jdb, arcname="journals.db")
        await message.answer_document(
            FSInputFile(out_zip, filename=out_zip.name),
            caption="✅ Бекап нотаток + journals.db",
        )
    except Exception as e:
        await message.answer(f"❌ Помилка бекапу: {e}")
    finally:
        try:
            out_zip.unlink(missing_ok=True)
        except OSError:
            pass


async def _render_open_note_html(basename: str, user_id: int | None) -> str:
    content = await asyncio.to_thread(read_note_file, basename, user_id)
    disp = basename[:-4] if basename.lower().endswith(".txt") else basename
    body = content
    if len(body) > _PREVIEW_LEN:
        body = (
            body[:_PREVIEW_LEN]
            + "\n\n\u2026 (повний текст — кнопка «Скачати .txt»)"
        )
    text = f"\U0001f4c4 <b>{escape(disp)}</b>\n\n<pre>{escape(body)}</pre>"
    if len(text) > 4090:
        text = (
            f"\U0001f4c4 <b>{escape(disp)}</b>\n\n"
            f"<pre>{escape(body[:3000])}\u2026</pre>"
        )
    return text


class NotesStates(StatesGroup):
    waiting_new = State()
    waiting_search = State()
    viewing = State()
    waiting_edit_text = State()
    waiting_edit_confirm = State()


def _notes_main_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="\u2795 Нова", callback_data="nt:new")],
            [InlineKeyboardButton(text="\U0001f4d1 Список", callback_data="nt:lr")],
            [InlineKeyboardButton(text="\U0001f50d Пошук", callback_data="nt:find")],
        ]
    )


def _note_actions_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="\U0001f4e5 Скачати .txt", callback_data="nt:dl"
                ),
                InlineKeyboardButton(text="\U0001f5d1\ufe0f Видалити", callback_data="nt:rq"),
            ],
            [
                InlineKeyboardButton(
                    text="\u270f\ufe0f Редагувати", callback_data="nt:ed"
                )
            ],
            [
                InlineKeyboardButton(
                    text="\U0001f519 Назад до списку", callback_data="nt:bk"
                )
            ],
        ]
    )


def _delete_confirm_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="\u2705 Так, видалити", callback_data="nt:dy"
                ),
                InlineKeyboardButton(text="\u274c Ні", callback_data="nt:dn"),
            ]
        ]
    )


def _cancel_fsm_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="\u274c Скасувати", callback_data="nt:cx")]
        ]
    )


def _edit_cancel_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="\U0001f519 Назад до нотатки", callback_data="nt:erc"
                )
            ],
            [InlineKeyboardButton(text="\u274c У меню нотаток", callback_data="nt:cx")],
        ]
    )


def _edit_confirm_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="\u2705 Зберегти", callback_data="nt:esy"
                ),
                InlineKeyboardButton(text="\u21a9\ufe0f Інший текст", callback_data="nt:esn"),
            ],
            [
                InlineKeyboardButton(
                    text="\U0001f519 Назад до нотатки", callback_data="nt:erc"
                )
            ],
        ]
    )


def _list_nav_row(page: int, total_pages: int) -> list[InlineKeyboardButton]:
    row: list[InlineKeyboardButton] = []
    if page > 0:
        row.append(
            InlineKeyboardButton(
                text="\u2b05\ufe0f Назад", callback_data=f"nt:lp:{page - 1}"
            )
        )
    if page < total_pages - 1:
        row.append(
            InlineKeyboardButton(
                text="\u27a1\ufe0f Вперед", callback_data=f"nt:lp:{page + 1}"
            )
        )
    return row


def _build_list_kb(basenames: list[str], page: int) -> InlineKeyboardMarkup:
    total = len(basenames)
    total_pages = max(1, math.ceil(total / PAGE_SIZE)) if total else 1
    page = max(0, min(page, total_pages - 1))
    start = page * PAGE_SIZE
    chunk = basenames[start : start + PAGE_SIZE]

    rows: list[list[InlineKeyboardButton]] = []
    for i, name in enumerate(chunk):
        g = start + i
        label = name[:-4] if name.lower().endswith(".txt") else name
        if len(label) > 58:
            label = label[:55] + "..."
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"\U0001f4c4 {label}", callback_data=f"nt:o:{g}"
                )
            ]
        )

    nav = _list_nav_row(page, total_pages)
    if nav:
        rows.append(nav)

    rows.append(
        [
            InlineKeyboardButton(
                text="\U0001f519 У меню нотаток", callback_data="nt:hm"
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _list_caption(basenames: list[str], page: int, title: str) -> str:
    total = len(basenames)
    if total == 0:
        return f"{title}\n\nНотаток поки немає."
    total_pages = max(1, math.ceil(total / PAGE_SIZE))
    page = max(0, min(page, total_pages - 1))
    start = page * PAGE_SIZE
    chunk = basenames[start : start + PAGE_SIZE]
    lines = [title, "", f"Сторінка {page + 1} / {total_pages}", ""]
    for local_i, name in enumerate(chunk):
        disp = name[:-4] if name.lower().endswith(".txt") else name
        lines.append(f"{start + local_i + 1}. {disp}")
    return "\n".join(lines)


async def _render_list(
    target: Message,
    state: FSMContext,
    page: int,
    *,
    title: str = "\U0001f4d1 Нотатки",
) -> None:
    data = await state.get_data()
    basenames: list[str] = data.get("list_basenames") or []
    kb = _build_list_kb(basenames, page)
    text = _list_caption(basenames, page, title)
    try:
        await target.edit_text(text, reply_markup=kb)
    except Exception:
        await target.answer(text, reply_markup=kb)


@dp.message(F.text == "\U0001f4dd Нотатки")
async def notes_entry(message: Message, state: FSMContext):
    await state.set_state(None)
    await state.clear()
    await message.answer(
        "\U0001f4dd <b>Нотатки</b>\nОбери дію:",
        parse_mode="HTML",
        reply_markup=_notes_main_kb(),
    )


@dp.callback_query(F.data == "nt:hm")
async def notes_home_cq(query: CallbackQuery, state: FSMContext):
    await state.set_state(None)
    await state.update_data(list_basenames=[], list_mode="all")
    await query.answer()
    try:
        await query.message.edit_text(
            "\U0001f4dd <b>Нотатки</b>\nОбери дію:",
            parse_mode="HTML",
            reply_markup=_notes_main_kb(),
        )
    except Exception:
        await query.message.answer(
            "\U0001f4dd <b>Нотатки</b>\nОбери дію:",
            parse_mode="HTML",
            reply_markup=_notes_main_kb(),
        )


@dp.callback_query(F.data == "nt:new")
async def notes_new_start(query: CallbackQuery, state: FSMContext):
    await state.set_state(NotesStates.waiting_new)
    await query.answer()
    await query.message.answer(
        "\u2795 Надішли нотатку в форматі:\n<code>Тема!Текст нотатки</code>\n\n"
        "Після <code>!</code> — увесь залишок тексту.",
        parse_mode="HTML",
        reply_markup=_cancel_fsm_kb(),
    )


@dp.callback_query(F.data == "nt:find")
async def notes_find_start(query: CallbackQuery, state: FSMContext):
    await state.set_state(NotesStates.waiting_search)
    await query.answer()
    await query.message.answer(
        "\U0001f50d Надішли <b>слово</b> або <b>фрагмент дати</b> "
        "(наприклад <code>2026_04</code>) — пошук у назвах і в тексті файлів.",
        parse_mode="HTML",
        reply_markup=_cancel_fsm_kb(),
    )


@dp.callback_query(F.data == "nt:cx")
async def notes_cancel_fsm(query: CallbackQuery, state: FSMContext):
    await state.clear()
    await query.answer("Скасовано")
    try:
        await query.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    await query.message.answer(
        "\U0001f4dd Нотатки — обери дію:",
        reply_markup=_notes_main_kb(),
    )


@dp.callback_query(F.data == "nt:lr")
async def notes_list_reload(query: CallbackQuery, state: FSMContext):
    await query.answer()
    uid = query.from_user.id if query.from_user else None
    basenames = await asyncio.to_thread(list_note_basenames, uid)
    await state.update_data(list_basenames=basenames, list_mode="all")
    await _render_list(query.message, state, 0, title="\U0001f4d1 Усі нотатки")


@dp.callback_query(F.data.startswith("nt:lp:"))
async def notes_list_page(query: CallbackQuery, state: FSMContext):
    page = int(query.data.split(":")[2])
    await query.answer()
    data = await state.get_data()
    uid = query.from_user.id if query.from_user else None
    if not data.get("list_basenames"):
        basenames = await asyncio.to_thread(list_note_basenames, uid)
        await state.update_data(list_basenames=basenames, list_mode="all")
    mode = data.get("list_mode", "all")
    title = (
        "\U0001f50d Результати пошуку"
        if mode == "search"
        else "\U0001f4d1 Усі нотатки"
    )
    await _render_list(query.message, state, page, title=title)


@dp.callback_query(F.data.startswith("nt:o:"))
async def notes_open(query: CallbackQuery, state: FSMContext):
    uid = query.from_user.id if query.from_user else None
    idx = int(query.data.split(":")[2])
    await query.answer()
    data = await state.get_data()
    basenames: list[str] = data.get("list_basenames") or []
    if idx < 0 or idx >= len(basenames):
        await query.message.answer(
            "\u274c Нотатка більше не в списку. Відкрий «Список» знову.",
            reply_markup=_notes_main_kb(),
        )
        return
    basename = basenames[idx]
    page = idx // PAGE_SIZE
    try:
        text = await _render_open_note_html(basename, uid)
    except OSError:
        await query.message.answer(
            "\u274c Файл не знайдено.", reply_markup=_notes_main_kb()
        )
        return

    await state.set_state(NotesStates.viewing)
    await state.update_data(
        view_basename=basename,
        list_page=page,
        list_mode=data.get("list_mode", "all"),
    )

    try:
        await query.message.edit_text(
            text, parse_mode="HTML", reply_markup=_note_actions_kb()
        )
    except Exception:
        await query.message.answer(
            text, parse_mode="HTML", reply_markup=_note_actions_kb()
        )


@dp.callback_query(StateFilter(NotesStates.viewing), F.data == "nt:dl")
async def notes_download(query: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    basename = data.get("view_basename")
    if not basename:
        await query.answer("Немає файлу", show_alert=True)
        return
    uid = query.from_user.id if query.from_user else None
    path = note_path(basename, uid)
    if not path.is_file():
        await query.answer("Файл зник", show_alert=True)
        return
    await query.answer()
    await query.message.answer_document(
        FSInputFile(path, filename=basename), caption=basename
    )


@dp.callback_query(StateFilter(NotesStates.viewing), F.data == "nt:rq")
async def notes_delete_ask(query: CallbackQuery, state: FSMContext):
    await query.answer()
    data = await state.get_data()
    basename = data.get("view_basename", "")
    disp = basename[:-4] if basename.lower().endswith(".txt") else basename
    try:
        await query.message.edit_text(
            f"\U0001f5d1\ufe0f Видалити нотатку «{escape(disp)}»?\n"
            f"<code>{escape(basename)}</code>",
            parse_mode="HTML",
            reply_markup=_delete_confirm_kb(),
        )
    except Exception:
        pass


@dp.callback_query(StateFilter(NotesStates.viewing), F.data == "nt:dn")
async def notes_delete_cancel(query: CallbackQuery, state: FSMContext):
    uid = query.from_user.id if query.from_user else None
    await query.answer()
    data = await state.get_data()
    basename = data.get("view_basename")
    if not basename:
        return
    try:
        content = await asyncio.to_thread(read_note_file, basename, uid)
    except OSError:
        await notes_home_cq(query, state)
        return
    text = await _render_open_note_html(basename, uid)
    try:
        await query.message.edit_text(
            text, parse_mode="HTML", reply_markup=_note_actions_kb()
        )
    except Exception:
        pass


@dp.callback_query(StateFilter(NotesStates.viewing), F.data == "nt:ed")
async def notes_edit_start(query: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    basename = data.get("view_basename")
    if not basename:
        await query.answer("Немає файлу", show_alert=True)
        return
    await query.answer()
    await state.set_state(NotesStates.waiting_edit_text)
    await state.update_data(pending_edit_body=None)
    disp = basename[:-4] if basename.lower().endswith(".txt") else basename
    await query.message.answer(
        f"\u270f\ufe0f Редагування: <b>{escape(disp)}</b>\n\n"
        "Надішли <b>новий повний текст</b> нотатки одним повідомленням.\n"
        f"Поточний файл буде скопійовано в <code>{escape(basename)}.bak</code> перед записом.",
        parse_mode="HTML",
        reply_markup=_edit_cancel_kb(),
    )


@dp.callback_query(
    StateFilter(NotesStates.waiting_edit_text, NotesStates.waiting_edit_confirm),
    F.data == "nt:erc",
)
async def notes_edit_back_to_view(query: CallbackQuery, state: FSMContext):
    uid = query.from_user.id if query.from_user else None
    await query.answer()
    data = await state.get_data()
    basename = data.get("view_basename")
    if not basename:
        await state.clear()
        await query.message.answer(
            "\u274c Помилка стану.", reply_markup=_notes_main_kb()
        )
        return
    await state.update_data(pending_edit_body=None)
    await state.set_state(NotesStates.viewing)
    text = await _render_open_note_html(basename, uid)
    try:
        await query.message.edit_text(
            text, parse_mode="HTML", reply_markup=_note_actions_kb()
        )
    except Exception:
        await query.message.answer(
            text, parse_mode="HTML", reply_markup=_note_actions_kb()
        )


@dp.callback_query(StateFilter(NotesStates.waiting_edit_confirm), F.data == "nt:esy")
async def notes_edit_confirmed(query: CallbackQuery, state: FSMContext):
    uid = query.from_user.id if query.from_user else None
    data = await state.get_data()
    basename = data.get("view_basename")
    body = data.get("pending_edit_body")
    if not basename or body is None:
        await query.answer("Немає даних", show_alert=True)
        return
    try:
        await asyncio.to_thread(replace_note_contents, basename, body, uid)
    except OSError as e:
        await query.answer(f"Помилка: {e}", show_alert=True)
        return
    invalidate_local_file_caches()
    await state.update_data(pending_edit_body=None)
    await state.set_state(NotesStates.viewing)
    text = await _render_open_note_html(basename, uid)
    await query.answer("\u2705 Збережено")
    try:
        await query.message.edit_text(
            text, parse_mode="HTML", reply_markup=_note_actions_kb()
        )
    except Exception:
        await query.message.answer(
            text, parse_mode="HTML", reply_markup=_note_actions_kb()
        )


@dp.callback_query(StateFilter(NotesStates.waiting_edit_confirm), F.data == "nt:esn")
async def notes_edit_try_again(query: CallbackQuery, state: FSMContext):
    await query.answer()
    await state.set_state(NotesStates.waiting_edit_text)
    await state.update_data(pending_edit_body=None)
    await query.message.answer(
        "\u270f\ufe0f Надішли інший повний текст нотатки.",
        reply_markup=_edit_cancel_kb(),
    )


@dp.message(StateFilter(NotesStates.waiting_edit_text), F.text)
async def notes_edit_receive(message: Message, state: FSMContext):
    data = await state.get_data()
    basename = data.get("view_basename")
    if not basename:
        await state.clear()
        await message.answer(
            "\u274c Сесія прострочена. Відкрий нотатку знову.",
            reply_markup=_notes_main_kb(),
        )
        return
    text = message.text or ""
    if not text.strip():
        await message.answer(
            "\u26a0\ufe0f Текст не може бути порожнім.",
            reply_markup=_edit_cancel_kb(),
        )
        return
    await state.update_data(pending_edit_body=text)
    await state.set_state(NotesStates.waiting_edit_confirm)
    preview = text[:2000] + ("\n\n\u2026" if len(text) > 2000 else "")
    disp = basename[:-4] if basename.lower().endswith(".txt") else basename
    await message.answer(
        f"\U0001f4cb Перевір зміни для «{escape(disp)}»:\n\n"
        f"<pre>{escape(preview)}</pre>\n\n"
        "Зберегти поверх поточного файлу?",
        parse_mode="HTML",
        reply_markup=_edit_confirm_kb(),
    )


@dp.callback_query(StateFilter(NotesStates.viewing), F.data == "nt:dy")
async def notes_delete_yes(query: CallbackQuery, state: FSMContext):
    uid = query.from_user.id if query.from_user else None
    data = await state.get_data()
    basename = data.get("view_basename")
    page = int(data.get("list_page", 0))
    mode = data.get("list_mode", "all")
    if not basename:
        await query.answer()
        return
    try:
        await asyncio.to_thread(delete_note_file, basename, uid)
    except OSError:
        await query.answer("Не вдалося видалити", show_alert=True)
        return
    await query.answer("\u2705 Видалено")
    await state.set_state(None)
    if mode == "search":
        basenames = await asyncio.to_thread(search_note_basenames, data.get("last_query", ""), uid)
    else:
        basenames = await asyncio.to_thread(list_note_basenames, uid)
    await state.update_data(list_basenames=basenames, list_mode=mode, view_basename=None)
    total_pages = max(1, math.ceil(len(basenames) / PAGE_SIZE)) if basenames else 1
    page = min(page, total_pages - 1)
    title = (
        "\U0001f50d Результати пошуку"
        if mode == "search"
        else "\U0001f4d1 Усі нотатки"
    )
    await _render_list(query.message, state, page, title=title)


@dp.callback_query(StateFilter(NotesStates.viewing), F.data == "nt:bk")
async def notes_back_to_list(query: CallbackQuery, state: FSMContext):
    uid = query.from_user.id if query.from_user else None
    await query.answer()
    data = await state.get_data()
    page = int(data.get("list_page", 0))
    mode = data.get("list_mode", "all")
    await state.set_state(None)
    if mode == "search":
        q = data.get("last_query", "")
        basenames = await asyncio.to_thread(search_note_basenames, q, uid)
        await state.update_data(list_basenames=basenames, list_mode="search")
        title = "\U0001f50d Результати пошуку"
    else:
        basenames = await asyncio.to_thread(list_note_basenames, uid)
        await state.update_data(list_basenames=basenames, list_mode="all")
        title = "\U0001f4d1 Усі нотатки"
    await _render_list(query.message, state, page, title=title)


@dp.message(StateFilter(NotesStates.waiting_new), F.text)
async def notes_save_new(message: Message, state: FSMContext):
    uid = message.from_user.id if message.from_user else None
    text = message.text or ""
    if "!" not in text:
        await message.answer(
            "\u26a0\ufe0f Потрібен символ <code>!</code>: <code>Тема!Текст</code>",
            parse_mode="HTML",
            reply_markup=_cancel_fsm_kb(),
        )
        return
    topic, body = text.split("!", 1)
    topic = topic.strip()
    body = body.strip()
    if not topic:
        await message.answer(
            "\u26a0\ufe0f Тема перед <code>!</code> не може бути порожньою.",
            parse_mode="HTML",
            reply_markup=_cancel_fsm_kb(),
        )
        return
    try:
        name = await asyncio.to_thread(create_note_file, topic, body, None, uid)
    except OSError as e:
        await message.answer(f"\u274c Не вдалося зберегти: {e}")
        return
    await state.clear()
    await message.answer(
        f"\u2705 Збережено: <code>{escape(name)}</code>",
        parse_mode="HTML",
        reply_markup=_notes_main_kb(),
    )


@dp.message(StateFilter(NotesStates.waiting_search), F.text)
async def notes_run_search(message: Message, state: FSMContext):
    uid = message.from_user.id if message.from_user else None
    q = (message.text or "").strip()
    if not q:
        await message.answer(
            "\u26a0\ufe0f Надішли непорожній запит.", reply_markup=_cancel_fsm_kb()
        )
        return
    basenames = await asyncio.to_thread(search_note_basenames, q, uid)
    await state.set_state(None)
    await state.update_data(
        list_basenames=basenames, list_mode="search", last_query=q
    )
    kb = _build_list_kb(basenames, 0)
    caption = _list_caption(basenames, 0, f"\U0001f50d Пошук: «{q}»")
    await message.answer(caption, reply_markup=kb)
