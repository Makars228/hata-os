# -*- coding: utf-8 -*-
from __future__ import annotations

import os
from pathlib import Path

from config import (
    ADMIN_ID,
    ADMIN_NAME,
    USER2_ID,
    NEXTCLOUD_TG_SAVE_DIR_USER2,
    NEXTCLOUD_TG_SAVE_DIR_ADMIN,
    NOTES_DIR,
    NOTES_ROOT_DIR,
    REMINDERS_JSON,
    REMINDERS_ROOT_DIR,
    SECOND_USER_NAME,
)


def user_label(user_id: int | None) -> str:
    if USER2_ID and user_id == USER2_ID:
        return SECOND_USER_NAME
    return ADMIN_NAME


def notes_dir_for_user(user_id: int | None) -> Path:
    # Для адміна залишаємо історичний шлях, щоб не "загубити" старі нотатки.
    if user_id in (None, ADMIN_ID):
        return Path(NOTES_DIR)
    return Path(NOTES_ROOT_DIR) / user_label(user_id)


def reminders_json_for_user(user_id: int | None) -> Path:
    # Для адміна залишаємо історичний файл reminders.json.
    if user_id in (None, ADMIN_ID):
        return Path(REMINDERS_JSON)
    return Path(REMINDERS_ROOT_DIR) / user_label(user_id) / "reminders.json"


def telegram_dir_for_user(user_id: int | None) -> Path:
    if USER2_ID and user_id == USER2_ID:
        return Path(NEXTCLOUD_TG_SAVE_DIR_USER2)
    return Path(NEXTCLOUD_TG_SAVE_DIR_ADMIN)


def ensure_user_dirs(user_id: int | None) -> None:
    notes_dir_for_user(user_id).mkdir(parents=True, exist_ok=True)
    reminders_json_for_user(user_id).parent.mkdir(parents=True, exist_ok=True)
    telegram_dir_for_user(user_id).mkdir(parents=True, exist_ok=True)


def ensure_known_users_dirs() -> None:
    ensure_user_dirs(ADMIN_ID)
    if USER2_ID:
        ensure_user_dirs(USER2_ID)
