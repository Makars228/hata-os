# -*- coding: utf-8 -*-
import asyncio

import requests
from aiogram import Bot

from config import LOCAL_TELEGRAM_BOT_API_BASE, TOKEN, USE_LOCAL_TELEGRAM_BOT_API


async def raw_get_file(file_id: str) -> str | None:
    url = f"{LOCAL_TELEGRAM_BOT_API_BASE}/bot{TOKEN}/getFile"
    try:
        resp = await asyncio.to_thread(
            requests.get, url, params={"file_id": file_id}, timeout=15
        )
        data = resp.json()
        print(f"[RAW_GET_FILE] Відповідь сервера: {data}")
        if data.get("ok"):
            return data["result"]["file_path"]
        print(f"[RAW_GET_FILE] Сервер: {data.get('description')}")
        return None
    except Exception as e:
        print(f"[RAW_GET_FILE] Виняток: {e}")
        return None


async def get_file_with_retry(bot: Bot, file_id: str, file_size: int | None):
    mb = (file_size or 0) / (1024 * 1024)

    if mb < 5:
        pre_pause, retry_waits = 0, [2, 4, 8]
    elif mb < 50:
        pre_pause, retry_waits = 3, [5, 10, 20]
    else:
        pre_pause, retry_waits = 10, [15, 30, 60, 120]

    if pre_pause:
        print(f"[GET_FILE] Файл {mb:.1f} МБ — пауза {pre_pause}с...")
        await asyncio.sleep(pre_pause)

    last_exc: Exception | None = None

    for attempt, wait in enumerate([0] + retry_waits, start=1):
        if wait:
            print(f"[GET_FILE] Спроба {attempt}/{len(retry_waits)+1} — чекаю {wait}с...")
            await asyncio.sleep(wait)

        if USE_LOCAL_TELEGRAM_BOT_API:
            raw_path = await raw_get_file(file_id)
            if raw_path:
                from aiogram.types import File as TgFile

                fake_file = TgFile(
                    file_id=file_id,
                    file_unique_id="",
                    file_size=file_size or 0,
                    file_path=raw_path,
                )
                print(f"[GET_FILE] Локальний getFile OK: {raw_path}")
                return fake_file

        try:
            info = await bot.get_file(file_id)
            print(f"[GET_FILE] aiogram OK: {info.file_path}")
            return info
        except Exception as e:
            last_exc = e
            print(f"[GET_FILE] aiogram спроба {attempt}: {e}")

        raw_path = await raw_get_file(file_id)
        if raw_path:
            from aiogram.types import File as TgFile

            fake_file = TgFile(
                file_id=file_id,
                file_unique_id="",
                file_size=file_size or 0,
                file_path=raw_path,
            )
            print(f"[GET_FILE] HTTP fallback OK: {raw_path}")
            return fake_file

    hint = (
        "\n\nПеревір: (1) TELEGRAM_LOCAL=1 у контейнері API; "
        "(2) USE_LOCAL_TELEGRAM_BOT_API=1 і create_telegram_bot() у боті; "
        "(3) той самий токен у telegram-bot-api.\n"
        "Команда: docker logs hata-telegram-bot-api"
    )
    raise RuntimeError(f"{last_exc}{hint}")
