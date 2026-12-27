# -*- coding: utf-8 -*-
import asyncio
import shutil
import sys

from aiogram import F
from aiogram.filters import Command
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot_app.auth import is_admin
from bot_app.dispatcher import dp
from bot_app.keyboards import admin_panel_kb, main_menu_kb, torrents_menu_kb
from integrations.qbittorrent import (
    emoji_status,
    format_speed_bps,
    is_active_download,
    progress_bar_10,
    qbc,
    qm_register_action,
)
from system import alarm_state
from system.metrics import build_system_status_text
from system.power_wifi_monitor import get_power_network_status_line

_DOWNLOAD = "\U0001f4e5"


@dp.message(Command("start"))
async def cmd_start(message: Message):
    # Глобальний alarm_chat_id — лише для адміна (погода, нагадування з його файлу, watchdog).
    # Інакше /start другого користувача перезаписував файл його chat_id і чужі нагадування летіли йому.
    if is_admin(message):
        async with alarm_state.state_lock:
            alarm_state.alarm_chat_id = message.chat.id
            alarm_state.save_alarm_chat_id(message.chat.id)
    first_name = message.from_user.first_name if message.from_user else "друже"
    await message.answer(
        f"{first_name}, хата-сервер на зв'язку! \U0001f3d8\nОбери пункт меню знизу.",
        reply_markup=main_menu_kb(message.from_user.id if message.from_user else None),
    )


async def send_system_status(
    message: Message, *, menu_user_id: int | None = None
):
    uid = menu_user_id
    if uid is None:
        uid = message.from_user.id if message.from_user else None
    try:
        power_line = await get_power_network_status_line()
        text = await asyncio.to_thread(build_system_status_text, power_line)
    except Exception as e:
        await message.answer(
            f"\u274c Не вдалося зчитати статус: {e}",
            reply_markup=main_menu_kb(uid),
        )
        return
    await message.answer(
        str(text).strip() or "Технічний статус недоступний.",
        reply_markup=main_menu_kb(uid),
    )


async def send_downloads_report(
    message: Message, *, menu_user_id: int | None = None
):
    uid = menu_user_id
    if uid is None:
        uid = message.from_user.id if message.from_user else None
    try:
        torrents = await asyncio.to_thread(qbc.torrents_info)
    except Exception as e:
        await message.answer(f"\u274c qBittorrent: {e}", reply_markup=main_menu_kb(uid))
        return
    active = sorted(
        [t for t in torrents if is_active_download(t)],
        key=lambda x: (getattr(x, "name", "") or "").lower(),
    )
    if not active:
        await message.answer(
            "\U0001f4e5 Активних завантажень немає.", reply_markup=main_menu_kb(uid)
        )
        return
    chunks = ["\U0001f4e5 Завантаження\n"]
    for t in active:
        name = (getattr(t, "name", None) or "\u2014")[:200]
        progress01 = float(getattr(t, "progress", 0) or 0)
        pct = progress01 * 100.0
        dlspeed = float(getattr(t, "dlspeed", 0) or 0)
        em = emoji_status(getattr(t, "state", ""), progress01)
        spd = format_speed_bps(dlspeed) if em == _DOWNLOAD else "\u2014"
        chunks.append(f"{em} {name} | {pct:.1f}% | {spd}")
        chunks.append(f"[{progress_bar_10(pct)}]")
        chunks.append("")
    await message.answer("\n".join(chunks).strip(), reply_markup=main_menu_kb(uid))


async def send_torrent_management(
    message: Message, *, menu_user_id: int | None = None
):
    uid = menu_user_id
    if uid is None:
        uid = message.from_user.id if message.from_user else None
    try:
        torrents = await asyncio.to_thread(qbc.torrents_info)
    except Exception as e:
        await message.answer(f"\u274c qBittorrent: {e}", reply_markup=main_menu_kb(uid))
        return
    if not torrents:
        await message.answer(
            "\U0001f4ed Торрентів у списку немає.", reply_markup=main_menu_kb(uid)
        )
        return
    await message.answer(
        "\U0001f4c2 Список торрентів (керування)", reply_markup=main_menu_kb(uid)
    )
    for t in sorted(torrents, key=lambda x: (getattr(x, "name", "") or "").lower()):
        thash = getattr(t, "hash", None)
        if not thash:
            continue
        name = (getattr(t, "name", None) or "\u2014")[:300]
        progress01 = float(getattr(t, "progress", 0) or 0)
        pct = progress01 * 100.0
        dlspeed = float(getattr(t, "dlspeed", 0) or 0)
        em = emoji_status(getattr(t, "state", ""), progress01)
        spd_line = (
            f"Швидкість: {format_speed_bps(dlspeed)}"
            if em == _DOWNLOAD
            else "Швидкість: \u2014"
        )
        tok_p = await qm_register_action("pause", thash)
        tok_s = await qm_register_action("start", thash)
        tok_d = await qm_register_action("delete", thash)
        markup = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(text="\u23f8", callback_data=f"qm:p:{tok_p}"),
                    InlineKeyboardButton(
                        text="\u25b6\ufe0f", callback_data=f"qm:s:{tok_s}"
                    ),
                    InlineKeyboardButton(
                        text="\U0001f5d1\ufe0f", callback_data=f"qm:d:{tok_d}"
                    ),
                ]
            ]
        )
        try:
            await message.answer(
                f"{em} {name}\nПрогрес: [{progress_bar_10(pct)}] {pct:.1f}%\n{spd_line}",
                reply_markup=markup,
            )
        except Exception as e:
            await message.answer(
                f"\u274c Не вдалося надіслати картку: {e}",
                reply_markup=main_menu_kb(uid),
            )


@dp.message(Command("status"))
async def cmd_status(message: Message):
    uid = message.from_user.id if message.from_user else None
    if not is_admin(message):
        await message.answer(
            "\u26d4 Доступ лише для адміністратора.", reply_markup=main_menu_kb(uid)
        )
        return
    await send_system_status(message)


@dp.message(Command("downloads"))
async def cmd_downloads(message: Message):
    await send_downloads_report(message)


@dp.message(Command("torrents"))
@dp.message(F.text == "\U0001f4e5 Torrents")
async def cmd_torrents(message: Message):
    await message.answer(
        "\U0001f4ed <b>Torrents</b>\nОбери дію:",
        parse_mode="HTML",
        reply_markup=torrents_menu_kb(),
    )


@dp.message(Command("apps"))
@dp.message(F.text == "\U0001f6e0 Адмін")
async def cmd_apps(message: Message):
    uid = message.from_user.id if message.from_user else None
    if not is_admin(message):
        await message.answer(
            "\u26d4 Доступ лише для адміністратора.", reply_markup=main_menu_kb(uid)
        )
        return
    await message.answer(
        "🛠 <b>Панель адміністратора</b>\nОбери дію:",
        parse_mode="HTML",
        reply_markup=admin_panel_kb(),
    )


@dp.message(Command("update_tools"))
async def cmd_update_tools(message: Message):
    """Оновлення yt-dlp у поточному venv; перевірка ffmpeg."""
    uid = message.from_user.id if message.from_user else None
    if not is_admin(message):
        await message.answer(
            "\u26d4 Доступ лише для адміністратора.", reply_markup=main_menu_kb(uid)
        )
        return
    await message.answer("⏳ Виконую `pip install --upgrade yt-dlp` та перевіряю ffmpeg…")
    try:
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "pip",
            "install",
            "--upgrade",
            "yt-dlp",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        out_b, _ = await asyncio.wait_for(proc.communicate(), timeout=300)
        pip_out = (out_b or b"").decode("utf-8", errors="replace").strip()
        pip_tail = pip_out[-3500:] if len(pip_out) > 3500 else pip_out
        pip_ok = proc.returncode == 0
    except asyncio.TimeoutError:
        await message.answer(
            "❌ Таймаут pip (>300 с). Перевір мережу та спробуй ще раз.",
            reply_markup=main_menu_kb(uid),
        )
        return
    except Exception as e:
        await message.answer(
            f"❌ Помилка запуску pip: {e}",
            reply_markup=main_menu_kb(uid),
        )
        return

    ff = shutil.which("ffmpeg")
    ff_line = f"ffmpeg: `{ff}`" if ff else "ffmpeg: **не знайдено в PATH** (потрібен для yt-dlp)."
    status = "✅ pip завершився успішно." if pip_ok else f"⚠️ pip завершився з кодом {proc.returncode}."
    report = (
        f"{status}\n\n{ff_line}\n\n```\n{pip_tail or '—'}\n```"
    )
    if len(report) > 4090:
        report = report[:4080] + "…"
    await message.answer(report, reply_markup=main_menu_kb(uid))
