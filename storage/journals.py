# -*- coding: utf-8 -*-
from __future__ import annotations

import re
import sqlite3
import shutil
import hashlib
from datetime import datetime
from pathlib import Path
from typing import Any

from config import DATA_JOURNALS_DIR

_DB_DIR = Path(DATA_JOURNALS_DIR)
_DB_PATH = _DB_DIR / "journals.db"
_LEGACY_DB_PATH = Path(__file__).resolve().parents[1] / "journals.db"
_REGISTRY = "_journals_registry"
_UI_SETTINGS = "ui_settings"
_SAFE_NAME_RE = re.compile(r"^[\w\-\s]{1,64}$", re.UNICODE)


def db_path() -> Path:
    return _DB_PATH


def reset_db_files() -> None:
    """Видалити journals.db і sidecar-файли SQLite."""
    for p in (_DB_PATH, _DB_PATH.with_suffix(".db-wal"), _DB_PATH.with_suffix(".db-shm")):
        try:
            p.unlink(missing_ok=True)
        except OSError:
            pass


def _connect_db() -> sqlite3.Connection:
    conn = sqlite3.connect(_DB_PATH, timeout=30)
    conn.execute("PRAGMA busy_timeout=30000;")
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    return conn


def _quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _normalize_journal_name(name: str) -> str:
    clean = (name or "").strip()
    if not clean:
        raise ValueError("Порожня назва журналу")
    if clean.lower().startswith("sqlite_") or clean.startswith("_"):
        raise ValueError("Недозволена назва журналу")
    if not _SAFE_NAME_RE.fullmatch(clean):
        raise ValueError("Назва має бути 1-64 символи: літери/цифри/пробіл/-/_")
    return clean


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name = ?",
        (table_name,),
    ).fetchone()
    return bool(row)


def _is_system_name(name: str) -> bool:
    low = (name or "").strip().lower()
    return (
        not low
        or low.startswith("_")
        or low.startswith("sqlite_")
        or low.startswith("journal_")
        or low in {"_journals_registry", "ui_settings"}
    )


def _ensure_registry(conn: sqlite3.Connection) -> None:
    conn.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {_REGISTRY} (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            created_at TEXT NOT NULL
        )
        """
    )


def _cleanup_registry(conn: sqlite3.Connection) -> None:
    conn.execute(
        f"DELETE FROM {_REGISTRY} WHERE name LIKE '_%' OR name LIKE 'sqlite_%' OR name LIKE 'journal_%'"
    )


def _ensure_ui_settings_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {_UI_SETTINGS} (
            key TEXT PRIMARY KEY NOT NULL,
            value TEXT NOT NULL
        )
        """
    )


def ui_settings_get_all() -> dict[str, str]:
    """Ключі/значення UI (HataOS), БД journals.db."""
    ensure_journals_db()
    with _connect_db() as conn:
        _ensure_ui_settings_table(conn)
        rows = conn.execute(
            f"SELECT key, value FROM {_UI_SETTINGS}"
        ).fetchall()
    return {str(k): str(v) for k, v in rows}


def ui_settings_get(key: str) -> str | None:
    ensure_journals_db()
    k = (key or "").strip()
    if not k:
        return None
    with _connect_db() as conn:
        _ensure_ui_settings_table(conn)
        row = conn.execute(
            f"SELECT value FROM {_UI_SETTINGS} WHERE key = ?",
            (k,),
        ).fetchone()
    return None if not row else str(row[0])


def ui_settings_set(key: str, value: str) -> None:
    ensure_journals_db()
    k = (key or "").strip()
    if not k:
        raise ValueError("Порожній ключ ui_settings")
    with _connect_db() as conn:
        _ensure_ui_settings_table(conn)
        conn.execute(
            f"""
            INSERT INTO {_UI_SETTINGS} (key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (k, value),
        )
        conn.commit()


def ui_settings_set_many(updates: dict[str, str]) -> None:
    if not updates:
        return
    ensure_journals_db()
    with _connect_db() as conn:
        _ensure_ui_settings_table(conn)
        for k, v in updates.items():
            key = (k or "").strip()
            if not key:
                continue
            conn.execute(
                f"""
                INSERT INTO {_UI_SETTINGS} (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key, v),
            )
        conn.commit()


def sync_registry_with_db() -> None:
    """Двостороння синхронізація: таблиці <-> _journals_registry."""
    ensure_journals_db()
    with _connect_db() as conn:
        _ensure_registry(conn)
        _cleanup_registry(conn)
        table_rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
        tables = {
            str(r[0]) for r in table_rows if not _is_system_name(str(r[0]))
        }
        reg_rows = conn.execute(
            f"SELECT id, name FROM {_REGISTRY}"
        ).fetchall()
        reg_names = {
            str(r[1]) for r in reg_rows if not _is_system_name(str(r[1]))
        }

        # a/b) Таблиця є, у реєстрі нема -> додаємо.
        for tname in sorted(tables):
            conn.execute(
                f"INSERT OR IGNORE INTO {_REGISTRY} (name, created_at) VALUES (?, ?)",
                (tname, datetime.now().isoformat(timespec="seconds")),
            )

        # c) У реєстрі є, таблиці нема -> видаляємо запис.
        stale = reg_names - tables
        for rname in stale:
            conn.execute(
                f"DELETE FROM {_REGISTRY} WHERE name = ?",
                (rname,),
            )
        conn.commit()


def journal_delete_token(name: str) -> str:
    clean = _normalize_journal_name(name)
    return hashlib.sha1(clean.encode("utf-8")).hexdigest()[:12]


def _create_journal_table(conn: sqlite3.Connection, journal_name: str) -> None:
    qn = _quote_ident(journal_name)
    conn.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {qn} (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            date TEXT NOT NULL,
            amount REAL NOT NULL,
            description TEXT NOT NULL,
            category TEXT NOT NULL,
            metadata TEXT NOT NULL DEFAULT '{{}}'
        )
        """
    )
    conn.execute(
        f"CREATE INDEX IF NOT EXISTS idx_{journal_name.replace(' ', '_')}_date ON {qn} (date)"
    )
    conn.execute(
        f"CREATE INDEX IF NOT EXISTS idx_{journal_name.replace(' ', '_')}_category ON {qn} (category)"
    )


def _register_if_missing(conn: sqlite3.Connection, name: str) -> None:
    conn.execute(
        f"""
        INSERT OR IGNORE INTO {_REGISTRY} (name, created_at)
        VALUES (?, ?)
        """,
        (name, datetime.now().isoformat(timespec="seconds")),
    )


def create_new_journal(name: str) -> str:
    ensure_journals_db()
    journal_name = _normalize_journal_name(name)
    with _connect_db() as conn:
        _ensure_registry(conn)
        _create_journal_table(conn, journal_name)
        _register_if_missing(conn, journal_name)
    return journal_name


def delete_journal(name: str) -> bool:
    ensure_journals_db()
    journal_name = _normalize_journal_name(name)
    if journal_name.lower() == "бюджет":
        return False
    with _connect_db() as conn:
        qn = _quote_ident(journal_name)
        conn.execute(f"DROP TABLE IF EXISTS {qn}")
        conn.commit()
        conn.execute(f"DELETE FROM {_REGISTRY} WHERE name = ?", (journal_name,))
        conn.commit()
    return True


def delete_journal_by_id(journal_id: int) -> str:
    ensure_journals_db()
    with _connect_db() as conn:
        row = conn.execute(
            f"SELECT name FROM {_REGISTRY} WHERE id = ?",
            (int(journal_id),),
        ).fetchone()
        if not row:
            raise ValueError("Журнал не знайдено")
        name = str(row[0])
        # Пряме видалення без складної додаткової логіки.
        qn = _quote_ident(name)
        conn.execute(f"DROP TABLE IF EXISTS {qn}")
        conn.commit()
        conn.execute(f"DELETE FROM {_REGISTRY} WHERE id = ?", (int(journal_id),))
        conn.commit()
        return name


def ensure_journals_db() -> None:
    _DB_DIR.mkdir(parents=True, exist_ok=True)
    if not _DB_PATH.exists() and _LEGACY_DB_PATH.exists():
        shutil.copy2(_LEGACY_DB_PATH, _DB_PATH)
    with _connect_db() as conn:
        _ensure_registry(conn)
        _cleanup_registry(conn)
        # Чистий старт: за замовчуванням лише Бюджет.
        for default_name in ("Бюджет",):
            _create_journal_table(conn, default_name)
            _register_if_missing(conn, default_name)
        _ensure_ui_settings_table(conn)
        conn.commit()


def list_journals() -> list[dict[str, Any]]:
    with _connect_db() as conn:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name ASC"
        ).fetchall()
    out: list[dict[str, Any]] = []
    idx = 1
    for r in rows:
        name = str(r[0])
        if _is_system_name(name):
            continue
        out.append({"id": idx, "name": name})
        idx += 1
    return out


def _list_journal_names_conn(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name ASC"
    ).fetchall()
    return [str(r[0]) for r in rows if not _is_system_name(str(r[0]))]


def list_journals_with_counts() -> list[dict[str, Any]]:
    ensure_journals_db()
    with _connect_db() as conn:
        out: list[dict[str, Any]] = []
        idx = 1
        for name in _list_journal_names_conn(conn):
            qn = _quote_ident(name)
            row = conn.execute(f"SELECT COUNT(*) FROM {qn}").fetchone()
            out.append(
                {
                    "id": idx,
                    "name": name,
                    "entries_count": int(row[0]) if row else 0,
                }
            )
            idx += 1
    return out


def get_journal_name_by_delete_token(token: str) -> str | None:
    tok = (token or "").strip().lower()
    if not tok:
        return None
    for item in list_journals():
        name = str(item["name"])
        if journal_delete_token(name) == tok:
            return name
    return None


def has_journal(name: str) -> bool:
    clean = _normalize_journal_name(name)
    with _connect_db() as conn:
        return _table_exists(conn, clean)


def get_journal_by_id(journal_id: int) -> dict[str, Any] | None:
    sync_registry_with_db()
    with _connect_db() as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            f"SELECT id, name FROM {_REGISTRY} WHERE id = ?",
            (int(journal_id),),
        ).fetchone()
    if not row:
        return None
    name = str(row["name"])
    if _is_system_name(name):
        return None
    return {"id": int(row["id"]), "name": name}


def get_journal_name_by_id(journal_id: int) -> str:
    ensure_journals_db()
    with _connect_db() as conn:
        row = conn.execute(
            f"SELECT name FROM {_REGISTRY} WHERE id = ?",
            (int(journal_id),),
        ).fetchone()
    if not row:
        raise ValueError("Невідомий журнал")
    return str(row[0])


def _iso_now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def add_entry(
    journal_name: str,
    *,
    amount: float,
    description: str,
    category: str = "",
    date_iso: str | None = None,
    metadata: str = "{}",
) -> int:
    ensure_journals_db()
    table = _normalize_journal_name(journal_name)
    clean_desc = (description or "").strip()
    clean_cat = (category or "").strip() or "general"
    when = (date_iso or "").strip() or _iso_now()
    with _connect_db() as conn:
        _create_journal_table(conn, table)
        _register_if_missing(conn, table)
        qn = _quote_ident(table)
        cur = conn.execute(
            f"""
            INSERT INTO {qn} (date, amount, description, category, metadata)
            VALUES (?, ?, ?, ?, ?)
            """,
            (when, float(amount), clean_desc, clean_cat, metadata),
        )
        return int(cur.lastrowid)


def search_entries(query: str, limit: int = 30) -> list[dict[str, Any]]:
    ensure_journals_db()
    q = f"%{(query or '').strip()}%"
    out: list[dict[str, Any]] = []
    with _connect_db() as conn:
        conn.row_factory = sqlite3.Row
        for name in _list_journal_names_conn(conn):
            qn = _quote_ident(name)
            rows = conn.execute(
                f"""
                SELECT id, date, amount, description, category, metadata
                FROM {qn}
                WHERE description LIKE ? OR category LIKE ? OR date LIKE ?
                ORDER BY date DESC, id DESC
                LIMIT ?
                """,
                (q, q, q, int(limit)),
            ).fetchall()
            for r in rows:
                out.append(
                    {
                        "journal": name,
                        "id": int(r["id"]),
                        "date": str(r["date"]),
                        "amount": float(r["amount"]),
                        "description": str(r["description"]),
                        "category": str(r["category"]),
                        "metadata": str(r["metadata"]),
                    }
                )
    out.sort(key=lambda x: (x["date"], x["id"]), reverse=True)
    return out[:limit]


def latest_entries(journal_name: str, limit: int = 20) -> list[dict[str, Any]]:
    ensure_journals_db()
    table = _normalize_journal_name(journal_name)
    qn = _quote_ident(table)
    with _connect_db() as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            f"""
            SELECT id, date, amount, description, category, metadata
            FROM {qn}
            ORDER BY date DESC, id DESC
            LIMIT ?
            """,
            (int(limit),),
        ).fetchall()
    return [
        {
            "id": int(r["id"]),
            "date": str(r["date"]),
            "amount": float(r["amount"]),
            "description": str(r["description"]),
            "category": str(r["category"]),
            "metadata": str(r["metadata"]),
        }
        for r in rows
    ]


def entries_page(journal_name: str, *, page: int, page_size: int = 10) -> tuple[list[dict[str, Any]], int]:
    ensure_journals_db()
    table = _normalize_journal_name(journal_name)
    qn = _quote_ident(table)
    p = max(int(page), 0)
    ps = max(int(page_size), 1)
    offset = p * ps
    with _connect_db() as conn:
        conn.row_factory = sqlite3.Row
        total = int(conn.execute(f"SELECT COUNT(*) AS c FROM {qn}").fetchone()["c"])
        rows = conn.execute(
            f"""
            SELECT id, date, amount, description, category, metadata
            FROM {qn}
            ORDER BY date DESC, id DESC
            LIMIT ? OFFSET ?
            """,
            (ps, offset),
        ).fetchall()
    out = [
        {
            "id": int(r["id"]),
            "date": str(r["date"]),
            "amount": float(r["amount"]),
            "description": str(r["description"]),
            "category": str(r["category"]),
            "metadata": str(r["metadata"]),
        }
        for r in rows
    ]
    return out, total


def count_entries(journal_name: str) -> int:
    ensure_journals_db()
    table = _normalize_journal_name(journal_name)
    qn = _quote_ident(table)
    with _connect_db() as conn:
        row = conn.execute(f"SELECT COUNT(*) FROM {qn}").fetchone()
    return int(row[0]) if row else 0


def run_readonly_query(sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
    ensure_journals_db()
    raw = (sql or "").strip()
    low = raw.lower()
    if not low.startswith("select "):
        raise ValueError("Дозволені лише SELECT-запити")
    if ";" in raw:
        raise ValueError("Дозволений лише один SQL-запит")
    if any(bad in low for bad in ("pragma ", "attach ", "detach ", "drop ", "alter ")):
        raise ValueError("Недозволена SQL-команда")
    with _connect_db() as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(raw, params).fetchall()
    return [{k: row[k] for k in row.keys()} for row in rows]


def monthly_budget_expense_by_category(year: int, month: int) -> list[dict[str, Any]]:
    ensure_journals_db()
    table = _normalize_journal_name("Бюджет")
    qn = _quote_ident(table)
    ym = f"{int(year):04d}-{int(month):02d}"
    with _connect_db() as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            f"""
            SELECT category, SUM(ABS(amount)) AS total
            FROM {qn}
            WHERE strftime('%Y-%m', date) = ?
              AND amount < 0
            GROUP BY category
            HAVING total > 0
            ORDER BY total DESC
            """,
            (ym,),
        ).fetchall()
    return [
        {
            "category": str(r["category"] or "general"),
            "total": float(r["total"] or 0.0),
        }
        for r in rows
    ]


def monthly_income_expense_totals(year: int, month: int) -> dict[str, float]:
    """Сума доходів(+) і витрат(-) за поточний місяць по всіх журналах."""
    ensure_journals_db()
    ym = f"{int(year):04d}-{int(month):02d}"
    income_total = 0.0
    expense_total = 0.0
    with _connect_db() as conn:
        for name in _list_journal_names_conn(conn):
            qn = _quote_ident(name)
            row = conn.execute(
                f"""
                SELECT
                    COALESCE(SUM(CASE WHEN amount > 0 THEN amount ELSE 0 END), 0) AS income,
                    COALESCE(SUM(CASE WHEN amount < 0 THEN amount ELSE 0 END), 0) AS expense
                FROM {qn}
                WHERE strftime('%Y-%m', date) = ?
                """,
                (ym,),
            ).fetchone()
            if not row:
                continue
            income_total += float(row[0] or 0.0)
            expense_total += float(row[1] or 0.0)
    return {
        "income": income_total,
        "expense": expense_total,
        "balance": income_total + expense_total,
    }


def latest_entries_global(limit: int = 10) -> list[dict[str, Any]]:
    ensure_journals_db()
    out: list[dict[str, Any]] = []
    with _connect_db() as conn:
        conn.row_factory = sqlite3.Row
        for name in _list_journal_names_conn(conn):
            qn = _quote_ident(name)
            rows = conn.execute(
                f"""
                SELECT id, date, amount, description
                FROM {qn}
                ORDER BY date DESC, id DESC
                LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
            for r in rows:
                out.append(
                    {
                        "journal": name,
                        "id": int(r["id"]),
                        "date": str(r["date"]),
                        "amount": float(r["amount"]),
                        "description": str(r["description"]),
                    }
                )
    out.sort(key=lambda x: (x["date"], x["id"]), reverse=True)
    return out[: int(limit)]


def get_entry_by_id(journal_name: str, entry_id: int) -> dict[str, Any] | None:
    ensure_journals_db()
    table = _normalize_journal_name(journal_name)
    qn = _quote_ident(table)
    with _connect_db() as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            f"""
            SELECT id, date, amount, description, category, metadata
            FROM {qn}
            WHERE id = ?
            """,
            (int(entry_id),),
        ).fetchone()
    if not row:
        return None
    return {
        "journal": table,
        "id": int(row["id"]),
        "date": str(row["date"]),
        "amount": float(row["amount"]),
        "description": str(row["description"]),
        "category": str(row["category"]),
        "metadata": str(row["metadata"]),
    }


def delete_entry_by_id(journal_name: str, entry_id: int) -> bool:
    ensure_journals_db()
    table = _normalize_journal_name(journal_name)
    qn = _quote_ident(table)
    with _connect_db() as conn:
        cur = conn.execute(
            f"DELETE FROM {qn} WHERE id = ?",
            (int(entry_id),),
        )
        conn.commit()
    return int(cur.rowcount or 0) > 0

