# -*- coding: utf-8 -*-
import asyncio
import json
import logging
import uuid

from aiogram import Bot
from qbittorrentapi import Client

from config import (
    QB_HOST,
    QB_NOTIFIED_HASHES_FILE,
    QB_NOTIFY_CHAT_FALLBACK,
    QB_PASSWORD,
    QB_USER,
    TORRENT_DESTINATIONS,
    qbt_error,
    qbt_paused,
    qbt_seeding,
)
from storage.notifications import add_notification
from system import alarm_state

logger = logging.getLogger(__name__)
completed_hashes: set[str] = set()

qbc = Client(host=QB_HOST, username=QB_USER, password=QB_PASSWORD)
_pending_lock = asyncio.Lock()
_pending_torrents: dict = {}
_qm_action_lock = asyncio.Lock()
_qm_action_tokens: dict = {}


def _load_notified_hashes() -> set[str]:
    try:
        with open(QB_NOTIFIED_HASHES_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list):
            return {str(x) for x in data if x}
    except (FileNotFoundError, ValueError, OSError, json.JSONDecodeError):
        return set()
    return set()


def _save_notified_hashes(items: set[str]) -> None:
    try:
        with open(QB_NOTIFIED_HASHES_FILE, "w", encoding="utf-8") as f:
            json.dump(sorted(items), f, ensure_ascii=False, indent=2)
    except OSError:
        logger.exception("Не вдалося зберегти історію нотифікацій торрентів")


def progress_bar_10(percent: float) -> str:
    p = max(0.0, min(100.0, float(percent)))
    filled = min(10, max(0, int(round(p / 10.0))))
    return "\u2588" * filled + "\u2591" * (10 - filled)


def format_speed_bps(bps: float) -> str:
    bps = float(bps or 0)
    if bps >= 1024 * 1024:
        return f"{bps / (1024 * 1024):.1f} MB/s"
    if bps >= 1024:
        return f"{bps / 1024:.1f} KB/s"
    return f"{int(bps)} B/s"


def emoji_status(state: str, progress01: float) -> str:
    s = (state or "").lower()
    if s in qbt_paused():
        return "\u23f8"
    if progress01 >= 1.0:
        return "\u2705"
    if s in qbt_seeding():
        return "\u2705"
    if s in qbt_error():
        return "\u26a0\ufe0f"
    return "\U0001f4e5"


def is_active_download(t) -> bool:
    return float(getattr(t, "progress", 0) or 0) < 1.0


def torrent_add_ok(result) -> bool:
    return result is not None and str(result).strip().startswith("Ok")


async def qm_register_action(kind: str, torrent_hash: str) -> str:
    tok = uuid.uuid4().hex[:16]
    async with _qm_action_lock:
        _qm_action_tokens[tok] = (kind, torrent_hash)
    return tok


async def qm_get_action(token: str):
    async with _qm_action_lock:
        return _qm_action_tokens.get(token)


async def qm_pop_action(token: str):
    async with _qm_action_lock:
        return _qm_action_tokens.pop(token, None)


async def check_finished_torrents(bot: Bot):
    completed_hashes.update(_load_notified_hashes())
    while True:
        try:
            torrents = await asyncio.to_thread(qbc.torrents_info)
        except Exception:
            await asyncio.sleep(30)
            continue
        async with alarm_state.state_lock:
            chat_id = alarm_state.alarm_chat_id or QB_NOTIFY_CHAT_FALLBACK
        changed = False
        for t in torrents:
            h = getattr(t, "hash", None)
            name = getattr(t, "name", None) or "\u2014"
            if not h or float(getattr(t, "progress", 0) or 0) < 1.0:
                continue
            if h in completed_hashes:
                continue
            try:
                add_notification("torrent", f"{name} — Завантажено")
            except Exception:
                logger.exception("Не вдалося записати подію торрента в notifications.json")
            try:
                await bot.send_message(chat_id, f"\u2705 [{name}] завантажено!")
            except Exception:
                logger.exception("Не вдалося надіслати нотифікацію про завершення торрента")
            completed_hashes.add(h)
            changed = True
        if changed:
            _save_notified_hashes(completed_hashes)
        await asyncio.sleep(30)


def torrent_destinations():
    return TORRENT_DESTINATIONS


def get_pending_lock():
    return _pending_lock


def get_pending_torrents():
    return _pending_torrents
