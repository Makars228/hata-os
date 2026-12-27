# -*- coding: utf-8 -*-
import asyncio
import logging
import os
import traceback

from pathlib import Path

try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parent / ".env")
except ImportError:
    pass

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    force=True,
)

from bot_app.dispatcher import dp
from config import (
    ADMIN_ID,
    DATA_JOURNALS_DIR,
    DOCS_MANUALS_DIR,
    USER2_ID,
    POWER_WIFI_MONITOR_ENABLED,
    SMARTESS_ENABLED,
    TOKEN,
    create_telegram_bot,
)
if not TOKEN:
    raise RuntimeError(
        "TELEGRAM_BOT_TOKEN (або BOT_TOKEN) не задано в .env. Скопіюйте .env.example у .env і заповніть токен бота."
    )
from integrations.qbittorrent import check_finished_torrents
from storage import journals as journals_store
from system import alarm_state
from system.background import temperature_monitor_loop
from system.power_wifi_monitor import power_wifi_monitor_loop
from system.smartess_monitor import smartess_monitor_loop
from system.reminders_core import init_reminders, shutdown_reminders
from system.weather_core import init_weather_scheduler, shutdown_weather_scheduler
from system.bot_singleton import acquire_singleton_or_exit
from storage.user_paths import ensure_known_users_dirs

logger = logging.getLogger(__name__)
_JOURNALS_RESET_SENTINEL = Path(DATA_JOURNALS_DIR) / ".reset_done"


def _register_handlers():
    import bot_app.middleware  # noqa: F401
    import bot_app.handlers_other  # noqa: F401
    import bot_app.handlers_media  # noqa: F401
    import bot_app.handlers_commands  # noqa: F401
    import bot_app.handlers_cleaning  # noqa: F401
    import bot_app.handlers_notes  # noqa: F401
    import bot_app.handlers_reminders  # noqa: F401
    import bot_app.handlers_journals  # noqa: F401
    # AI-модуль вимкнено: ручний режим без зовнішніх API.
    import bot_app.handlers_weather  # noqa: F401
    import bot_app.handlers_convert  # noqa: F401
    import bot_app.handlers_expenses  # noqa: F401
    import bot_app.callbacks  # noqa: F401


async def main():
    acquire_singleton_or_exit()
    _register_handlers()
    ensure_known_users_dirs()
    Path(DATA_JOURNALS_DIR).mkdir(parents=True, exist_ok=True)
    Path(DOCS_MANUALS_DIR).mkdir(parents=True, exist_ok=True)
    # One-time hard reset БД журналів на найближчому старті.
    if not _JOURNALS_RESET_SENTINEL.exists():
        journals_store.reset_db_files()
        _JOURNALS_RESET_SENTINEL.write_text("1", encoding="utf-8")
    journals_store.ensure_journals_db()
    journals_store.sync_registry_with_db()
    # Права доступу: файл 0666, директорія для спільного запису.
    try:
        os.chmod(DATA_JOURNALS_DIR, 0o777)
    except OSError:
        pass
    try:
        os.chmod(str(journals_store.db_path()), 0o666)
    except OSError:
        pass
    async with alarm_state.state_lock:
        alarm_state.alarm_chat_id = alarm_state.load_alarm_chat_id()
        # Якщо раніше /start другого користувача перезаписав глобальний chat_id — відновлюємо адміна.
        if (
            alarm_state.alarm_chat_id is not None
            and USER2_ID
            and int(alarm_state.alarm_chat_id) == int(USER2_ID)
        ):
            logger.warning(
                "alarm_chat_id був ID другого користувача; записуємо ADMIN_ID для системних сповіщень"
            )
            alarm_state.alarm_chat_id = ADMIN_ID
            alarm_state.save_alarm_chat_id(ADMIN_ID)

    bot = create_telegram_bot(TOKEN)

    await bot.delete_webhook(drop_pending_updates=True)

    asyncio.create_task(temperature_monitor_loop(bot))
    if POWER_WIFI_MONITOR_ENABLED:
        asyncio.create_task(power_wifi_monitor_loop(bot))
    if SMARTESS_ENABLED:
        asyncio.create_task(smartess_monitor_loop(bot))
    asyncio.create_task(check_finished_torrents(bot))

    try:
        await init_reminders(bot)
        await init_weather_scheduler(bot)
    except Exception as e:
        logger.error("Планувальники не піднялись: %s", e)
        traceback.print_exc()

    print("Бот запущений. Режим: Ручне введення")
    try:
        await dp.start_polling(
            bot,
            polling_timeout=30,
            skip_updates=True,
        )
    finally:
        await shutdown_reminders()
        await shutdown_weather_scheduler()


if __name__ == "__main__":
    asyncio.run(main())
