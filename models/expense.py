# -*- coding: utf-8 -*-
"""
Модель «журналу витрат» у проєкті збігається з журналом SQLite «Бюджет» у
``data/journals/journals.db`` (див. ``storage/journals.py``).

Колонки запису: date, amount, description, category, metadata.
Витрати зберігаються від’ємним ``amount``; доходи — додатним.
"""
from __future__ import annotations

import json
from typing import Any

from storage import journals as journals_store

BUDGET_JOURNAL_NAME = "Бюджет"


def ensure_budget_journal() -> None:
    journals_store.ensure_journals_db()


def add_expense(
    *,
    amount_uah: float,
    category: str,
    description: str,
    metadata_extra: dict[str, Any] | None = None,
) -> int:
    """Додати витрату (amount_uah > 0 → у БД буде -amount_uah)."""
    ensure_budget_journal()
    meta = {"source": "expense_journal"}
    if metadata_extra:
        meta.update(metadata_extra)
    amt = float(amount_uah)
    if amt <= 0:
        raise ValueError("Сума витрати має бути додатною")
    return journals_store.add_entry(
        BUDGET_JOURNAL_NAME,
        amount=-amt,
        description=(description or "").strip(),
        category=(category or "general").strip().lower() or "general",
        metadata=json.dumps(meta, ensure_ascii=False),
    )


def recent_expenses(limit: int = 15) -> list[dict[str, Any]]:
    return journals_store.latest_entries(BUDGET_JOURNAL_NAME, limit=int(limit))
