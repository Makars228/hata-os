# -*- coding: utf-8 -*-
from __future__ import annotations

import re
import shutil
import subprocess
import sys
import time
import json
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import psutil

from storage import journals as journals_store
from config import (
    DOCS_MANUALS_DIR,
    FILE_TREE_CACHE_TTL_SEC,
    LOW_RAM_THRESHOLD_MB,
    NEXTCLOUD_USER_FILES_ROOT,
    NOTES_DIR,
    SWAPFILE_PATH,
    SWAPFILE_SIZE_GB,
    TORRENT_DESTINATIONS,
    VALERA_ENABLED_FILE,
)

_TEXT_EXTENSIONS = {".txt", ".md", ".log", ".ini", ".cfg", ".yaml", ".yml", ".csv"}
_MANUAL_EXTENSIONS = {".pdf"}
# Слова з команди /ai, які не несуть сенсу для пошуку по файлах.
_RAG_STOPWORDS = frozenset(
    {
        "нотатка",
        "нотатки",
        "нотатку",
        "знайди",
        "найди",
        "шукай",
        "дай",
        "покажи",
        "мені",
        "хочу",
        "будь",
        "ласка",
        "про",
        "де",
        "як",
        "що",
        "чому",
        "якщо",
        "та",
        "і",
        "чи",
        "й",
        "у",
        "на",
        "в",
        "з",
        "до",
        "але",
    }
)
_AUTOINSTALL_COOLDOWN_SEC = 600
_last_autoinstall_ts = 0.0
_file_paths_cache: tuple[float, list[Path]] | None = None
_inventory_cache: tuple[float, str] | None = None

# Запит схожий на «порахуй файли / торренти / обсяг», без глибокого RAG.
_INVENTORY_EXCLUDE = re.compile(
    r"що\s+таке|чому|поясни|напиши|як\s+зробити|розкажи\s+про|детальн",
    re.I,
)
_INVENTORY_HINT = re.compile(
    r"скільк|статистик|розмір|обсяг|файл|фільм|кіно|серіал|торрент|"
    r"nextcloud|некстклауд|завантаж|скачав|гб|гіг|місц|кількість",
    re.I,
)
# Явний пошук нотатки/файлу (відповідь можна дати без LLM, щоб не галюцинувало).
_NOTE_SEARCH_INTENT = re.compile(
    r"знайди|найди|шукай|покажи|де\s+(та\s+)?нотат|нотатк|ім['\u2019\u0027]я\s",
    re.I,
)
# Користувач просить переказати зміст — тоді потрібен LLM, не лише список шляхів.
_RAG_WANTS_SUMMARY = re.compile(
    r"розкажи|підсумуй|перекажи|що\s+там|зміст|детальн|поясни",
    re.I,
)


@dataclass
class SearchHit:
    path: Path
    score: int
    snippet: str


def _run_command(command: list[str], timeout: int = 120) -> tuple[bool, str]:
    try:
        out = subprocess.check_output(command, stderr=subprocess.STDOUT, timeout=timeout)
        return True, out.decode("utf-8", errors="replace")
    except subprocess.CalledProcessError as e:
        text = e.output.decode("utf-8", errors="replace") if e.output else str(e)
        return False, text
    except Exception as e:
        return False, str(e)


def _safe_read_text(path: Path, max_chars: int = 12000) -> str:
    try:
        txt = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    if len(txt) > max_chars:
        return txt[:max_chars]
    return txt


def _safe_read_pdf_text(path: Path, max_chars: int = 12000) -> str:
    try:
        from pypdf import PdfReader
    except Exception:
        return ""
    try:
        reader = PdfReader(str(path))
    except Exception:
        return ""
    chunks: list[str] = []
    total = 0
    for page in reader.pages:
        try:
            txt = page.extract_text() or ""
        except Exception:
            txt = ""
        if not txt:
            continue
        chunks.append(txt)
        total += len(txt)
        if total >= max_chars:
            break
    return "\n".join(chunks)[:max_chars]


def _keyword_score(text: str, query_words: list[str]) -> int:
    lowered = text.lower()
    return sum(lowered.count(w) for w in query_words if w)


def _keyword_score_relaxed(haystack: str, query_words: list[str]) -> int:
    """Точні збіги + м'який префікс (напр. «мойку» → корінь «мойк» у «мойка»)."""
    low = haystack.lower()
    score = sum(low.count(w) for w in query_words if w)
    for w in query_words:
        if len(w) >= 4 and w not in low and w[:4] in low:
            score += 3
    return score


def _path_search_haystack(fp: Path) -> str:
    """Ім'я файлу для пошуку: підкреслення/дефіси як пробіли (як у нотатках)."""
    raw = f"{fp.name}\n{fp.stem}"
    return raw.replace("_", " ").replace("-", " ").lower()


def _collect_text_paths() -> list[Path]:
    roots = [Path(NOTES_DIR), Path(NEXTCLOUD_USER_FILES_ROOT), Path(DOCS_MANUALS_DIR)]
    roots.extend(Path(p) for p in TORRENT_DESTINATIONS.values())
    out: list[Path] = []
    for root in roots:
        if not root.exists():
            continue
        for p in root.rglob("*"):
            if p.is_file() and (p.suffix.lower() in _TEXT_EXTENSIONS or p.suffix.lower() in _MANUAL_EXTENSIONS):
                out.append(p)
    return out


def _get_cached_text_file_paths() -> list[Path]:
    global _file_paths_cache
    now = time.time()
    if _file_paths_cache and (now - _file_paths_cache[0]) < FILE_TREE_CACHE_TTL_SEC:
        return _file_paths_cache[1]
    paths = _collect_text_paths()
    _file_paths_cache = (now, paths)
    return paths


def invalidate_local_file_caches() -> None:
    """Скинути кеші обходу файлів після змін на диску (нотатки, тощо)."""
    global _file_paths_cache, _folder_stat_cache, _inventory_cache
    _file_paths_cache = None
    _folder_stat_cache.clear()
    _inventory_cache = None


def search_notes_and_files(query: str, limit: int = 6) -> list[SearchHit]:
    raw_words = [w.strip().lower() for w in query.split() if len(w.strip()) >= 2]
    words = [w for w in raw_words if w not in _RAG_STOPWORDS]
    if not words:
        words = raw_words

    hits: list[SearchHit] = []
    for fp in _get_cached_text_file_paths():
        if fp.suffix.lower() == ".pdf":
            text = _safe_read_pdf_text(fp)
        else:
            text = _safe_read_text(fp)
        path_blob = _path_search_haystack(fp)
        # Ім'я файлу важливіше за випадкові збіги в тексті (часто ключові слова лише в назві).
        score = _keyword_score_relaxed(text, words) + _keyword_score_relaxed(path_blob, words) * 6
        if score <= 0:
            continue
        first_line = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
        if not first_line:
            first_line = fp.stem.replace("_", " ").strip()[:220] or fp.name
        hits.append(SearchHit(path=fp, score=score, snippet=first_line[:220]))
    hits.sort(key=lambda h: h.score, reverse=True)
    return hits[:limit]


def _summarize_folder_walk(path: Path) -> tuple[int, int]:
    files = 0
    bytes_total = 0
    if not path.exists():
        return files, bytes_total
    for p in path.rglob("*"):
        if p.is_file():
            files += 1
            try:
                bytes_total += p.stat().st_size
            except OSError:
                pass
    return files, bytes_total


_folder_stat_cache: dict[str, tuple[float, tuple[int, int]]] = {}


def summarize_folder(path: Path) -> tuple[int, int]:
    key = str(path.resolve())
    now = time.time()
    hit = _folder_stat_cache.get(key)
    if hit and (now - hit[0]) < FILE_TREE_CACHE_TTL_SEC:
        return hit[1]
    result = _summarize_folder_walk(path)
    _folder_stat_cache[key] = (now, result)
    return result


def _build_inventory_summary_cached() -> str:
    global _inventory_cache
    now = time.time()
    if _inventory_cache and (now - _inventory_cache[0]) < FILE_TREE_CACHE_TTL_SEC:
        return _inventory_cache[1]
    nc_files, nc_size = summarize_folder(Path(NEXTCLOUD_USER_FILES_ROOT))
    notes_files, notes_size = summarize_folder(Path(NOTES_DIR))
    lines = [
        "\U0001f4ca Лічильник файлів (кеш оновлюється кожні "
        f"{max(5, FILE_TREE_CACHE_TTL_SEC // 60)} хв)",
        "━━━━━━━━━━━━━━━",
        f"Nextcloud: {nc_files} файлів, {bytes_to_human(nc_size)}",
        f"Нотатки: {notes_files} файлів, {bytes_to_human(notes_size)}",
    ]
    for key, tpath in TORRENT_DESTINATIONS.items():
        c, s = summarize_folder(Path(tpath))
        lines.append(f"Torrents/{key}: {c} файлів, {bytes_to_human(s)}")
    text = "\n".join(lines)
    _inventory_cache = (now, text)
    return text


def try_lightweight_inventory_answer(question: str) -> str | None:
    q = question.strip()
    if not q or _INVENTORY_EXCLUDE.search(q):
        return None
    if not _INVENTORY_HINT.search(q):
        return None
    low = q.lower()
    extra = ""
    if any(w in low for w in ("фільм", "кіно", "movie")):
        p = Path(TORRENT_DESTINATIONS.get("movies", ""))
        if p.exists():
            c, s = summarize_folder(p)
            extra = f"\U0001f3ac Фільми (movies): {c} файлів, {bytes_to_human(s)}.\n\n"
    elif any(w in low for w in ("серіал", "серіали", "show")):
        p = Path(TORRENT_DESTINATIONS.get("shows", ""))
        if p.exists():
            c, s = summarize_folder(p)
            extra = f"\U0001f4fa Серіали (shows): {c} файлів, {bytes_to_human(s)}.\n\n"
    base = _build_inventory_summary_cached()
    return extra + base + "\n\n_(без виклику ШІ; дані з кешу обходу папок)_"


def _should_answer_with_hit_list_only(question: str, hits: list[SearchHit]) -> bool:
    if not hits:
        return False
    if _RAG_WANTS_SUMMARY.search(question):
        return False
    if _NOTE_SEARCH_INTENT.search(question):
        return True
    return len(hits) == 1 and hits[0].score >= 12


def _format_hits_as_answer(hits: list[SearchHit]) -> str:
    lines = ["\U0001f4ce Знайдено:\n"]
    for i, h in enumerate(hits[:10], 1):
        lines.append(f"{i}. {h.path.name}")
        lines.append(f"   `{h.path}`")
        if h.snippet:
            lines.append(f"   {h.snippet[:400]}")
        lines.append("")
    return "\n".join(lines).strip()


def build_rag_answer(question: str) -> str:
    inv = try_lightweight_inventory_answer(question)
    if inv is not None:
        return inv

    hits = search_notes_and_files(question)
    if hits and _should_answer_with_hit_list_only(question, hits):
        return _format_hits_as_answer(hits)

    context_lines = []
    if hits:
        for idx, hit in enumerate(hits, start=1):
            context_lines.append(f"[{idx}] {hit.path}")
            context_lines.append(hit.snippet or "—")
    else:
        context_lines.append("Релевантні документи не знайдено.")

    strict = ""
    if hits:
        strict = (
            "У контексті вже є знайдені файли з шляхами [1], [2]… "
            "ОБОВ'ЯЗКОВО назви їх (ім'я файлу або шлях) і коротко процитуй уривок, якщо він є. "
            "ЗАБОРОНЕНО казати, що нотатку або файл «не знайдено», якщо в контексті є хоч один шлях.\n"
        )

    user_message = (
        strict
        + "Відповідай українською. Використовуй лише наведений контекст. "
        "Якщо релевантних рядків у контексті немає — так і скажи.\n\n"
        "Якщо питання технічне (авто, інвертори, техніка), "
        "пріоритетно спирайся на PDF з docs/manuals/ з контексту.\n\n"
        f"Питання: {question}\n\n"
        "Контекст:\n"
        + "\n".join(context_lines)
    )
    from system.gemini_valera import generate_valera_reply

    return generate_valera_reply(user_message)


def build_journal_report_answer(question: str) -> str:
    """AI-аналітика поверх journals.db через безпечний SELECT SQL."""
    journals_store.ensure_journals_db()
    schema_lines = ["tables:"]
    for item in journals_store.list_journals():
        schema_lines.append(f"{item['name']}(id,date,amount,description,category,metadata)")
    schema = "\n".join(schema_lines) + "\n"
    sql_prompt = (
        "Згенеруй лише один SQLite SELECT запит (один рядок, без ```), "
        "який відповідає на питання користувача. Заборонені будь-які не-SELECT команди.\n"
        "Можна використовувати strftime('%Y-%m', date) для фільтра по місяцю.\n\n"
        f"{schema}\n"
        f"Питання: {question}"
    )
    from system.gemini_valera import generate_valera_reply

    sql_raw = generate_valera_reply(sql_prompt).strip().strip("`")
    if sql_raw.lower().startswith("sql"):
        sql_raw = sql_raw[3:].strip()
    rows = journals_store.run_readonly_query(sql_raw)
    if not rows:
        return "За цим запитом у журналах поки немає даних."
    limited = rows[:80]
    summarizer_prompt = (
        "Ти Валєра. Коротко дай відповідь українською по цифрах з результату SQL.\n"
        "Якщо є категорії/суми, зведи в зрозумілий підсумок.\n"
        "Не вигадуй дані, використовуй тільки JSON нижче.\n\n"
        f"Питання: {question}\n"
        f"SQL: {sql_raw}\n"
        f"rows_json: {json.dumps(limited, ensure_ascii=False)}"
    )
    return generate_valera_reply(summarizer_prompt)


def looks_like_expense_chart_request(text: str) -> bool:
    q = (text or "").lower()
    return (
        "графік" in q
        and any(k in q for k in ("витрат", "расход", "бюджет", "видат"))
    )


def generate_monthly_expense_chart() -> tuple[Path | None, str]:
    """Побудувати png-графік витрат за поточний місяць."""
    data = journals_store.monthly_budget_expense_by_category(
        datetime.now().year,
        datetime.now().month,
    )
    if not data:
        return None, "За поточний місяць ще немає витрат у Бюджеті."
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except Exception as e:
        return None, f"matplotlib недоступний: {e}"

    categories = [d["category"] for d in data]
    totals = [float(d["total"]) for d in data]
    fig, ax = plt.subplots(figsize=(10, 5))
    bars = ax.bar(categories, totals)
    ax.set_title("Витрати за поточний місяць (Бюджет)")
    ax.set_ylabel("грн")
    ax.set_xlabel("Категорія")
    ax.tick_params(axis="x", rotation=30)
    ax.grid(axis="y", linestyle="--", alpha=0.3)
    for b, v in zip(bars, totals):
        ax.text(b.get_x() + b.get_width() / 2, b.get_height(), f"{v:.0f}", ha="center", va="bottom")
    fig.tight_layout()
    out = Path(tempfile.gettempdir()) / f"journal_expenses_{datetime.now().strftime('%Y%m%d_%H%M%S')}.png"
    fig.savefig(out, dpi=140)
    plt.close(fig)
    return out, "Графік готовий."


def locate_file_by_name(name_part: str) -> Path | None:
    needle = name_part.strip().lower()
    if not needle:
        return None
    roots = [Path(NOTES_DIR), Path(NEXTCLOUD_USER_FILES_ROOT)]
    roots.extend(Path(p) for p in TORRENT_DESTINATIONS.values())
    for root in roots:
        if not root.exists():
            continue
        for p in root.rglob("*"):
            if not p.is_file():
                continue
            if needle in p.name.lower():
                return p
    return None


def bytes_to_human(n: int) -> str:
    size = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024.0 or unit == "TB":
            return f"{size:.1f} {unit}"
        size /= 1024.0
    return f"{n} B"


def ensure_low_ram_protection() -> list[str]:
    notes: list[str] = []
    free_mb = int(psutil.virtual_memory().available / (1024 * 1024))
    notes.append(f"Вільна RAM: {free_mb} МБ")
    if free_mb >= LOW_RAM_THRESHOLD_MB:
        notes.append("RAM достатньо, swap/zram не змінювався.")
        return notes

    swap_total_mb = int(psutil.swap_memory().total / (1024 * 1024))
    if swap_total_mb >= 4096:
        notes.append("Swap вже налаштований, додаткових дій не потрібно.")
        return notes

    zram_conf = Path("/etc/default/zramswap")
    if zram_conf.exists():
        ok, out = _run_command(["sudo", "systemctl", "restart", "zramswap.service"])
        notes.append("ZRAM restart: " + ("OK" if ok else out[:180]))
        return notes

    swap_file = Path(SWAPFILE_PATH)
    if not swap_file.exists():
        _run_command(["sudo", "fallocate", "-l", f"{SWAPFILE_SIZE_GB}G", SWAPFILE_PATH])
        _run_command(["sudo", "chmod", "600", SWAPFILE_PATH])
        _run_command(["sudo", "mkswap", SWAPFILE_PATH])
    ok, out = _run_command(["sudo", "swapon", SWAPFILE_PATH])
    notes.append("SWAP файл: " + ("OK" if ok else out[:180]))
    return notes


def _try_install_apt_packages(packages: list[str]) -> list[str]:
    if not packages:
        return []
    outputs = []
    _run_command(["sudo", "apt-get", "update"], timeout=300)
    ok, out = _run_command(["sudo", "apt-get", "install", "-y", *packages], timeout=900)
    outputs.append("apt install: " + ("OK" if ok else out[:220]))
    return outputs


def ensure_runtime_dependencies() -> list[str]:
    global _last_autoinstall_ts
    now = time.time()
    logs: list[str] = []

    if now - _last_autoinstall_ts < _AUTOINSTALL_COOLDOWN_SEC:
        logs.append("Автовстановлення пропущено (cooldown).")
        return logs
    _last_autoinstall_ts = now

    missing_apt: list[str] = []
    if shutil.which("arp-scan") is None:
        missing_apt.append("arp-scan")
    if missing_apt:
        logs.extend(_try_install_apt_packages(missing_apt))
    else:
        logs.append("APT залежності присутні.")

    logs.append("ШІ Валєра: Gemini API (Ollama не потрібен).")

    pip_missing = []
    try:
        import psutil  # noqa: F401
    except Exception:
        pip_missing.append("psutil")
    if pip_missing:
        ok, out = _run_command(
            [sys.executable, "-m", "pip", "install", *pip_missing],
            timeout=600,
        )
        logs.append("pip install: " + ("OK" if ok else out[:220]))
    else:
        logs.append("Python залежності присутні.")

    logs.extend(ensure_low_ram_protection())
    return logs


def check_gemini_ready() -> tuple[bool, str]:
    try:
        from system.gemini_valera import check_gemini_ready as _chk

        return _chk()
    except ImportError as e:
        return (
            False,
            f"Немає пакета google-generativeai ({e}). "
            "Виконай: venv/bin/pip install google-generativeai",
        )


def is_valera_enabled() -> bool:
    p = Path(VALERA_ENABLED_FILE)
    try:
        if not p.exists():
            return False
        return p.read_text(encoding="utf-8").strip() == "1"
    except OSError:
        return False


def set_valera_enabled(enabled: bool) -> bool:
    p = Path(VALERA_ENABLED_FILE)
    try:
        p.write_text("1" if enabled else "0", encoding="utf-8")
        return True
    except OSError:
        return False
