# -*- coding: utf-8 -*-
import asyncio

from config import CHAT_ID_FILE

state_lock = asyncio.Lock()
last_alarm_monotonic = 0.0
last_disk_alarm_monotonic = 0.0
last_disk_check_monotonic = 0.0
last_net_speed_check_monotonic = 0.0
network_speed_low_active = False
alarm_chat_id = None


def load_alarm_chat_id():
    try:
        with open(CHAT_ID_FILE, "r", encoding="utf-8") as f:
            s = f.read().strip()
            return int(s) if s else None
    except (FileNotFoundError, ValueError, OSError):
        return None


def save_alarm_chat_id(chat_id: int):
    with open(CHAT_ID_FILE, "w", encoding="utf-8") as f:
        f.write(str(chat_id))
