# -*- coding: utf-8 -*-
"""Valera/Gemini вимкнено: ручний режим без зовнішніх API."""
from __future__ import annotations

from pathlib import Path


def check_gemini_ready() -> tuple[bool, str]:
    return False, "Gemini вимкнено (режим ручного введення)."


def generate_valera_reply(user_message: str) -> str:
    return "🤖 AI-відповіді вимкнено. Режим: ручне введення."


def extract_journal_entry_from_image(image_path: Path) -> dict[str, object]:
    raise RuntimeError("Vision вимкнено")


def extract_journal_entry_with_tesseract(image_path: Path) -> dict[str, object] | None:
    return None
