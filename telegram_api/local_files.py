# -*- coding: utf-8 -*-
import asyncio
import os
import shlex
import subprocess

from aiogram.types import Message

from config import LOCAL_API_FILES_DIR, TOKEN
from telegram_api.get_file import raw_get_file

WAIT_SCHEDULE_SMALL = [2, 3, 5]
WAIT_SCHEDULE_MEDIUM = [3, 5, 7, 10]
WAIT_SCHEDULE_LARGE = [3, 5, 7, 10, 15]


def classify_wait_schedule(file_size: int | None) -> list[int]:
    if file_size is None:
        return WAIT_SCHEDULE_MEDIUM
    mb = file_size / (1024 * 1024)
    if mb < 5:
        return WAIT_SCHEDULE_SMALL
    if mb < 50:
        return WAIT_SCHEDULE_MEDIUM
    return WAIT_SCHEDULE_LARGE


def walk_find_file(target_name: str) -> str | None:
    for root, _dirs, files in os.walk(LOCAL_API_FILES_DIR):
        try:
            if target_name in files:
                found = os.path.join(root, target_name)
                print(f"[FIND] OK Знайдено: {found}")
                return found
        except PermissionError:
            continue
    return None


def translate_api_path_to_data_dir(api_path: str) -> str:
    if api_path.startswith("/var/lib/telegram-bot-api/"):
        suffix = api_path[len("/var/lib/telegram-bot-api/"):]
        return os.path.join(LOCAL_API_FILES_DIR, suffix)
    return api_path


def candidate_real_paths(api_path: str) -> list[str]:
    """Повертає можливі шляхи на диску для file_path від telegram-bot-api.

    1) Пріоритет — шлях, трансльований з /var/lib/telegram-bot-api/* в LOCAL_API_FILES_DIR.
    2) Fallback — оригінальний шлях із API.
    """
    out: list[str] = []
    if api_path.startswith("/"):
        translated = translate_api_path_to_data_dir(api_path)
        out.append(translated)
        if api_path not in out:
            out.append(api_path)
    else:
        # Relative paths (e.g. "documents/file_113") from local Bot API
        # must be resolved against local data directory instead of cwd.
        out.append(api_path)
        token_root = os.path.join(LOCAL_API_FILES_DIR, TOKEN, api_path)
        data_root = os.path.join(LOCAL_API_FILES_DIR, api_path)
        for candidate in (token_root, data_root):
            if candidate not in out:
                out.append(candidate)
    return out


def _normalize_search_roots(search_roots: list[str] | None) -> list[str]:
    roots = [LOCAL_API_FILES_DIR]
    if search_roots:
        for root in search_roots:
            if root and root not in roots:
                roots.append(root)
    return roots


def sudo_find_latest(
    glob_pattern: str,
    within_seconds: int | None = None,
    search_roots: list[str] | None = None,
) -> str | None:
    try:
        recent_clause = ""
        if within_seconds:
            mmin = max(1, int(within_seconds / 60))
            recent_clause = f" -mmin -{mmin}"
        roots_q = " ".join(shlex.quote(r) for r in _normalize_search_roots(search_roots))
        cmd = (
            f"sudo find {roots_q} -type f -name '{glob_pattern}'{recent_clause} "
            "-printf '%T@ %p\n' 2>/dev/null | sort -nr | head -n 1"
        )
        output = subprocess.check_output(cmd, shell=True, stderr=subprocess.STDOUT, timeout=20)
        line = output.decode("utf-8", errors="replace").strip()
        if not line:
            return None
        parts = line.split(" ", 1)
        if len(parts) != 2:
            return None
        return parts[1].strip()
    except (subprocess.CalledProcessError, OSError, Exception):
        return None


def walk_find_newest_torrent(search_roots: list[str] | None = None) -> str | None:
    best = sudo_find_latest("*.torrent", search_roots=search_roots)
    if best:
        print(f"[FIND] Fallback — найновіший .torrent: {best}")
        return best
    return None


def walk_find_newest_by_ext(ext: str) -> str | None:
    if not ext:
        return None
    ext = ext.lower().lstrip(".").strip()
    if not ext or "/" in ext or ".." in ext:
        return None
    root = LOCAL_API_FILES_DIR
    try:
        root_q = shlex.quote(root)
        pat_q = shlex.quote(f"*.{ext}")
        mmin = max(1, 900 // 60)
        cmd = (
            f"sudo find {root_q} -type f -name {pat_q} -mmin -{mmin} "
            r"-printf '%T@ %p\n' 2>/dev/null | sort -nr | head -n 1"
        )
        out = subprocess.check_output(
            cmd, shell=True, stderr=subprocess.STDOUT, timeout=25,
        )
        line = out.decode("utf-8", errors="replace").strip().splitlines()
        if not line:
            return None
        parts = line[0].split(" ", 1)
        if len(parts) != 2:
            return None
        found = parts[1].strip()
        if found:
            print(f"[FIND] Walk (ext): {found}")
        return found or None
    except (subprocess.CalledProcessError, OSError, subprocess.TimeoutExpired):
        return None


def bot_token_data_dir() -> str:
    return os.path.join(LOCAL_API_FILES_DIR, TOKEN)


def media_fallback_roots_and_patterns(
    msg: Message, orig_name: str
) -> tuple[list[str], list[str] | None]:
    base = bot_token_data_dir()
    ext = (os.path.splitext(orig_name)[1].lower().lstrip(".") or "").strip()

    def sub(*parts: str) -> str:
        return os.path.join(base, *parts)

    if msg.photo:
        return [sub("photos")], ["*.jpg", "*.jpeg", "*.webp"]
    if msg.video:
        return [sub("videos")], ["*.mp4", "*.mov", "*.webm", "*.mkv"]
    if msg.voice:
        roots = [
            sub("voice"),
            sub("voice_notes"),
            sub("voices"),
            sub("video_notes"),
        ]
        return roots, ["*.ogg", "*.oga", "*.mp3"]
    if msg.audio:
        roots = [sub("audio"), sub("music"), sub("documents")]
        pats = (
            [f"*.{ext}"]
            if ext
            else ["*.mp3", "*.m4a", "*.ogg", "*.opus", "*.wav", "*.flac"]
        )
        return roots, pats
    if msg.document:
        # Будь-яке розширення (.apk, .exe, .mkv, …): без суфікса шукаємо за шаблоном "*".
        return [sub("documents")], [f"*.{ext}"] if ext else ["*"]
    return [], None


def sudo_find_newest_matching(
    roots: list[str],
    patterns: list[str] | None,
    within_seconds: int | None,
) -> str | None:
    roots = [r for r in roots if r]
    if not roots:
        return None
    roots_q = " ".join(shlex.quote(r) for r in roots)
    bits = [f"sudo find {roots_q}", "-type", "f"]
    if within_seconds:
        mm = max(1, int(within_seconds / 60))
        bits.append(f"-mmin -{mm}")
    if patterns:
        inner = " -o ".join(f"-name {shlex.quote(p)}" for p in patterns)
        bits.append(f"\\( {inner} \\)")
    bits.append("-printf '%T@ %p\\n' 2>/dev/null | sort -nr | head -n 1")
    cmd = " ".join(bits)
    try:
        proc = subprocess.run(
            cmd,
            shell=True,
            capture_output=True,
            text=True,
            timeout=25,
        )
        line = (proc.stdout or "").strip().splitlines()
        line = line[0] if line else ""
        if not line:
            return None
        parts = line.split(" ", 1)
        return parts[1].strip() if len(parts) == 2 else None
    except (subprocess.SubprocessError, OSError):
        return None


async def find_media_walk_fallback(
    msg: Message, orig_name: str, file_size: int | None
) -> str | None:
    await asyncio.sleep(2)
    roots, patterns = media_fallback_roots_and_patterns(msg, orig_name)
    if not roots:
        return None
    delays = classify_wait_schedule(file_size)
    within = 900
    for i, wait in enumerate([0] + delays):
        if wait:
            print(
                f"[MEDIA] Walk-fallback спроба {i + 1}/{len(delays) + 1}, чекаю {wait}с..."
            )
            await asyncio.sleep(wait)
        found = await asyncio.to_thread(sudo_find_newest_matching, roots, patterns, within)
        if found:
            print(f"[MEDIA] Walk {found}")
            return found
    return None


async def find_file_with_retry(
    api_path: str,
    delays: list,
    search_roots: list[str] | None = None,
):
    await asyncio.sleep(2)

    for i, d in enumerate(delays):
        print(f"[FIND] Спроба {i+1}/{len(delays)} (чекаю {d}с)...")
        await asyncio.sleep(d)

        # Важливо: не тримаємо застарілий кеш кандидатів між спробами.
        # Після зміни прав/монтування перевіряємо актуальні шляхи заново.
        path_candidates = candidate_real_paths(api_path)
        for real_path in path_candidates:
            exists_now = os.path.exists(real_path)
            print(f"[FIND] candidate_path={real_path} exists={exists_now}")
            ls_cmd = f"sudo ls -l '{real_path}'"
            proc = await asyncio.create_subprocess_shell(
                ls_cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            _, _ = await proc.communicate()
            if proc.returncode == 0:
                print(f"[FIND] OK Знайдено: {real_path}")
                return real_path

    roots = _normalize_search_roots(search_roots)
    print(f"[FIND] Fallback walk по {', '.join(roots)}...")
    path_candidates = candidate_real_paths(api_path)
    target_name = os.path.basename(path_candidates[0])
    return await asyncio.to_thread(
        sudo_find_latest,
        target_name,
        None,
        roots,
    )


async def get_file_path_fixing_api_bug(file_id: str) -> str | None:
    file_path = await raw_get_file(file_id)
    if not file_path:
        print(f"DEBUG: Looking for {file_path}, found candidates: []")
        return None

    candidates = candidate_real_paths(file_path)
    basename = os.path.basename(file_path)
    token_documents = os.path.join(LOCAL_API_FILES_DIR, TOKEN, "documents", basename)
    if token_documents not in candidates:
        candidates.append(token_documents)

    print(f"DEBUG: Looking for {file_path}, found candidates: {candidates}")
    for candidate in candidates:
        if candidate and os.path.exists(candidate):
            return candidate

    # Last resort: walk in token subtree (covers nested/shifted paths).
    token_root = os.path.join(LOCAL_API_FILES_DIR, TOKEN)
    found = await asyncio.to_thread(sudo_find_latest, basename, None, [token_root])
    return found
