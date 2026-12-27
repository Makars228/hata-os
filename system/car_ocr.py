# -*- coding: utf-8 -*-
"""Розпізнавання скріна заправки (ОККО «Деталі транзакції») через локальний Tesseract.

Нічого не відправляється в інтернет. Беремо лише дату, літри, суму, вид пального
і номер чека (для захисту від дублів). Решта тексту (картка, ім'я) не зберігається.
"""
from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from datetime import date
from pathlib import Path
from typing import Any

from storage.car import DEFAULT_FUEL

_NUM = r"(\d{1,3}(?:[ \u00a0]\d{3})*(?:[.,]\d{1,2})|\d+(?:[.,]\d{1,2})?)"


def tesseract_available() -> bool:
    return shutil.which("tesseract") is not None


def _to_float(s: str) -> float:
    return float(s.replace("\u00a0", "").replace(" ", "").replace(",", "."))


def normalize_fuel(text: str) -> str:
    t = (text or "").lower()
    if re.search(r"\bдп\b|дизел|diesel|euro\s*diesel", t):
        return "ДП"
    if re.search(r"газ|lpg|пропан", t):
        return "Газ"
    if "92" in t:
        return "А-92"
    if "95" in t or "pulls" in t:
        return "А-95"
    if "100" in t:
        return "А-100"
    return DEFAULT_FUEL


def parse_receipt_text(text: str) -> dict[str, Any]:
    """Розбирає текст чека. Повертає dict; відсутні поля = None."""
    raw = text or ""
    # OCR інколи плутає латиницю/кирилицю — нормалізуємо для пошуку ключових слів.
    low = raw.lower().replace("i", "і")
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    low_lines = [ln.lower().replace("i", "і") for ln in lines]

    out: dict[str, Any] = {"date": None, "liters": None, "amount": None, "fuel_type": None, "receipt_no": None}

    m = re.search(r"дата[:\s]*(\d{2})[.\-/](\d{2})[.\-/](\d{4})", low)
    if not m:
        m = re.search(r"(\d{2})\.(\d{2})\.(20\d{2})", low)
    if m:
        try:
            out["date"] = date(int(m.group(3)), int(m.group(2)), int(m.group(1))).isoformat()
        except ValueError:
            pass

    for ln in low_lines:
        if out["liters"] is None and re.search(r"к[іi]льк[іi]сть|л[іi]тр", ln):
            mm = re.search(_NUM, ln.split("сть", 1)[-1])
            if mm:
                out["liters"] = _to_float(mm.group(1))
        if re.search(r"сума", ln) and "балам" not in ln:
            mm = re.search(_NUM + r"\s*$", ln) or re.search(_NUM, ln)
            if mm:
                v = _to_float(mm.group(1))
                # «СУМА, ГРН» (загальна) — беремо найбільшу знайдену.
                if out["amount"] is None or v > out["amount"]:
                    out["amount"] = v
        if out["receipt_no"] is None:
            mm = re.search(r"чек\D{0,4}(\d{4,})", ln)
            if mm:
                out["receipt_no"] = mm.group(1)

    # Пальне: лише з рядка «Назва товару …» або рядка з назвою пального.
    # (В адресі АЗК буває «дизель генератор» — такі рядки пропускаємо.)
    fuel_re = r"бензин|pulls|дизельне|euro\s*diesel|\bдп\b|автогаз|\bгаз\b|lpg|\bа\s?-?\s?(?:92|95|100)\b"
    fuel_src = None
    for i, ln in enumerate(low_lines):
        if "назва" in ln:
            if re.search(fuel_re, ln):
                fuel_src = ln
            elif i + 1 < len(low_lines) and re.search(fuel_re, low_lines[i + 1]):
                fuel_src = low_lines[i + 1]
            if fuel_src:
                break
    if not fuel_src:
        fuel_src = next(
            (ln for ln in low_lines if re.search(fuel_re, ln) and not re.search(r"генератор|азк|адрес", ln)),
            None,
        )
    if fuel_src:
        out["fuel_type"] = normalize_fuel(fuel_src.split("назва товару")[-1])

    if out["receipt_no"] and out["date"]:
        # Номер чека унікальний в межах каси — додаємо дату для надійності.
        out["receipt_no"] = f"{out['date']}#{out['receipt_no']}"
    return out


def ocr_image(path: str | Path, timeout: int = 60) -> str:
    """Запускає tesseract (ukr+eng) і повертає текст. Кидає RuntimeError, якщо недоступний."""
    if not tesseract_available():
        raise RuntimeError("Tesseract не встановлено на сервері.")
    src = Path(path)
    with tempfile.TemporaryDirectory() as td:
        prepared = Path(td) / "in.png"
        try:
            from PIL import Image, ImageOps

            with Image.open(src) as im:
                g = ImageOps.grayscale(im)
                if g.width < 1400:
                    k = 1400 / g.width
                    g = g.resize((int(g.width * k), int(g.height * k)))
                g.save(prepared)
        except Exception:
            prepared = src
        langs = "ukr+eng"
        res = subprocess.run(
            ["tesseract", str(prepared), "stdout", "-l", langs, "--psm", "4"],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        if res.returncode != 0:
            raise RuntimeError((res.stderr or "tesseract error").strip()[:300])
        return res.stdout


def recognize_receipt(path: str | Path) -> dict[str, Any]:
    return parse_receipt_text(ocr_image(path))


# ---------------------------------------------------------------- ручний ввід

def parse_manual_fuel(text: str) -> dict[str, Any] | None:
    """`42.00 2520.00 [дп|92|95|газ]` з необов'язковою датою на початку `04.12[.2026]`."""
    s = (text or "").strip()
    m = re.match(r"^(\d{1,2})\.(\d{1,2})(?:\.(\d{2,4}))?\s+(\d.*)$", s)
    if m:
        # Дата лише якщо далі ще є «літри сума».
        rest = _parse_liters_amount(m.group(4))
        if rest:
            y = int(m.group(3)) if m.group(3) else date.today().year
            if y < 100:
                y += 2000
            try:
                rest["date"] = date(y, int(m.group(2)), int(m.group(1))).isoformat()
                return rest
            except ValueError:
                pass
    return _parse_liters_amount(s)


def _parse_liters_amount(s: str) -> dict[str, Any] | None:
    m = re.match(r"^(\d+(?:[.,]\d+)?)\s+(\d{1,3}(?: \d{3})+(?:[.,]\d+)?|\d+(?:[.,]\d+)?)(?:\s+(.+))?$", s)
    if not m:
        return None
    try:
        liters = _to_float(m.group(1))
        amount = _to_float(m.group(2).strip())
    except ValueError:
        return None
    if liters <= 0 or amount <= 0:
        return None
    fuel = normalize_fuel(m.group(3)) if m.group(3) else DEFAULT_FUEL
    return {"date": date.today().isoformat(), "liters": liters, "amount": amount, "fuel_type": fuel, "receipt_no": None}


def parse_km(text: str) -> int | None:
    s = re.sub(r"[\s\u00a0]", "", (text or "")).lower().removesuffix("км")
    if not re.fullmatch(r"\d{1,7}", s):
        return None
    return int(s)
