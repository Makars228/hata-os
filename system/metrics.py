# -*- coding: utf-8 -*-
import time

import psutil

from config import DISK_CHECK_PATH
from system.hardware import server_name


def _format_uptime() -> str:
    try:
        uptime_sec = max(0, int(time.time() - psutil.boot_time()))
    except Exception:
        return "N/A"
    days, rem = divmod(uptime_sec, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, _ = divmod(rem, 60)
    if days:
        return f"{days}д {hours}г {minutes}хв"
    return f"{hours}г {minutes}хв"


def build_system_status_text(power_line: str | None = None) -> str:
    # Короткий інтервал — /status не має «висіти» ~1 с лише на CPU (раніше interval=1).
    cpu = psutil.cpu_percent(interval=0.15)
    ram = psutil.virtual_memory()
    try:
        disk = psutil.disk_usage(DISK_CHECK_PATH)
        disk_line = f"{disk.free // 1024**3} ГБ вільно"
    except OSError:
        disk_line = "N/A"
    try:
        temps = psutil.sensors_temperatures()
        temp = (
            f"{temps['coretemp'][0].current:.1f}\u00b0C"
            if temps and "coretemp" in temps else "N/A"
        )
    except Exception:
        temp = "N/A"
    power_status_line = power_line or "⚡️ Статус мережі: N/A"
    uptime = _format_uptime()
    return (
        f"\U0001f5a5 {server_name()}:\n"
        f"\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\n"
        f"\U0001f4bb ЦП: {cpu}%\n"
        f"\U0001f9e0 RAM: {ram.percent}% ({ram.used // 1024**2} / {ram.total // 1024**2} MB)\n"
        f"⏱ Аптайм: {uptime}\n"
        f"\U0001f4be Диск {DISK_CHECK_PATH}: {disk_line}\n"
        f"\U0001f321 Температура: {temp}\n"
        f"{power_status_line}"
    )


def get_cpu_temp_celsius():
    try:
        temps = psutil.sensors_temperatures()
        if not temps:
            return None
        if "coretemp" in temps:
            currents = [e.current for e in temps["coretemp"] if e.current is not None]
            return max(currents) if currents else None
        best = None
        for entries in temps.values():
            for e in entries:
                if e.current is not None:
                    best = e.current if best is None else max(best, e.current)
        return best
    except Exception:
        return None
