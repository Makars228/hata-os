# -*- coding: utf-8 -*-
"""Файлове сховище нотаток у DATA/notes/."""
from __future__ import annotations

import re
import shutil
from datetime import datetime
from pathlib import Path

from storage.user_paths import notes_dir_for_user

_FORBIDDEN_IN_NAME = re.compile(r'[\\/:*?"<>|]')


def ensure_notes_dir(user_id: int | None = None) -> Path:
    p = notes_dir_for_user(user_id)
    p.mkdir(parents=True, exist_ok=True)
    return p


def _safe_topic(topic: str) -> str:
    t = topic.strip()
    t = _FORBIDDEN_IN_NAME.sub("_", t)
    t = re.sub(r"\s+", " ", t).strip()
    if not t:
        t = "нотатка"
    return t[:120]


def list_note_basenames(user_id: int | None = None) -> list[str]:
    root = ensure_notes_dir(user_id)
    names = [f.name for f in root.iterdir() if f.is_file() and f.suffix == ".txt"]
    names.sort(reverse=True)
    return names


def _unique_filename(topic_safe: str, when: datetime, user_id: int | None = None) -> Path:
    root = ensure_notes_dir(user_id)
    prefix = when.strftime("%Y_%m_%d")
    base = f"{prefix}_{topic_safe}.txt"
    path = root / base
    if not path.exists():
        return path
    n = 2
    while True:
        stem = f"{prefix}_{topic_safe}_{n}.txt"
        path = root / stem
        if not path.exists():
            return path
        n += 1


def create_note_file(topic: str, body: str, when: datetime | None = None, user_id: int | None = None) -> str:
    when = when or datetime.now()
    topic_safe = _safe_topic(topic)
    path = _unique_filename(topic_safe, when, user_id)
    header = when.strftime("%Y-%m-%d %H:%M\n\n")
    text = header + body.lstrip("\n")
    path.write_text(text, encoding="utf-8")
    return path.name


def _resolved_txt_path(basename: str, user_id: int | None = None) -> Path:
    if not basename or basename != Path(basename).name:
        raise FileNotFoundError(basename)
    root = ensure_notes_dir(user_id).resolve()
    p = (root / basename).resolve()
    p.relative_to(root)
    if p.suffix != ".txt":
        raise FileNotFoundError(basename)
    return p


def read_note_file(basename: str, user_id: int | None = None) -> str:
    path = _resolved_txt_path(basename, user_id)
    if not path.is_file():
        raise FileNotFoundError(basename)
    return path.read_text(encoding="utf-8")


def replace_note_contents(basename: str, new_content: str, user_id: int | None = None) -> None:
    """Повна заміна вмісту .txt; попередня версія копіюється в «ім'я.txt.bak»."""
    path = _resolved_txt_path(basename, user_id)
    if not path.is_file():
        raise FileNotFoundError(basename)
    backup = path.with_name(path.name + ".bak")
    shutil.copy2(path, backup)
    path.write_text(new_content, encoding="utf-8")


def delete_note_file(basename: str, user_id: int | None = None) -> None:
    path = _resolved_txt_path(basename, user_id)
    if not path.is_file():
        raise FileNotFoundError(basename)
    path.unlink()


def search_note_basenames(query: str, user_id: int | None = None) -> list[str]:
    q = query.strip().lower()
    if not q:
        return []
    root = ensure_notes_dir(user_id)
    matches: set[str] = set()
    for f in root.iterdir():
        if not f.is_file() or f.suffix != ".txt":
            continue
        name = f.name
        if q in name.lower():
            matches.add(name)
            continue
        try:
            content = f.read_text(encoding="utf-8", errors="replace").lower()
        except OSError:
            continue
        if q in content:
            matches.add(name)
    out = sorted(matches, reverse=True)
    return out


def note_path(basename: str, user_id: int | None = None) -> Path:
    return _resolved_txt_path(basename, user_id)
