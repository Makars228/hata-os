# -*- coding: utf-8 -*-
"""Конвертер: посилання (yt-dlp), відео/фото/docx. Тимчасові файли лише в temp_convert/."""
from __future__ import annotations

import asyncio
import re
import subprocess
import uuid
from pathlib import Path

from aiogram import F
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    User,
)

from bot_app.converter_notify import reply_converter_failure
from bot_app.dispatcher import dp
from bot_app.handlers_files import copy_from_resolved_tg_path
from bot_app.handlers_other import debug_file_button_kb
from bot_app.keyboards import main_menu_kb
from config import CONVERT_TEMP_DIR, TELEGRAM_UPLOAD_MAX_BYTES
from system.convert_ops import (
    docx_to_pdf,
    file_size,
    image_convert,
    rm_tree,
    video_compress,
    video_reencode_mp4_browser_safe,
    video_to_mp3,
    ytdlp_quality_max_height,
    yt_dlp_download,
)
from telegram_api.get_file import get_file_with_retry
from telegram_api.local_files import (
    classify_wait_schedule,
    find_file_with_retry,
    find_media_walk_fallback,
    walk_find_newest_by_ext,
)
from storage.nextcloud import resolve_storage_profile, save_media_to_nextcloud

_CONVERTER_BTN = "🔄 Конвертер"
_URL_RE = re.compile(r"https?://\S+", re.I)


class ConvertStates(StatesGroup):
    waiting_for_convert = State()
    waiting_url_choice = State()
    waiting_video_quality = State()
    waiting_file_action = State()


def _session_root(message: Message) -> Path:
    uid = message.from_user.id if message.from_user else 0
    return Path(CONVERT_TEMP_DIR) / str(uid)


def _new_session_dir(message: Message) -> Path:
    base = _session_root(message) / str(uuid.uuid4())
    base.mkdir(parents=True, exist_ok=True)
    return base


def _intro_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="❌ Скасувати", callback_data="cv:cancel")],
        ]
    )


def _url_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🎵 MP3", callback_data="cv:u:mp3"),
                InlineKeyboardButton(text="🎬 Відео", callback_data="cv:u:vid"),
            ],
            [InlineKeyboardButton(text="❌ Скасувати", callback_data="cv:cancel")],
        ]
    )


def _quality_kb() -> InlineKeyboardMarkup:
    pairs = [
        ("144p", "144"),
        ("360p", "360"),
        ("480p", "480"),
        ("720p", "720"),
        ("1080p", "1080"),
        ("Найкраще", "best"),
    ]
    rows: list[list[InlineKeyboardButton]] = []
    for i in range(0, len(pairs), 2):
        row = [
            InlineKeyboardButton(
                text=f"📹 {pairs[i][0]}",
                callback_data=f"cv:q:{pairs[i][1]}",
            )
        ]
        if i + 1 < len(pairs):
            row.append(
                InlineKeyboardButton(
                    text=f"📹 {pairs[i + 1][0]}",
                    callback_data=f"cv:q:{pairs[i + 1][1]}",
                )
            )
        rows.append(row)
    rows.append([InlineKeyboardButton(text="❌ Скасувати", callback_data="cv:cancel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


_QUALITY_TAG_TO_LABEL = {
    "144": "144p",
    "360": "360p",
    "480": "480p",
    "720": "720p",
    "1080": "1080p",
    "best": "Best",
}


def _video_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🎵 У MP3", callback_data="cv:v:a"),
                InlineKeyboardButton(text="🗜 Стиснути MP4", callback_data="cv:v:c"),
            ],
            [InlineKeyboardButton(text="❌ Скасувати", callback_data="cv:cancel")],
        ]
    )


def _image_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🖼 JPG", callback_data="cv:i:j"),
                InlineKeyboardButton(text="🖼 PNG", callback_data="cv:i:p"),
            ],
            [InlineKeyboardButton(text="❌ Скасувати", callback_data="cv:cancel")],
        ]
    )


def _docx_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="📄 У PDF", callback_data="cv:d:p")],
            [InlineKeyboardButton(text="❌ Скасувати", callback_data="cv:cancel")],
        ]
    )


def _is_media_url(url: str) -> bool:
    u = url.lower()
    return (
        "youtube.com" in u
        or "youtu.be" in u
        or "tiktok.com" in u
        or "vm.tiktok.com" in u
    )


async def _cleanup_state(state: FSMContext) -> None:
    data = await state.get_data()
    sd = data.get("session_dir")
    if sd:
        rm_tree(Path(sd))
    await state.clear()


async def _download_tg_file(message: Message, dest: Path) -> None:
    file_id = None
    file_size = None
    orig_name = "file.bin"
    if message.document:
        file_id = message.document.file_id
        file_size = message.document.file_size
        orig_name = message.document.file_name or "file.bin"
    elif message.video:
        file_id = message.video.file_id
        file_size = message.video.file_size
        orig_name = message.video.file_name or "video.mp4"
    elif message.photo:
        file_id = message.photo[-1].file_id
        file_size = message.photo[-1].file_size
        orig_name = "photo.jpg"
    elif message.audio:
        file_id = message.audio.file_id
        file_size = message.audio.file_size
        orig_name = message.audio.file_name or "audio.mp3"
    elif message.voice:
        file_id = message.voice.file_id
        file_size = message.voice.file_size
        orig_name = "voice.ogg"
    if not file_id:
        raise ValueError("Немає файлу для завантаження.")

    file_info = await get_file_with_retry(message.bot, file_id, file_size)
    delays = classify_wait_schedule(file_size)
    found_path = await find_file_with_retry(file_info.file_path, delays)
    if not found_path:
        found_path = await find_media_walk_fallback(message, orig_name, file_size)
    if not found_path:
        ext = Path(orig_name).suffix.lower().lstrip(".")
        if ext:
            found_path = await asyncio.to_thread(walk_find_newest_by_ext, ext)
    if not found_path:
        raise RuntimeError("Файл не знайдено на локальному диску Telegram API.")

    ok, err = await copy_from_resolved_tg_path(found_path, str(dest))
    if not ok:
        raise RuntimeError(err or "sudo cp завершився з помилкою")


def _tg_file_size(message: Message) -> int | None:
    if message.document and message.document.file_size:
        return int(message.document.file_size)
    if message.video and message.video.file_size:
        return int(message.video.file_size)
    if message.audio and message.audio.file_size:
        return int(message.audio.file_size)
    if message.voice and message.voice.file_size:
        return int(message.voice.file_size)
    if message.photo:
        return message.photo[-1].file_size
    return None


def _tg_file_id(message: Message) -> str | None:
    if message.document:
        return message.document.file_id
    if message.video:
        return message.video.file_id
    if message.audio:
        return message.audio.file_id
    if message.voice:
        return message.voice.file_id
    if message.photo:
        return message.photo[-1].file_id
    return None


async def _send_file_or_too_big(
    message: Message,
    path: Path,
    caption: str | None = None,
    *,
    storage_user: User | None = None,
) -> bool:
    """Повертає True, якщо відправлено."""
    sz = file_size(path)
    if sz > TELEGRAM_UPLOAD_MAX_BYTES:
        await message.answer(
            f"⚠️ Файл занадто великий для Telegram: {sz / (1024 * 1024):.1f} МБ "
            f"(ліміт ~{TELEGRAM_UPLOAD_MAX_BYTES // (1024 * 1024)} МБ). 😓"
        )
        return False
    # Зберігаємо результат у персональну папку Nextcloud перед відправкою.
    # У callback message часто від бота — тоді from_user не той; передавай storage_user=query.from_user.
    profile = resolve_storage_profile(storage_user or message.from_user)
    try:
        await save_media_to_nextcloud(str(path), path.name, profile)
    except Exception:
        pass
    await message.answer_document(FSInputFile(path), caption=caption)
    return True


@dp.message(Command("converter"))
@dp.message(F.text == _CONVERTER_BTN)
async def convert_entry(message: Message, state: FSMContext):
    await _cleanup_state(state)
    session = _new_session_dir(message)
    await state.set_state(ConvertStates.waiting_for_convert)
    await state.update_data(session_dir=str(session))
    await message.answer(
        "🔄 <b>Конвертер</b>\n\n"
        "Надішліть посилання (YouTube/TikTok) або файл (відео, фото, документ).\n"
        "Підтримується конвертація .doc/.docx у PDF.",
        parse_mode="HTML",
        reply_markup=_intro_kb(),
    )


@dp.callback_query(F.data == "cv:cancel")
async def convert_cancel(query: CallbackQuery, state: FSMContext):
    await query.answer("Скасовано")
    await _cleanup_state(state)
    uid = query.from_user.id if query.from_user else None
    await query.message.answer("Конвертер закрито. 👋", reply_markup=main_menu_kb(uid))


@dp.message(StateFilter(ConvertStates.waiting_for_convert), F.text)
async def convert_got_text(message: Message, state: FSMContext):
    text = (message.text or "").strip()
    m = _URL_RE.search(text)
    if not m or not _is_media_url(m.group(0)):
        await message.answer(
            "⚠️ Надішли посилання YouTube/TikTok або файл.",
            reply_markup=_intro_kb(),
        )
        return
    url = m.group(0).rstrip(").,]")
    await state.update_data(pending_url=url)
    await state.set_state(ConvertStates.waiting_url_choice)
    await message.answer("Обери формат завантаження:", reply_markup=_url_kb())


@dp.message(StateFilter(ConvertStates.waiting_url_choice), F.text)
async def convert_url_replace(message: Message, state: FSMContext):
    text = (message.text or "").strip()
    m = _URL_RE.search(text)
    if not m or not _is_media_url(m.group(0)):
        await message.answer(
            "⚠️ Надішли посилання YouTube/TikTok або натисни «Скасувати».",
            reply_markup=_url_kb(),
        )
        return
    url = m.group(0).rstrip(").,]")
    await state.update_data(pending_url=url)
    await message.answer("Посилання оновлено! Обери формат:", reply_markup=_url_kb())


@dp.message(StateFilter(ConvertStates.waiting_video_quality), F.text)
async def convert_video_quality_url_replace(message: Message, state: FSMContext):
    text = (message.text or "").strip()
    m = _URL_RE.search(text)
    if not m or not _is_media_url(m.group(0)):
        await message.answer(
            "⚠️ Надішли посилання YouTube/TikTok або натисни «Скасувати».",
            reply_markup=_quality_kb(),
        )
        return
    url = m.group(0).rstrip(").,]")
    await state.update_data(pending_url=url)
    await message.answer("Посилання оновлено! Обери якість:", reply_markup=_quality_kb())


@dp.message(
    StateFilter(ConvertStates.waiting_for_convert),
    F.document | F.video | F.photo | F.audio | F.voice,
)
async def convert_got_file(message: Message, state: FSMContext):
    data = await state.get_data()
    session = Path(data["session_dir"])
    sz = _tg_file_size(message)
    if sz and sz > TELEGRAM_UPLOAD_MAX_BYTES:
        await message.answer(
            f"⚠️ Файл завеликий (~{sz / (1024 * 1024):.1f} МБ). "
            f"Ліміт для завантаження ~{TELEGRAM_UPLOAD_MAX_BYTES // (1024 * 1024)} МБ."
        )
        return

    if message.document:
        name = (message.document.file_name or "file").lower()
        mime = (message.document.mime_type or "").lower()
    elif message.video:
        name = "video.mp4"
        mime = "video/mp4"
    elif message.photo:
        name = "photo.jpg"
        mime = "image/jpeg"
    elif message.audio:
        name = (message.audio.file_name or "audio.mp3").lower()
        mime = (message.audio.mime_type or "").lower()
    else:
        name = "voice.ogg"
        mime = "audio/ogg"

    dest = session / Path(name).name
    source_file_id = _tg_file_id(message)
    try:
        await _download_tg_file(message, dest)
    except Exception as e:
        if source_file_id and "Файл не знайдено на локальному диску Telegram API." in str(e):
            await message.answer(
                f"❌ Завантаження не вдалося: {e}",
                reply_markup=debug_file_button_kb(source_file_id, "convert"),
            )
        else:
            await message.answer(f"❌ Завантаження не вдалося: {e}")
        rm_tree(session)
        await state.clear()
        await message.answer(
            "Спробуй ще раз.",
            reply_markup=main_menu_kb(message.from_user.id if message.from_user else None),
        )
        return

    await state.update_data(input_file=str(dest))

    if (
        name.endswith(".docx")
        or name.endswith(".doc")
        or mime.endswith("wordprocessingml.document")
        or mime == "application/msword"
    ):
        await state.set_state(ConvertStates.waiting_file_action)
        await message.answer("Документ Word (.doc/.docx) — конвертація:", reply_markup=_docx_kb())
        return
    if message.photo or mime.startswith("image/"):
        await state.set_state(ConvertStates.waiting_file_action)
        await message.answer("Зображення — обери формат:", reply_markup=_image_kb())
        return
    if message.video or mime.startswith("video/"):
        await state.set_state(ConvertStates.waiting_file_action)
        await message.answer("Відео — обери дію:", reply_markup=_video_kb())
        return

    try:
        dest.unlink()
    except OSError:
        pass
    await message.answer(
        "⚠️ Цей тип файлу поки не підтримую. Спробуй відео, фото, .doc або .docx.",
        reply_markup=_intro_kb(),
    )


@dp.callback_query(StateFilter(ConvertStates.waiting_url_choice), F.data == "cv:u:vid")
async def convert_video_pick_quality(query: CallbackQuery, state: FSMContext):
    await query.answer()
    await state.set_state(ConvertStates.waiting_video_quality)
    await query.message.answer("Обери якість відео:", reply_markup=_quality_kb())


@dp.callback_query(StateFilter(ConvertStates.waiting_url_choice), F.data == "cv:u:mp3")
async def convert_url_run_mp3(query: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    session = Path(data["session_dir"])
    url = data.get("pending_url") or ""
    await query.answer("⏳ Завантажую…")
    try:
        out = await asyncio.to_thread(yt_dlp_download, url, session, audio_mp3=True)
        ok = await _send_file_or_too_big(
            query.message, out, storage_user=query.from_user
        )
        if ok:
            await query.message.answer("Ось твій файл! 🎉")
    except subprocess.CalledProcessError as e:
        await reply_converter_failure(
            query.message,
            tag="yt-dlp (Telegram, CalledProcessError)",
            extra=f"URL: {url}\nfmt: mp3\n{(e.stderr or e.stdout or '')[:2000]}",
        )
    except Exception as e:
        await reply_converter_failure(
            query.message,
            tag="yt-dlp (Telegram)",
            extra=f"URL: {url}\n{type(e).__name__}: {e}",
        )
    finally:
        rm_tree(session)
        await state.clear()
    uid = query.from_user.id if query.from_user else None
    await query.message.answer("Готово! ✨", reply_markup=main_menu_kb(uid))


@dp.callback_query(StateFilter(ConvertStates.waiting_video_quality), F.data.startswith("cv:q:"))
async def convert_url_run_video_quality(query: CallbackQuery, state: FSMContext):
    tag = query.data.split(":")[-1]
    quality = _QUALITY_TAG_TO_LABEL.get(tag, "Best")
    data = await state.get_data()
    session = Path(data["session_dir"])
    url = data.get("pending_url") or ""
    await query.answer("⏳ Завантажую…")
    try:
        out = await asyncio.to_thread(
            yt_dlp_download, url, session, audio_mp3=False, quality=quality
        )
        safe = session / f"{out.stem}_browser_safe.mp4"
        max_h = ytdlp_quality_max_height(quality)
        await asyncio.to_thread(
            video_reencode_mp4_browser_safe,
            out,
            safe,
            max_video_height=max_h,
        )
        try:
            out.unlink(missing_ok=True)
        except OSError:
            pass
        out = safe
        ok = await _send_file_or_too_big(
            query.message, out, storage_user=query.from_user
        )
        if ok:
            await query.message.answer("Ось твій файл! 🎉")
    except subprocess.CalledProcessError as e:
        await reply_converter_failure(
            query.message,
            tag="yt-dlp (Telegram, CalledProcessError)",
            extra=f"URL: {url}\nquality: {quality}\n{(e.stderr or e.stdout or '')[:2000]}",
        )
    except Exception as e:
        await reply_converter_failure(
            query.message,
            tag="yt-dlp (Telegram)",
            extra=f"URL: {url}\n{type(e).__name__}: {e}",
        )
    finally:
        rm_tree(session)
        await state.clear()
    uid = query.from_user.id if query.from_user else None
    await query.message.answer("Готово! ✨", reply_markup=main_menu_kb(uid))


@dp.callback_query(
    StateFilter(ConvertStates.waiting_file_action), F.data.startswith("cv:v:")
)
async def convert_video_cb(query: CallbackQuery, state: FSMContext):
    if query.data not in ("cv:v:a", "cv:v:c"):
        await query.answer()
        return
    data = await state.get_data()
    src = Path(data.get("input_file") or "")
    session = Path(data.get("session_dir") or "")
    if not src.is_file():
        await query.answer("Немає файлу", show_alert=True)
        return
    await query.answer("⏳ Обробляю…")
    try:
        if query.data == "cv:v:a":
            out = session / (src.stem + ".mp3")
            await asyncio.to_thread(video_to_mp3, src, out)
        else:
            out = session / (src.stem + "_small.mp4")
            await asyncio.to_thread(video_compress, src, out)
        await _send_file_or_too_big(
            query.message, out, storage_user=query.from_user
        )
    except Exception as e:
        await query.message.answer(f"❌ Відео: {e}")
    finally:
        rm_tree(session)
        await state.clear()
    uid = query.from_user.id if query.from_user else None
    await query.message.answer("Готово! ✨", reply_markup=main_menu_kb(uid))


@dp.callback_query(
    StateFilter(ConvertStates.waiting_file_action), F.data.startswith("cv:i:")
)
async def convert_image_cb(query: CallbackQuery, state: FSMContext):
    if query.data not in ("cv:i:j", "cv:i:p"):
        await query.answer()
        return
    data = await state.get_data()
    src = Path(data.get("input_file") or "")
    session = Path(data.get("session_dir") or "")
    if not src.is_file():
        await query.answer("Немає файлу", show_alert=True)
        return
    ext = "jpg" if query.data == "cv:i:j" else "png"
    out = session / (src.stem + f".{ext}")
    await query.answer("⏳ Обробляю…")
    try:
        await asyncio.to_thread(image_convert, src, out, target=ext)
        await _send_file_or_too_big(
            query.message, out, storage_user=query.from_user
        )
    except Exception as e:
        await query.message.answer(f"❌ Зображення: {e}")
    finally:
        rm_tree(session)
        await state.clear()
    uid = query.from_user.id if query.from_user else None
    await query.message.answer("Готово! ✨", reply_markup=main_menu_kb(uid))


@dp.callback_query(StateFilter(ConvertStates.waiting_file_action), F.data == "cv:d:p")
async def convert_docx_cb(query: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    src = Path(data.get("input_file") or "")
    session = Path(data.get("session_dir") or "")
    if not src.is_file() or src.suffix.lower() not in (".doc", ".docx"):
        await query.answer("Потрібен .doc або .docx", show_alert=True)
        return
    await query.answer("⏳ Конвертую…")
    try:
        out = await asyncio.to_thread(docx_to_pdf, src, session)
        await _send_file_or_too_big(
            query.message, out, storage_user=query.from_user
        )
    except Exception as e:
        await query.message.answer(f"❌ DOC/DOCX→PDF: {e}")
    finally:
        rm_tree(session)
        await state.clear()
    uid = query.from_user.id if query.from_user else None
    await query.message.answer("Готово! ✨", reply_markup=main_menu_kb(uid))


