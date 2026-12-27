# -*- coding: utf-8 -*-
from __future__ import annotations

import asyncio
import base64
import json
import re
import tempfile
from datetime import datetime
from pathlib import Path

from aiogram import F
from aiogram.filters import Command
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot_app.dispatcher import dp
from bot_app.keyboards import main_menu_kb
from storage import journals


class JournalStates(StatesGroup):
    waiting_for_entry = State()
    waiting_for_description = State()
    waiting_for_search_query = State()
    waiting_for_create_name = State()


async def _run_db_call(func, *args, timeout_sec: float = 5.0):
    return await asyncio.wait_for(asyncio.to_thread(func, *args), timeout=timeout_sec)


def _journal_menu_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="➕ Додати запис", callback_data="jr:add")],
            [InlineKeyboardButton(text="📂 Мої журнали", callback_data="jr:list")],
            [InlineKeyboardButton(text="➕ Створити журнал", callback_data="jr:new")],
            [InlineKeyboardButton(text="🗑️ Видалити журнал", callback_data="jr:del:list")],
            [InlineKeyboardButton(text="📊 Аналітика/Звіти", callback_data="jr:report")],
            [InlineKeyboardButton(text="🕘 Останні записи", callback_data="jr:last")],
            [InlineKeyboardButton(text="🔍 Пошук", callback_data="jr:search")],
        ]
    )


def _journal_pick_kb() -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for item in journals.list_journals():
        name = str(item["name"])
        rows.append([InlineKeyboardButton(text=name, callback_data=f"jr:pickn:{_enc_name(name)}")])
    rows.append([InlineKeyboardButton(text="❌ Скасувати", callback_data="jr:cancel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _journal_list_kb() -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for item in journals.list_journals():
        name = str(item["name"])
        rows.append([InlineKeyboardButton(text=name, callback_data=f"jr:viewn:{_enc_name(name)}:0")])
    rows.append([InlineKeyboardButton(text="❌ Скасувати", callback_data="jr:cancel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _fmt_amount(v: float) -> str:
    if float(v).is_integer():
        return str(int(v))
    return f"{v:.2f}"


def _fmt_signed(v: float) -> str:
    raw = _fmt_amount(abs(v))
    return f"+{raw}" if v >= 0 else f"-{raw}"


def _month_title(dt: datetime) -> str:
    months = {
        1: "січень",
        2: "лютий",
        3: "березень",
        4: "квітень",
        5: "травень",
        6: "червень",
        7: "липень",
        8: "серпень",
        9: "вересень",
        10: "жовтень",
        11: "листопад",
        12: "грудень",
    }
    return f"{months[dt.month]} {dt.year}"


def _enc_name(name: str) -> str:
    return base64.urlsafe_b64encode(name.encode("utf-8")).decode("ascii").rstrip("=")


def _dec_name(payload: str) -> str:
    pad = "=" * (-len(payload) % 4)
    return base64.urlsafe_b64decode((payload + pad).encode("ascii")).decode("utf-8")


def _journal_page_kb(journal_name: str, page: int, total: int, page_size: int = 10) -> InlineKeyboardMarkup:
    enc = _enc_name(journal_name)
    total_pages = max(1, (total + page_size - 1) // page_size)
    rows: list[list[InlineKeyboardButton]] = []
    nav: list[InlineKeyboardButton] = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="⬅️ Назад", callback_data=f"jr:viewn:{enc}:{page-1}"))
    if page < total_pages - 1:
        nav.append(InlineKeyboardButton(text="Вперед ➡️", callback_data=f"jr:viewn:{enc}:{page+1}"))
    if nav:
        rows.append(nav)
    rows.append([InlineKeyboardButton(text="📂 Експорт у Excel", callback_data=f"jr:expn:{enc}")])
    rows.append([InlineKeyboardButton(text="↩️ До журналів", callback_data="jr:list")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _last_entries_kb(rows: list[dict[str, object]]) -> InlineKeyboardMarkup:
    buttons: list[list[InlineKeyboardButton]] = []
    for r in rows:
        journal = str(r["journal"])
        rid = int(r["id"])
        token = _enc_name(journal)
        buttons.append(
            [
                InlineKeyboardButton(
                    text=f"🗑 Видалити {rid}",
                    callback_data=f"jr:edel:{token}:{rid}",
                )
            ]
        )
    buttons.append([InlineKeyboardButton(text="↩️ До журналів", callback_data="jr:list")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


async def _send_last_entries(message: Message) -> None:
    rows = journals.latest_entries_global(limit=10)
    if not rows:
        await message.answer("Останніх записів поки немає.", reply_markup=_journal_menu_kb())
        return
    lines = ["🕘 Останні записи:", ""]
    for r in rows:
        lines.append(
            f"ID: {r['id']} | {str(r['date'])[:10]} | {_fmt_signed(float(r['amount']))} грн | {r['description']}"
        )
    await message.answer("\n".join(lines), reply_markup=_last_entries_kb(rows))


@dp.message(F.text == "\U0001f4d6 Журнали")
async def journals_entry(message: Message, state: FSMContext):
    await state.clear()
    try:
        await _run_db_call(journals.ensure_journals_db)
    except TimeoutError:
        print("DEBUG: journals_entry timeout > 5s while opening DB")
        await message.answer("Помилка бази даних")
        return
    except Exception as e:
        print(f"DEBUG: journals_entry DB error: {e!r}")
        await message.answer("Помилка бази даних")
        return
    await message.answer("📒 <b>Smart Journals</b>\nОбери дію:", parse_mode="HTML", reply_markup=_journal_menu_kb())


@dp.message(Command("last"))
async def journals_last_command(message: Message, state: FSMContext):
    await state.clear()
    await _send_last_entries(message)


@dp.callback_query(F.data == "jr:cancel")
async def journals_cancel(query: CallbackQuery, state: FSMContext):
    await query.answer()
    await state.clear()
    await query.message.answer("Режим журналів вимкнено.", reply_markup=main_menu_kb(query.from_user.id if query.from_user else None))


@dp.callback_query(F.data == "jr:add")
async def journals_add_start(query: CallbackQuery, state: FSMContext):
    await query.answer()
    await state.set_state(JournalStates.waiting_for_entry)
    await state.update_data(jr_selected=None, jr_pending=None)
    await query.message.answer(
        "Ок, обери журнал для запису:",
        reply_markup=_journal_pick_kb(),
    )


@dp.callback_query(F.data.startswith("jr:pickn:"))
async def journals_pick_target(query: CallbackQuery, state: FSMContext):
    await query.answer()
    payload = query.data.split(":", 2)[2]
    try:
        journal_name = _dec_name(payload)
        if not journals.has_journal(journal_name):
            raise ValueError("Журнал не існує")
    except Exception:
        await query.message.answer("❌ Невідомий журнал.")
        return
    await state.set_state(JournalStates.waiting_for_entry)
    await state.update_data(jr_selected=journal_name, jr_pending=None)
    await query.message.answer(
        f"📝 Журнал: <b>{journal_name}</b>\n"
        "Надішли текстом запис або фото чека.\n"
        "Приклад тексту: <code>1200 пальне 2026-04-17</code>",
        parse_mode="HTML",
        reply_markup=_journal_menu_kb(),
    )


@dp.callback_query(F.data.startswith("jr:viewn:"))
async def journals_view_page(query: CallbackQuery, state: FSMContext):
    await query.answer("Зачекайте, завантажую...")
    await state.clear()
    parts = query.data.split(":")
    if len(parts) != 4:
        return
    payload = parts[2]
    page = max(int(parts[3]), 0)
    try:
        journal_name = _dec_name(payload)
        if not journals.has_journal(journal_name):
            raise ValueError("Журнал не існує")
    except Exception:
        await query.message.answer("❌ Невідомий журнал.")
        return
    rows, total = journals.entries_page(journal_name, page=page, page_size=10)
    total_pages = max(1, (total + 9) // 10)
    lines = [f"📂 <b>{journal_name}</b> • Сторінка {page + 1}/{total_pages}", ""]
    if not rows:
        lines.append("Записів поки немає.")
    else:
        for r in rows:
            lines.append(f"[{r['date'][:10]}] | {_fmt_amount(float(r['amount']))} грн | {r['description']}")
    await query.message.answer(
        "\n".join(lines),
        parse_mode="HTML",
        reply_markup=_journal_page_kb(journal_name, page, total),
    )


@dp.callback_query(F.data.startswith("jr:expn:"))
async def journals_export(query: CallbackQuery, state: FSMContext):
    await query.answer("Зачекайте, завантажую...")
    await state.clear()
    payload = query.data.split(":", 2)[2]
    try:
        journal_name = _dec_name(payload)
        if not journals.has_journal(journal_name):
            raise ValueError("Журнал не існує")
    except Exception:
        await query.message.answer("❌ Невідомий журнал.")
        return
    rows = journals.latest_entries(journal_name, limit=100000)
    safe_name = re.sub(r"[^\w\-]+", "_", journal_name)
    tmp_xlsx = Path(tempfile.gettempdir()) / f"journal_{safe_name}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
    try:
        import pandas as pd
        df = pd.DataFrame(
            [
                {
                    "ID": r["id"],
                    "Дата": r["date"],
                    "Сума (грн)": r["amount"],
                    "Опис": r["description"],
                    "Категорія": r["category"],
                    "Meta": r["metadata"],
                }
                for r in reversed(rows)
            ]
        )
        with pd.ExcelWriter(tmp_xlsx, engine="openpyxl") as writer:
            df.to_excel(writer, index=False, sheet_name="Журнал")
            ws = writer.sheets["Журнал"]
            for col_cells in ws.columns:
                max_len = max(len(str(c.value or "")) for c in col_cells)
                ws.column_dimensions[col_cells[0].column_letter].width = min(max(12, max_len + 2), 60)
        await query.message.answer_document(
            FSInputFile(tmp_xlsx, filename=tmp_xlsx.name),
            caption=f"Експорт журналу: {journal_name}",
        )
    except Exception as e:
        await query.message.answer(f"❌ Помилка експорту: {e}")
    finally:
        try:
            tmp_xlsx.unlink(missing_ok=True)
        except OSError:
            pass


def _try_parse_text_entry(raw: str) -> dict[str, str | float]:
    text = (raw or "").strip()
    if not text:
        raise ValueError("Порожній запис")
    date_match = re.search(r"\b(\d{4}-\d{2}-\d{2})\b", text)
    date_iso = date_match.group(1) if date_match else datetime.now().date().isoformat()
    amt_match = re.search(r"([+-]?\d+(?:[.,]\d+)?)", text)
    if not amt_match:
        raise ValueError("Не знайшов суму в тексті")
    amount = float(amt_match.group(1).replace(",", "."))
    cleaned = text
    cleaned = cleaned.replace(amt_match.group(0), "", 1).strip()
    if date_match:
        cleaned = cleaned.replace(date_match.group(1), "", 1).strip()
    parts = cleaned.split(maxsplit=1)
    category = parts[0].strip().lower() if parts else "general"
    description = cleaned if cleaned else ""
    return {
        "date": f"{date_iso}T00:00:00",
        "amount": amount,
        "category": category or "general",
        "description": description,
    }


@dp.message(StateFilter(JournalStates.waiting_for_entry), F.text)
async def journals_entry_text(message: Message, state: FSMContext):
    data = await state.get_data()
    selected = data.get("jr_selected")
    if not selected:
        await message.answer("Спочатку обери журнал кнопкою «➕ Додати запис».", reply_markup=_journal_pick_kb())
        return
    try:
        parsed = _try_parse_text_entry(message.text or "")
    except ValueError as e:
        await message.answer(f"⚠️ {e}")
        return
    if not parsed["description"]:
        await state.set_state(JournalStates.waiting_for_description)
        await state.update_data(jr_pending=parsed)
        await message.answer("Введи короткий опис запису (сума і дата вже зчитані).")
        return
    rid = journals.add_entry(
        selected,
        amount=float(parsed["amount"]),
        description=str(parsed["description"]),
        category=str(parsed["category"]),
        date_iso=str(parsed["date"]),
        metadata=json.dumps({"source": "text"}, ensure_ascii=False),
    )
    await state.clear()
    await message.answer(
        f"✅ Записано: {_fmt_signed(float(parsed['amount']))} грн (ID {rid})",
        reply_markup=main_menu_kb(message.from_user.id if message.from_user else None),
    )


@dp.message(StateFilter(JournalStates.waiting_for_description), F.text)
async def journals_description_fill(message: Message, state: FSMContext):
    data = await state.get_data()
    selected = data.get("jr_selected")
    pending = data.get("jr_pending") or {}
    if not selected:
        await state.clear()
        await message.answer("Сесія зникла, відкрий Журнали ще раз.", reply_markup=main_menu_kb(message.from_user.id if message.from_user else None))
        return
    description = (message.text or "").strip()
    if not description:
        await message.answer("Опис не може бути порожнім.")
        return
    rid = journals.add_entry(
        selected,
        amount=float(pending.get("amount", 0.0)),
        description=description,
        category=str(pending.get("category", "general")),
        date_iso=str(pending.get("date", "")),
        metadata=json.dumps({"source": "photo_ai+manual_desc"}, ensure_ascii=False),
    )
    amount = float(pending.get("amount", 0.0))
    await state.clear()
    await message.answer(
        f"✅ Записано: {_fmt_signed(amount)} грн (ID {rid}).",
        reply_markup=main_menu_kb(message.from_user.id if message.from_user else None),
    )


@dp.callback_query(F.data == "jr:list")
async def journals_list(query: CallbackQuery, state: FSMContext):
    await query.answer("Зачекайте, завантажую...")
    print("DEBUG: Отримано запит на список журналів")
    await state.clear()
    try:
        items = await _run_db_call(journals.list_journals_with_counts)
    except TimeoutError:
        print("DEBUG: journals_list timeout > 5s")
        await query.message.answer("Помилка бази даних")
        return
    except Exception as e:
        print(f"DEBUG: journals_list DB error: {e!r}")
        await query.message.answer("Помилка бази даних")
        return
    lines = ["📂 Журнали:"]
    for item in items:
        name = str(item["name"])
        cnt = int(item.get("entries_count", 0))
        lines.append(f"• {name} — записів: {cnt}")
    await query.message.answer("\n".join(lines), reply_markup=_journal_list_kb())


@dp.callback_query(F.data == "jr:new")
async def journals_create_start(query: CallbackQuery, state: FSMContext):
    await query.answer()
    journals.sync_registry_with_db()
    await state.set_state(JournalStates.waiting_for_create_name)
    await query.message.answer("➕ Введи назву нового журналу:")


@dp.message(StateFilter(JournalStates.waiting_for_create_name), F.text)
async def journals_create_submit(message: Message, state: FSMContext):
    journals.sync_registry_with_db()
    name = (message.text or "").strip()
    try:
        created = journals.create_new_journal(name)
    except Exception as e:
        await message.answer(f"❌ Не вдалося створити журнал: {e}")
        return
    await state.clear()
    await message.answer(f"✅ Журнал «{created}» створено.", reply_markup=_journal_menu_kb())


def _delete_list_kb() -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for item in journals.list_journals():
        name = str(item["name"])
        rows.append([InlineKeyboardButton(text=f"🗑️ {name}", callback_data=f"jr:deln:{_enc_name(name)}")])
    rows.append([InlineKeyboardButton(text="↩️ Назад", callback_data="jr:list")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


@dp.callback_query(F.data == "jr:del:list")
async def journals_delete_list(query: CallbackQuery, state: FSMContext):
    await query.answer()
    journals.sync_registry_with_db()
    await state.clear()
    await query.message.answer("Оберіть журнал для видалення:", reply_markup=_delete_list_kb())


@dp.callback_query(F.data.startswith("jr:deln:"))
async def journals_delete_ask(query: CallbackQuery, state: FSMContext):
    await query.answer()
    journals.sync_registry_with_db()
    await state.clear()
    token = query.data.split(":", 2)[2]
    try:
        name = _dec_name(token)
    except Exception:
        name = None
    if name and not journals.has_journal(name):
        name = None
    if not name:
        await query.message.answer("ℹ️ Список оновлено, спробуйте ще раз.", reply_markup=_delete_list_kb())
        return
    await state.update_data(jr_delete_name=name)
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ Так, видалити", callback_data=f"jr:del_yes:{token}"),
                InlineKeyboardButton(text="❌ Ні", callback_data="jr:del:list"),
            ]
        ]
    )
    await query.message.answer(f"⚠️ Ви впевнені, що хочете видалити журнал «{name}»?", reply_markup=kb)


@dp.callback_query(F.data.startswith("jr:del_yes:"))
async def journals_delete_confirm(query: CallbackQuery, state: FSMContext):
    await query.answer()
    journals.sync_registry_with_db()
    token = query.data.split(":", 2)[2]
    data = await state.get_data()
    fallback_name = str(data.get("jr_delete_name") or "").strip()
    await state.clear()
    try:
        try:
            name = _dec_name(token)
        except Exception:
            name = ""
        if name and not journals.has_journal(name):
            name = ""
        name = name or fallback_name
        if not name:
            raise ValueError("Журнал не знайдено")
        deleted = journals.delete_journal(name)
        if not deleted:
            raise ValueError("Журнал «Бюджет» видаляти заборонено")
    except Exception as e:
        # fallback: якщо ID зламався/застарів, пробуємо видалення за назвою
        if fallback_name:
            try:
                journals.delete_journal(fallback_name)
                name = fallback_name
            except Exception as e2:
                await query.message.answer(
                    f"❌ Помилка бази: {e2}",
                    reply_markup=_journal_menu_kb(),
                )
                return
        else:
            await query.message.answer(
                f"❌ Помилка бази: {e}",
                reply_markup=_journal_menu_kb(),
            )
            return
    try:
        await query.message.delete()
    except Exception:
        pass
    lines = [f"🗑️ Журнал «{name}» видалено.", "", "📂 Актуальний список журналів:"]
    for item in journals.list_journals_with_counts():
        jname = str(item["name"])
        lines.append(f"• {jname} — {int(item.get('entries_count', 0))} записів")
    await query.message.answer("\n".join(lines), reply_markup=_journal_list_kb())
    await state.clear()


@dp.callback_query(F.data == "jr:search")
async def journals_search_start(query: CallbackQuery, state: FSMContext):
    await query.answer("Зачекайте, завантажую...")
    await state.set_state(JournalStates.waiting_for_search_query)
    await query.message.answer("🔍 Введи фразу для пошуку по всіх журналах:")


@dp.message(StateFilter(JournalStates.waiting_for_search_query), F.text)
async def journals_search_run(message: Message, state: FSMContext):
    q = (message.text or "").strip()
    if not q:
        await message.answer("Порожній запит.")
        return
    rows = journals.search_entries(q, limit=20)
    await state.clear()
    if not rows:
        await message.answer("Нічого не знайдено.", reply_markup=main_menu_kb(message.from_user.id if message.from_user else None))
        return
    out = ["🔎 Результати пошуку:\n"]
    for r in rows[:12]:
        out.append(
            f"[{r['journal']}] {r['date'][:10]} | {r['amount']:.2f} | {r['category']} | {r['description'][:70]}"
        )
    await message.answer("\n".join(out), reply_markup=main_menu_kb(message.from_user.id if message.from_user else None))


@dp.callback_query(F.data == "jr:report")
async def journals_report_start(query: CallbackQuery, state: FSMContext):
    await query.answer("Зачекайте, завантажую...")
    await state.clear()
    await query.message.answer("📊 Формую фінансовий звіт за місяць...")
    now = datetime.now()
    totals = journals.monthly_income_expense_totals(now.year, now.month)
    answer = (
        f"📅 Звіт за {_month_title(now)}:\n"
        f"📥 Дохід: {_fmt_signed(float(totals['income']))} грн\n"
        f"📤 Витрати: {_fmt_signed(float(totals['expense']))} грн\n"
        "---------------------------\n"
        f"💰 Залишок: {_fmt_signed(float(totals['balance']))} грн"
    )
    await query.message.answer(answer, reply_markup=main_menu_kb(query.from_user.id if query.from_user else None))


@dp.callback_query(F.data == "jr:last")
async def journals_last_list(query: CallbackQuery, state: FSMContext):
    await query.answer("Зачекайте, завантажую...")
    await state.clear()
    await _send_last_entries(query.message)


@dp.callback_query(F.data.startswith("jr:edel:"))
async def journals_entry_delete_ask(query: CallbackQuery, state: FSMContext):
    await query.answer()
    parts = query.data.split(":")
    if len(parts) != 4:
        await query.message.answer("❌ Невірні дані видалення.")
        return
    token = parts[2]
    rid = int(parts[3])
    try:
        journal_name = _dec_name(token)
    except Exception:
        await query.message.answer("❌ Невірний журнал.")
        return
    row = journals.get_entry_by_id(journal_name, rid)
    if not row:
        await query.message.answer("❌ Запис не знайдено.")
        return
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ Так", callback_data=f"jr:edel_yes:{token}:{rid}"),
                InlineKeyboardButton(text="❌ Ні", callback_data="jr:last"),
            ]
        ]
    )
    await query.message.answer(
        f"Ви точно хочете видалити запис на {_fmt_signed(float(row['amount']))} грн? (Так/Ні)",
        reply_markup=kb,
    )


@dp.callback_query(F.data.startswith("jr:edel_yes:"))
async def journals_entry_delete_confirm(query: CallbackQuery, state: FSMContext):
    await query.answer()
    await state.clear()
    parts = query.data.split(":")
    if len(parts) != 4:
        await query.message.answer("❌ Невірні дані видалення.")
        return
    token = parts[2]
    rid = int(parts[3])
    try:
        journal_name = _dec_name(token)
    except Exception:
        await query.message.answer("❌ Невірний журнал.")
        return
    ok = journals.delete_entry_by_id(journal_name, rid)
    if not ok:
        await query.message.answer("❌ Запис не знайдено або вже видалений.")
        return
    await query.message.answer(f"Запис №{rid} видалено.")
    await _send_last_entries(query.message)


@dp.message(StateFilter(JournalStates.waiting_for_entry), F.photo)
async def journals_entry_photo(message: Message, state: FSMContext):
    await message.answer(
        "📸 Вибач, фото не приймаю, пиши текстом: 'Журнал: сума коментар'"
    )


@dp.message(
    F.text.regexp(r"^\s*[+-]\d+(?:[.,]\d+)?(?:\s+.+)?$"),
    StateFilter(None),
    ~StateFilter(
        JournalStates.waiting_for_entry,
        JournalStates.waiting_for_description,
        JournalStates.waiting_for_search_query,
    ),
)
async def journals_quick_entry(message: Message, state: FSMContext):
    raw = (message.text or "").strip()
    m = re.match(r"^\s*([+-]\d+(?:[.,]\d+)?)(?:\s+(.+))?$", raw)
    if not m:
        return
    amount = float(m.group(1).replace(",", "."))
    description = (m.group(2) or "").strip()
    if not description:
        await message.answer("Додай короткий опис після суми, напр: -250 кава")
        return
    rid = journals.add_entry(
        "Бюджет",
        amount=amount,
        description=description,
        category=description.split()[0].lower(),
        metadata=json.dumps({"source": "quick_entry"}, ensure_ascii=False),
    )
    await state.clear()
    await message.answer(
        f"✅ Записав у Бюджет: {_fmt_signed(amount)} грн на {description} (ID {rid})",
        reply_markup=main_menu_kb(message.from_user.id if message.from_user else None),
    )


@dp.message(
    F.text.regexp(r"^\s*[^:\n]{1,64}\s*:\s*.+$"),
    StateFilter(None),
    ~StateFilter(
        JournalStates.waiting_for_entry,
        JournalStates.waiting_for_description,
        JournalStates.waiting_for_search_query,
        JournalStates.waiting_for_create_name,
    ),
)
async def journals_named_quick_entry(message: Message, state: FSMContext):
    raw = (message.text or "").strip()
    left, right = raw.split(":", 1)
    journal_name = left.strip()
    payload = right.strip()
    journals_map = {str(x["name"]).casefold(): str(x["name"]) for x in journals.list_journals()}
    target = journals_map.get(journal_name.casefold())
    if not target:
        return
    try:
        parsed = _try_parse_text_entry(payload)
    except Exception:
        await message.answer("⚠️ Не зрозумів формат. Приклад: Бюджет: -250 кава")
        return
    if not parsed["description"]:
        await message.answer("⚠️ Додай опис після суми.")
        return
    rid = journals.add_entry(
        target,
        amount=float(parsed["amount"]),
        description=str(parsed["description"]),
        category=str(parsed["category"]),
        date_iso=str(parsed["date"]),
        metadata=json.dumps({"source": "quick_named"}, ensure_ascii=False),
    )
    await state.clear()
    await message.answer(
        f"✅ Записав у «{target}»: {_fmt_signed(float(parsed['amount']))} грн на {parsed['description']} (ID {rid})",
        reply_markup=main_menu_kb(message.from_user.id if message.from_user else None),
    )

