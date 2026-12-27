# -*- coding: utf-8 -*-
import asyncio
import os
import shutil
import subprocess
from pathlib import Path

from aiogram import F
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot_app.auth import is_admin, is_admin_cq
from bot_app.dispatcher import dp
from bot_app.keyboards import main_menu_kb
from config import CONVERT_TEMP_DIR, DATA_DIR, NEXTCLOUD_TG_SAVE_DIR, TORRENT_DESTINATIONS
_SAFE_ROOT = Path(__file__).resolve().parents[1]
_FORBIDDEN_EXTENSIONS = frozenset({".json", ".txt", ".pdf", ".docx"})
_FORBIDDEN_PREFIXES = tuple(
    sorted(
        {
            Path(DATA_DIR).resolve(),
            Path(NEXTCLOUD_TG_SAVE_DIR).resolve(),
            *(Path(path).resolve() for path in TORRENT_DESTINATIONS.values()),
        },
        key=lambda p: len(str(p)),
    )
)


def _is_protected(path: Path) -> bool:
    rp = path.resolve()
    if rp.suffix.lower() in _FORBIDDEN_EXTENSIONS:
        return True
    for prefix in _FORBIDDEN_PREFIXES:
        if rp == prefix or prefix in rp.parents:
            return True
    return False


def _parse_hsize_to_mb(hsize: str) -> float:
    token = (hsize or "0").strip().upper().replace("I", "").replace(",", ".")
    if not token:
        return 0.0
    try:
        if token.endswith("K"):
            return float(token[:-1]) / 1024.0
        if token.endswith("M"):
            return float(token[:-1])
        if token.endswith("G"):
            return float(token[:-1]) * 1024.0
        if token.endswith("T"):
            return float(token[:-1]) * 1024.0 * 1024.0
        return float(token) / (1024.0 * 1024.0)
    except ValueError:
        return 0.0


def _du_sh_mb(path: Path) -> float:
    if not path.exists():
        return 0.0
    try:
        out = subprocess.check_output(
            ["du", "-sh", str(path)],
            stderr=subprocess.STDOUT,
            timeout=20,
        ).decode("utf-8", errors="replace")
    except Exception:
        # Деякі системні каталоги можуть бути недоступні без додаткових прав.
        # У такому разі пропускаємо шлях, щоб сценарій не падав.
        return 0.0
    first = out.strip().split(maxsplit=1)[0] if out.strip() else "0"
    return max(_parse_hsize_to_mb(first), 0.0)


def _estimate_garbage_mb() -> int:
    total = 0.0
    total += _du_sh_mb(Path("/var/cache/apt"))
    total += _du_sh_mb(Path("/tmp"))
    total += _du_sh_mb(Path(CONVERT_TEMP_DIR))
    total += _du_sh_mb(Path.home() / "hata_bot" / "downloads")

    for pycache_dir in _SAFE_ROOT.rglob("__pycache__"):
        if _is_protected(pycache_dir):
            continue
        total += _du_sh_mb(pycache_dir)
    return max(int(round(total)), 0)


def _delete_tmp_contents() -> bool:
    tmp_root = Path("/tmp")
    if not tmp_root.exists():
        return True

    ok = True
    for entry in tmp_root.iterdir():
        if _is_protected(entry):
            continue
        try:
            if entry.is_dir():
                shutil.rmtree(entry)
            else:
                entry.unlink()
        except Exception:
            ok = False
    return ok


def _delete_bot_temp_dirs() -> bool:
    roots = [Path(CONVERT_TEMP_DIR), Path.home() / "hata_bot" / "downloads"]
    ok = True
    for root in roots:
        if not root.exists():
            continue
        try:
            shutil.rmtree(root, ignore_errors=True)
            root.mkdir(parents=True, exist_ok=True)
        except Exception:
            ok = False
    return ok


def _delete_pycache_dirs() -> bool:
    ok = True
    for pycache_dir in _SAFE_ROOT.rglob("__pycache__"):
        if _is_protected(pycache_dir):
            continue
        try:
            shutil.rmtree(pycache_dir)
        except Exception:
            ok = False
    return ok


def _run_cleaning() -> tuple[int, bool, bool, bool, bool]:
    estimated_mb = _estimate_garbage_mb()

    try:
        subprocess.check_output(
            ["sudo", "apt-get", "clean"],
            stderr=subprocess.STDOUT,
            timeout=180,
        )
        apt_ok = True
    except Exception:
        apt_ok = False

    tmp_ok = _delete_tmp_contents()
    bot_tmp_ok = _delete_bot_temp_dirs()
    pycache_ok = _delete_pycache_dirs()
    return estimated_mb, apt_ok, tmp_ok, bot_tmp_ok, pycache_ok


def _cleaning_confirm_kb(estimated_mb: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="\U0001f477 Викликати клінінг",
                    callback_data=f"cl:go:{estimated_mb}",
                )
            ],
            [InlineKeyboardButton(text="\u274c Скасувати", callback_data="cl:cancel")],
        ]
    )


@dp.message(Command("cleaning"))
async def cleaning_entry(message: Message):
    if not is_admin(message):
        await message.answer(
            "\u26d4 Доступ лише для адміністратора.", reply_markup=main_menu_kb()
        )
        return

    estimated_mb = await asyncio.to_thread(_estimate_garbage_mb)
    await message.answer(
        (
            "Статус: У системі знайдено "
            f"{estimated_mb} МБ сміття. Викликати бригаду?"
        ),
        reply_markup=_cleaning_confirm_kb(estimated_mb),
    )


@dp.callback_query(F.data == "adm:clean")
async def cleaning_from_admin_menu(query: CallbackQuery):
    if not is_admin_cq(query):
        await query.answer("Немає доступу", show_alert=True)
        return
    await query.answer()
    estimated_mb = await asyncio.to_thread(_estimate_garbage_mb)
    await query.message.answer(
        (
            "Статус: У системі знайдено "
            f"{estimated_mb} МБ сміття. Викликати бригаду?"
        ),
        reply_markup=_cleaning_confirm_kb(estimated_mb),
    )


@dp.callback_query(F.data.startswith("cl:"))
async def cleaning_callback(query: CallbackQuery):
    if not is_admin_cq(query):
        await query.answer("Немає доступу", show_alert=True)
        return

    parts = query.data.split(":")
    action = parts[1] if len(parts) > 1 else ""
    await query.answer()

    if action == "cancel":
        try:
            await query.message.edit_reply_markup(reply_markup=None)
        except Exception:
            pass
        await query.message.answer("Клінінг скасовано.", reply_markup=main_menu_kb())
        return

    if action != "go":
        return

    estimated_mb = 0
    if len(parts) > 2:
        try:
            estimated_mb = max(int(parts[2]), 0)
        except ValueError:
            estimated_mb = 0

    await query.message.answer("\U0001f9f9 Бригада в дорозі. Виконую очищення…")
    cleaned_mb, apt_ok, tmp_ok, bot_tmp_ok, pycache_ok = await asyncio.to_thread(_run_cleaning)
    reported_mb = max(estimated_mb, cleaned_mb)

    report = (
        "\U0001f9f9 Звіт від клінінг компанії:\n"
        "━━━━━━━━━━━━━━━\n"
        f"\U0001f5d1 Винесено сміття: {reported_mb} МБ\n"
        f"{'✅' if apt_ok else '⚠️'} Кеш системи: {'Очищено' if apt_ok else 'Частково'}\n"
        f"{'✅' if tmp_ok else '⚠️'} Тимчасові файли: {'Видалено' if tmp_ok else 'Частково'}\n"
        f"{'✅' if bot_tmp_ok else '⚠️'} temp_arch/downloads: {'Очищено' if bot_tmp_ok else 'Частково'}\n"
        f"{'✅' if pycache_ok else '⚠️'} Python кеш: {'Прибрано' if pycache_ok else 'Частково'}\n"
        "\U0001f6e1 Ваші дані та хмара не зачеплені."
    )
    await query.message.answer(report, reply_markup=main_menu_kb())
