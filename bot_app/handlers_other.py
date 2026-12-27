# -*- coding: utf-8 -*-
import asyncio
import grp
import logging
import os
import pwd
import re
import shlex
import shutil
import subprocess
from html import escape
from pathlib import Path
from urllib.parse import urlparse

from aiogram import Bot, F
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot_app.dispatcher import dp
from bot_app.keyboards import main_menu_kb
from config import LOCAL_API_FILES_DIR
from integrations.xbox import extract_xbox_page_url, xbox_download_pipeline
from telegram_api.get_file import raw_get_file
from telegram_api.local_files import candidate_real_paths

logger = logging.getLogger(__name__)
_DEBUG_FILE_TOKENS: dict[str, dict[str, str]] = {}
_SPEEDTEST_CANDIDATES = (
    "/usr/bin/speedtest-cli",
    "/usr/local/bin/speedtest-cli",
    "/usr/bin/speedtest",
    "/usr/local/bin/speedtest",
)


def _path_probe(path: str) -> tuple[bool, bool, str]:
    """(exists, permission_denied, details)."""
    p = Path(path)
    try:
        st = p.stat()
    except PermissionError:
        return False, True, "Permission denied (stat)"
    except FileNotFoundError:
        return False, False, "Not found"
    except OSError as e:
        return False, False, f"OSError: {e}"

    exists = p.exists()
    can_read = os.access(path, os.R_OK)
    can_exec = os.access(path, os.X_OK) if p.is_dir() else True
    owner = "?"
    group = "?"
    try:
        owner = pwd.getpwuid(st.st_uid).pw_name
    except KeyError:
        owner = str(st.st_uid)
    try:
        group = grp.getgrgid(st.st_gid).gr_name
    except KeyError:
        group = str(st.st_gid)
    mode = oct(st.st_mode & 0o777)
    details = f"exists={exists}, owner={owner}:{group}, mode={mode}, R={can_read}, X={can_exec}"
    return exists, False, details


def _user_in_group(user: str, group_name: str) -> bool:
    try:
        user_info = pwd.getpwnam(user)
        primary_gid = user_info.pw_gid
    except KeyError:
        return False
    try:
        target_group = grp.getgrnam(group_name)
    except KeyError:
        return False
    if primary_gid == target_group.gr_gid:
        return True
    return user in target_group.gr_mem


def register_debug_file_token(file_id: str, ftype: str = "file") -> str:
    import secrets

    token = secrets.token_hex(4)
    _DEBUG_FILE_TOKENS[token] = {"file_id": file_id, "ftype": ftype}
    return token


def debug_file_button_kb(file_id: str, ftype: str = "file") -> InlineKeyboardMarkup:
    token = register_debug_file_token(file_id, ftype)
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🔍 Діагностика файлу",
                    callback_data=f"dbg:file:{token}",
                )
            ]
        ]
    )


async def _build_debug_report(file_id: str, ftype: str, bot: Bot) -> str:
    lines = [
        f"\U0001f50d Діагностика <b>{escape(ftype)}</b>",
        f"<code>file_id: {escape(file_id)}</code>",
        "",
    ]

    try:
        who = (
            subprocess.check_output("whoami", shell=True, stderr=subprocess.STDOUT, timeout=3)
            .decode("utf-8", errors="replace")
            .strip()
        )
    except Exception:
        who = "невідомо"
    lines.append(f"\U0001f464 Процес бота: <code>{escape(who)}</code>")
    lines.append("")

    lines.append("1\ufe0f\u20e3 Прямий HTTP до 127.0.0.1:8081:")
    raw_path = await raw_get_file(file_id)
    if raw_path:
        lines.append(f"\u2705 file_path: <code>{escape(raw_path)}</code>")
    else:
        lines.append("\u274c Сервер не повернув file_path — перевір --local флаг!")
    lines.append("")

    lines.append("2\ufe0f\u20e3 aiogram bot.get_file():")
    aiogram_path = None
    try:
        info = await bot.get_file(file_id)
        aiogram_path = info.file_path
        lines.append(f"\u2705 file_path: <code>{escape(info.file_path)}</code>")
    except Exception as e:
        lines.append(f"\u274c <code>{escape(str(e))}</code>")
    lines.append("")

    lines.append("2\ufe0f\u20e3a Candidate paths та доступ:")
    candidate_paths: list[str] = []
    if raw_path:
        for p in candidate_real_paths(raw_path):
            if p not in candidate_paths:
                candidate_paths.append(p)
    if aiogram_path:
        for p in candidate_real_paths(aiogram_path):
            if p not in candidate_paths:
                candidate_paths.append(p)
    if not candidate_paths:
        lines.append("• Немає candidate paths (сервер не повернув file_path).")
    else:
        for cp in candidate_paths:
            exists, denied, details = _path_probe(cp)
            lines.append(f"• <code>{escape(cp)}</code>")
            lines.append(f"  - os.path.exists(): <b>{'True' if exists else 'False'}</b>")
            lines.append(f"  - {escape(details)}")
            if denied:
                fix_cmd = f"sudo chmod -R g+rx '{cp}'"
                lines.append(f"  - ⚠️ Permission denied. Fix: <code>{escape(fix_cmd)}</code>")
                logger.warning("Permission denied for %s. Suggested fix: %s", cp, fix_cmd)
            elif exists and not os.access(cp, os.R_OK):
                fix_cmd = f"sudo chmod -R g+r '{cp}'"
                lines.append(f"  - ⚠️ Нема читання. Fix: <code>{escape(fix_cmd)}</code>")
                logger.warning("No read access for %s. Suggested fix: %s", cp, fix_cmd)
    lines.append("")

    lines.append("2\ufe0f\u20e3b Власник каталогу локального API та групи:")
    api_root = LOCAL_API_FILES_DIR
    try:
        st = os.stat(api_root)
        owner = pwd.getpwuid(st.st_uid).pw_name
        group = grp.getgrgid(st.st_gid).gr_name
        mode = oct(st.st_mode & 0o777)
        lines.append(
            f"• <code>{escape(api_root)}</code> → owner=<code>{owner}</code>, "
            f"group=<code>{group}</code>, mode=<code>{mode}</code>"
        )
        user = pwd.getpwuid(os.stat(__file__).st_uid).pw_name
        user_in_group = _user_in_group(user, group)
        lines.append(
            f"• Користувач <code>{user}</code> у групі <code>{group}</code>: "
            f"<b>{'так' if user_in_group else 'ні'}</b>"
        )
        if not user_in_group:
            fix_cmd = f"sudo usermod -aG {group} {user}"
            lines.append(f"• Рекомендація: <code>{escape(fix_cmd)}</code>")
            logger.warning("User %s is not in group %s. Suggested fix: %s", user, group, fix_cmd)
    except Exception as e:
        lines.append(f"• Не вдалося прочитати права каталогу: <code>{escape(str(e))}</code>")
    lines.append("")

    lines.append("3\ufe0f\u20e3 Процес telegram-bot-api:")
    try:
        ps_out = (
            subprocess.check_output(
                "ps aux | grep telegram-bot-api | grep -v grep",
                shell=True,
                stderr=subprocess.STDOUT,
                timeout=5,
            )
            .decode("utf-8", errors="replace")
            .strip()
        )
        has_local = "--local" in ps_out
        flag_emoji = "\u2705" if has_local else "\u26a0\ufe0f \u041d\u0415\u041c\u0410\u0404 --local!"
        lines.append(f"{flag_emoji}\n<code>{escape(ps_out[:400])}</code>")
    except Exception as e:
        lines.append(f"\u2753 Не вдалось перевірити: <code>{escape(str(e))}</code>")
    return "\n".join(lines)


@dp.message(Command("debug_file"))
async def cmd_debug_file(message: Message, bot: Bot):
    target = message.reply_to_message
    if not target:
        await message.answer(
            "\u2139\ufe0f Використання: зроби Reply на проблемний файл і напиши /debug_file"
        )
        return

    if target.photo:
        file_id = target.photo[-1].file_id
        ftype = "photo"
    elif target.video:
        file_id = target.video.file_id
        ftype = "video"
    elif target.voice:
        file_id = target.voice.file_id
        ftype = "voice"
    elif target.audio:
        file_id = target.audio.file_id
        ftype = "audio"
    elif target.document:
        file_id = target.document.file_id
        ftype = "document"
    else:
        await message.answer("\u274c Не розпізнано тип медіа в reply-повідомленні.")
        return

    report = await _build_debug_report(file_id=file_id, ftype=ftype, bot=bot)
    await message.answer(report, parse_mode="HTML")


@dp.callback_query(F.data.startswith("dbg:file:"))
async def debug_file_callback(query: CallbackQuery, bot: Bot):
    await query.answer()
    token = query.data.split(":", 2)[2]
    data = _DEBUG_FILE_TOKENS.get(token)
    if not data:
        await query.message.answer("⚠️ Діагностичний токен застарів. Запусти /debug_file ще раз.")
        return
    report = await _build_debug_report(
        file_id=data.get("file_id", ""),
        ftype=data.get("ftype", "file"),
        bot=bot,
    )
    await query.message.answer(report, parse_mode="HTML")


@dp.message(Command("debug_perms"))
async def cmd_debug_perms(message: Message):
    await message.answer("\U0001f50d Діагностика прав/структури, зачекай...")
    try:
        cmd = (
            f"sudo ls -la '{LOCAL_API_FILES_DIR}' && "
            f"sudo ls -laR '{LOCAL_API_FILES_DIR}'"
        )
        out = await asyncio.to_thread(
            subprocess.check_output,
            cmd,
            shell=True,
            stderr=subprocess.STDOUT,
            timeout=20,
        )
        text = out.decode("utf-8", errors="replace")
    except subprocess.CalledProcessError as e:
        text = e.output.decode("utf-8", errors="replace") if e.output else str(e)
    except Exception as e:
        text = str(e)

    if len(text) > 3900:
        text = text[:3900] + "\n...(обрізано)"
    await message.answer(f"<pre>{escape(text)}</pre>", parse_mode="HTML")


@dp.message(
    lambda message: message.text
    and (
        "xbox.com" in message.text.lower()
        or "xboxplayers.com" in message.text.lower()
        or "xbox" in message.text.lower()
    )
)
async def xbox_media_downloader(message: Message):
    await message.answer("🔍 Посилання знайдено, починаю обробку...")
    logger.info(f"DEBUG: Отримано посилання Xbox: {message.text}")
    text = message.text or ""
    url = None
    if message.entities:
        for ent in message.entities:
            if ent.type == "url":
                start = ent.offset
                end = ent.offset + ent.length
                cand = text[start:end].strip().rstrip(".,;)]>")
                if cand:
                    url = cand
                    break
            elif ent.type == "text_link" and ent.url:
                url = ent.url.strip().rstrip(".,;)]>")
                break
    if not url:
        match = re.search(r"(https?://[^\s]+)", text)
        url = match.group(1).rstrip(".,;)]>") if match else None
    if url:
        host = (urlparse(url).netloc or "").lower()
        if not ("xbox.com" in host or "xboxplayers.com" in host):
            url = None
    if not url:
        # fallback для старих форматів/обфускації в тексті
        cand = extract_xbox_page_url(text)
        if cand:
            host = (urlparse(cand).netloc or "").lower()
            if "xbox.com" in host or "xboxplayers.com" in host:
                url = cand
    if not url:
        logger.info(f"DEBUG: Текст повідомлення: {message.text}")
        await message.answer(
            f"❌ Я бачу текст: {text}, але не можу знайти там лінк.",
            reply_markup=main_menu_kb(),
        )
        return
    status_msg = await message.answer("\u23f3 Завантажую з Xbox\u2026")
    try:
        path = await asyncio.to_thread(xbox_download_pipeline, url)
        await message.answer(f"\u2705 Збережено:\n{path}", reply_markup=main_menu_kb())
    except Exception as e:
        await message.answer(f"\u274c {e}", reply_markup=main_menu_kb())
    finally:
        try:
            await status_msg.delete()
        except Exception:
            pass


@dp.message(F.text.startswith("/cmd"))
async def terminal_handler(message: Message):
    command = message.text.strip()[5:].strip()

    if not command:
        await message.answer(
            "\u26a0\ufe0f Введіть команду після /cmd\nПриклад: <code>/cmd ls -la</code>",
            parse_mode="HTML",
        )
        return

    await run_shell_and_reply(message, command, main_menu_kb())


async def run_shell_and_reply(message: Message, command: str, reply_markup) -> None:
    print(f"[CMD] Виконую: {command}")
    
    run_command = command
    if re.match(r"^\s*speedtest(\s|$)", run_command):
        speedtest_bin = next(
            (p for p in _SPEEDTEST_CANDIDATES if os.path.isfile(p) and os.access(p, os.X_OK)),
            None,
        )
        if not speedtest_bin:
            speedtest_bin = shutil.which("speedtest-cli") or shutil.which("speedtest")
        if speedtest_bin:
            run_command = re.sub(
                r"^\s*speedtest\b",
                shlex.quote(speedtest_bin),
                run_command,
                count=1,
            )
            
    env = os.environ.copy()
    try:
        proc = await asyncio.create_subprocess_shell(
            run_command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=env,
            cwd=str(Path.home())
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=120)
        result = stdout.decode("utf-8", errors="replace") if stdout else ""
    except asyncio.TimeoutError:
        try:
            proc.kill()
        except Exception:
            pass
        result = "Помилка: Timeout (120s)"
    except Exception as e:
        result = f"Помилка: {e}"

    if not result or not result.strip():
        await message.answer(
            "\u2705 Виконано (без виводу).", reply_markup=reply_markup
        )
        return
    if len(result) > 4000:
        result = result[:4000] + "\n\u2026(обрізано)"
    await message.answer(
        f"<code>{escape(result)}</code>",
        parse_mode="HTML",
        reply_markup=reply_markup,
    )
