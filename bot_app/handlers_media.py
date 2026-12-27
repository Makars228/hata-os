# -*- coding: utf-8 -*-
import asyncio
import tempfile
import os
import shutil
import time
import traceback
import uuid
import zipfile
from datetime import datetime
from html import escape
from pathlib import Path

from aiogram import Bot, F
from aiogram.filters import Command, StateFilter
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
from bot_app.handlers_files import copy_from_resolved_tg_path
from bot_app.handlers_convert import ConvertStates
from bot_app.handlers_journals import JournalStates
from bot_app.handlers_other import debug_file_button_kb
from bot_app.keyboards import main_menu_kb
from config import (
    LOCAL_API_FILES_DIR,
    NEXTCLOUD_TG_TEMP_ARCH_USER2,
    NEXTCLOUD_TG_TEMP_ARCH_ADMIN,
)
from integrations.qbittorrent import get_pending_lock, get_pending_torrents
from storage.nextcloud import (
    StorageProfile,
    profile_from_label,
    resolve_storage_profile,
    save_media_to_nextcloud,
)
from telegram_api.local_files import (
    get_file_path_fixing_api_bug,
)

_ARCHIVER_BTN = "📦 Архіватор"
_MEDIA_TEMP_DIR = Path(__file__).resolve().parents[1] / "temp"


class ArchiverStates(StatesGroup):
    collecting = State()
    waiting_zip_save_decision = State()


def _archiver_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="📦 Завершити та упакувати", callback_data="arch:finish")],
            [InlineKeyboardButton(text="❌ Скасувати", callback_data="arch:cancel")],
        ]
    )


def _archiver_save_zip_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="💾 Зберегти ZIP у Nextcloud", callback_data="arch:save")],
            [InlineKeyboardButton(text="🗑 Не зберігати", callback_data="arch:skip")],
        ]
    )


def _temp_arch_dir(profile: StorageProfile) -> Path:
    if profile.label == "User2":
        return Path(NEXTCLOUD_TG_TEMP_ARCH_USER2)
    return Path(NEXTCLOUD_TG_TEMP_ARCH_ADMIN)


def _prepare_archiver_dir(profile: StorageProfile) -> Path:
    temp_dir = _temp_arch_dir(profile)
    if temp_dir.exists():
        shutil.rmtree(temp_dir, ignore_errors=True)
    temp_dir.mkdir(parents=True, exist_ok=True)
    return temp_dir


def _cleanup_archiver_dir(profile_label: str) -> None:
    temp_dir = (
        Path(NEXTCLOUD_TG_TEMP_ARCH_USER2)
        if profile_label == "User2"
        else Path(NEXTCLOUD_TG_TEMP_ARCH_ADMIN)
    )
    shutil.rmtree(temp_dir, ignore_errors=True)


@dp.message(Command("archiver"))
@dp.message(F.text == _ARCHIVER_BTN)
async def archiver_entry(message: Message, state: FSMContext):
    await message.answer(
        "📦 Архіватор тимчасово вимкнено.",
        reply_markup=main_menu_kb(),
    )


@dp.callback_query(StateFilter(ArchiverStates.collecting), F.data == "arch:cancel")
@dp.callback_query(StateFilter(ArchiverStates.waiting_zip_save_decision), F.data == "arch:cancel")
async def archiver_cancel(query: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    profile_label = data.get("arch_profile") or "Admin"
    await asyncio.to_thread(_cleanup_archiver_dir, profile_label)
    await state.clear()
    await query.answer("Скасовано")
    await query.message.answer("Архіватор вимкнено.", reply_markup=main_menu_kb())


@dp.callback_query(StateFilter(ArchiverStates.collecting), F.data == "arch:finish")
async def archiver_finish(query: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    temp_dir = Path(data.get("arch_temp_dir") or "")
    paths = [Path(p) for p in data.get("arch_files") or []]
    if not temp_dir.exists() or not paths:
        await query.answer("Немає файлів", show_alert=True)
        return
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    zip_path = temp_dir.parent / f"archive_{ts}.zip"
    try:
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for p in paths:
                if p.is_file():
                    zf.write(p, arcname=p.name)
        await query.message.answer_document(FSInputFile(zip_path))
        await state.set_state(ArchiverStates.waiting_zip_save_decision)
        await state.update_data(arch_zip_path=str(zip_path))
        await query.message.answer(
            "ZIP готовий. Зберегти його в Nextcloud?",
            reply_markup=_archiver_save_zip_kb(),
        )
    except Exception as e:
        await query.message.answer(f"❌ Помилка пакування: {e}")
        profile_label = data.get("arch_profile") or "Admin"
        await asyncio.to_thread(_cleanup_archiver_dir, profile_label)
        await state.clear()
    finally:
        await query.answer()


@dp.callback_query(StateFilter(ArchiverStates.waiting_zip_save_decision), F.data == "arch:skip")
async def archiver_skip_save(query: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    profile_label = data.get("arch_profile") or "Admin"
    await asyncio.to_thread(_cleanup_archiver_dir, profile_label)
    zip_path = data.get("arch_zip_path")
    if zip_path:
        try:
            Path(zip_path).unlink(missing_ok=True)
        except OSError:
            pass
    await state.clear()
    await query.answer()
    await query.message.answer("Готово. Тимчасову папку очищено.", reply_markup=main_menu_kb())


@dp.callback_query(StateFilter(ArchiverStates.waiting_zip_save_decision), F.data == "arch:save")
async def archiver_save_zip(query: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    profile_label = data.get("arch_profile") or "Admin"
    profile = profile_from_label(profile_label)
    zip_path = Path(data.get("arch_zip_path") or "")
    if not zip_path.is_file():
        await query.answer("ZIP не знайдено", show_alert=True)
        return
    ok = await save_media_to_nextcloud(str(zip_path), zip_path.name, profile)
    await asyncio.to_thread(_cleanup_archiver_dir, profile_label)
    try:
        zip_path.unlink(missing_ok=True)
    except OSError:
        pass
    await state.clear()
    await query.answer()
    if ok:
        await query.message.answer("✅ ZIP збережено в Nextcloud.", reply_markup=main_menu_kb())
    else:
        await query.message.answer("❌ Не вдалося зберегти ZIP у Nextcloud.", reply_markup=main_menu_kb())


@dp.message(
    F.document,
    ~StateFilter(ConvertStates.waiting_for_convert),
    ~StateFilter(ConvertStates.waiting_url_choice),
    ~StateFilter(ConvertStates.waiting_video_quality),
    ~StateFilter(JournalStates.waiting_for_entry),
    ~StateFilter(JournalStates.waiting_for_description),
    ~StateFilter(ArchiverStates.collecting),
)
async def media_document_handler(message: Message, bot: Bot, state: FSMContext):
    await handle_document_message(message, bot, state)


@dp.message(
    F.photo | F.video | F.audio | F.voice,
    ~StateFilter(ConvertStates.waiting_for_convert),
    ~StateFilter(ConvertStates.waiting_url_choice),
    ~StateFilter(ConvertStates.waiting_video_quality),
    ~StateFilter(JournalStates.waiting_for_entry),
    ~StateFilter(JournalStates.waiting_for_description),
    ~StateFilter(ArchiverStates.collecting),
)
async def media_generic_handler(message: Message, bot: Bot):
    await handle_media(message, bot)


@dp.message(
    StateFilter(ArchiverStates.collecting),
    F.document | F.photo | F.video | F.audio | F.voice,
)
async def archiver_collect_media(message: Message, bot: Bot, state: FSMContext):
    data = await state.get_data()
    profile_label = data.get("arch_profile") or "Admin"
    temp_dir = Path(data.get("arch_temp_dir") or "")
    if not temp_dir.exists():
        await message.answer("❌ Тимчасова папка недоступна. Запусти Архіватор знову.")
        await state.clear()
        return

    stored_files: list[str] = list(data.get("arch_files") or [])
    idx = len(stored_files) + 1

    file_id = ""
    file_size = 0
    original_name = f"file_{idx}.bin"
    if message.document:
        file_id = message.document.file_id
        file_size = message.document.file_size or 0
        original_name = message.document.file_name or original_name
    elif message.photo:
        file_id = message.photo[-1].file_id
        file_size = message.photo[-1].file_size or 0
        original_name = f"photo_{int(time.time())}_{idx}.jpg"
    elif message.video:
        file_id = message.video.file_id
        file_size = message.video.file_size or 0
        original_name = message.video.file_name or f"video_{int(time.time())}_{idx}.mp4"
    elif message.audio:
        file_id = message.audio.file_id
        file_size = message.audio.file_size or 0
        original_name = message.audio.file_name or f"audio_{int(time.time())}_{idx}.mp3"
    elif message.voice:
        file_id = message.voice.file_id
        file_size = message.voice.file_size or 0
        original_name = f"voice_{int(time.time())}_{idx}.ogg"

    found_path = await get_file_path_fixing_api_bug(file_id)
    if found_path:
        print(f"DEBUG: Opening file by direct path: {found_path}")
    if not found_path:
        await message.answer(
            "❌ Не вдалося знайти файл на диску.",
            reply_markup=debug_file_button_kb(file_id, "media"),
        )
        return

    safe_name = os.path.basename(original_name).replace("/", "_")
    target_path = temp_dir / f"{idx:03d}_{safe_name}"
    ok, err = await copy_from_resolved_tg_path(found_path, str(target_path))
    if not ok:
        await message.answer(f"❌ Помилка копіювання: {err}")
        return

    stored_files.append(str(target_path))
    await state.update_data(arch_files=stored_files, arch_profile=profile_label)
    await message.answer(
        f"✅ Додано в архіватор: `{target_path.name}` ({len(stored_files)} шт.)",
        reply_markup=_archiver_kb(),
    )


async def handle_document_message(message: Message, bot: Bot, state: FSMContext | None = None):
    doc = message.document

    if doc.file_name and doc.file_name.lower().endswith(".torrent"):
        if state is not None:
            await state.clear()
        print(f"[TORRENT] Отримано: {doc.file_name}")
        job_id = uuid.uuid4().hex[:12]

        try:
            found_path = await get_file_path_fixing_api_bug(doc.file_id)
            if not found_path:
                await message.answer(
                    "\u274c .torrent файл не знайдено на диску.",
                    reply_markup=main_menu_kb(),
                )
                await message.answer(
                    "Можеш одразу запустити діагностику:",
                    reply_markup=debug_file_button_kb(doc.file_id, "torrent"),
                )
                return
            print(f"[TORRENT] Файл знайдено за шляхом: {found_path}")

            pending_lock = get_pending_lock()
            pending = get_pending_torrents()
            async with pending_lock:
                pending[job_id] = found_path

            await message.answer(
                f"\U0001f4e6 Торрент `{doc.file_name}` підхоплено! Обери категорію:",
                reply_markup=InlineKeyboardMarkup(
                    inline_keyboard=[
                        [
                            InlineKeyboardButton(
                                text="\U0001f3ac Фільми",
                                callback_data=f"qb:movies:{job_id}",
                            )
                        ],
                        [
                            InlineKeyboardButton(
                                text="\U0001f4fa Серіали",
                                callback_data=f"qb:shows:{job_id}",
                            )
                        ],
                        [
                            InlineKeyboardButton(
                                text="\U0001f5d1\ufe0f Мусор",
                                callback_data=f"qb:trash:{job_id}",
                            )
                        ],
                        [
                            InlineKeyboardButton(
                                text="\U0001f4bf Програми",
                                callback_data=f"qb:apps:{job_id}",
                            )
                        ],
                    ]
                ),
            )
        except Exception as e:
            print(f"[ERROR] Torrent handle error: {e}")
            await message.answer("\u274c Помилка обробки торрента")
        return

    await handle_media(message, bot)


async def handle_media(msg: Message, bot: Bot):
    tmp_copy_path: str | None = None
    try:
        if msg.photo:
            file_id = msg.photo[-1].file_id
            file_size = msg.photo[-1].file_size
            orig_name = f"photo_{int(time.time())}.jpg"

        elif msg.video:
            file_id = msg.video.file_id
            file_size = msg.video.file_size
            orig_name = msg.video.file_name or f"video_{int(time.time())}.mp4"

        elif msg.audio:
            file_id = msg.audio.file_id
            file_size = msg.audio.file_size
            orig_name = msg.audio.file_name or f"audio_{int(time.time())}.mp3"

        elif msg.voice:
            file_id = msg.voice.file_id
            file_size = msg.voice.file_size
            orig_name = f"voice_{int(time.time())}.ogg"

        elif msg.document:
            file_id = msg.document.file_id
            file_size = msg.document.file_size
            orig_name = msg.document.file_name or f"doc_{int(time.time())}"

        else:
            return

        mb_str = f"{(file_size or 0) / (1024 * 1024):.1f} МБ"
        print(f"[MEDIA] Запит: {orig_name} ({mb_str})")

        found_path = await get_file_path_fixing_api_bug(file_id)
        if found_path:
            print(f"DEBUG: Opening file by direct path: {found_path}")

        if found_path:
            print(f"[MEDIA] Обрано шлях для Nextcloud: {found_path} (exists={os.path.exists(found_path)})")
            try:
                os.makedirs(_MEDIA_TEMP_DIR, exist_ok=True)
                os.chmod(_MEDIA_TEMP_DIR, 0o777)
                if not os.access(_MEDIA_TEMP_DIR, os.W_OK):
                    raise PermissionError(f"No write access to temp dir: {_MEDIA_TEMP_DIR}")
                suffix = Path(orig_name).suffix or Path(found_path).suffix or ".bin"
                with tempfile.NamedTemporaryFile(
                    prefix="tg_nc_",
                    suffix=suffix,
                    dir=str(_MEDIA_TEMP_DIR),
                    delete=False,
                ) as tmp:
                    tmp_copy_path = tmp.name
                print(f"[MEDIA] Створено тимчасовий файл: {tmp_copy_path}")
                ok_tmp, err_tmp = await copy_from_resolved_tg_path(found_path, tmp_copy_path)
                if not ok_tmp:
                    print(f"[MEDIA] Помилка підготовки тимчасового файлу: {err_tmp}")
                    await msg.answer("\u274c Помилка підготовки тимчасового файлу перед завантаженням.")
                    return
                print(
                    "[MEDIA] Тимчасовий файл готовий: "
                    f"{tmp_copy_path} (exists={os.path.exists(tmp_copy_path)})"
                )
            except Exception as tmp_exc:
                print(f"DEBUG: {tmp_exc}")
                print(f"[MEDIA] Не вдалося створити тимчасовий файл: {tmp_exc!r}")
                print(f"[MEDIA] Traceback:\n{traceback.format_exc()}")
                await msg.answer("\u274c Не вдалося створити тимчасовий файл для Nextcloud.")
                return
            profile = resolve_storage_profile(msg.from_user)
            success = await save_media_to_nextcloud(tmp_copy_path, orig_name, profile)
            if success:
                await msg.answer(f"\u2705 `{orig_name}` збережено в Nextcloud.")
            else:
                await msg.answer("\u274c Помилка копіювання в Nextcloud.")
        else:
            hint = (
                "\n\n\U0001f4a1 Якщо це постійна проблема — перевір що локальний "
                "Telegram API Server запущений з прапорцем <code>--local</code>.\n"
                "Команда: <code>ps aux | grep telegram-bot-api</code>"
            )
            await msg.answer(
                f"\u274c Файл <code>{escape(orig_name)}</code> не знайдено на диску.{hint}",
                parse_mode="HTML",
                reply_markup=debug_file_button_kb(file_id, "media"),
            )

    except Exception as e:
        print(f"[ERROR] handle_media: {e}")
        await msg.answer(
            f"\u274c Внутрішня помилка: {escape(str(e))}", parse_mode="HTML"
        )
    finally:
        if tmp_copy_path:
            try:
                os.unlink(tmp_copy_path)
                print(f"[MEDIA] Тимчасовий файл видалено: {tmp_copy_path}")
            except FileNotFoundError:
                print(f"[MEDIA] Тимчасовий файл уже відсутній: {tmp_copy_path}")
            except Exception as cleanup_exc:
                print(
                    "[MEDIA] Не вдалося видалити тимчасовий файл "
                    f"{tmp_copy_path}: {cleanup_exc!r}"
                )
