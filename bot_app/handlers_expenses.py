# -*- coding: utf-8 -*-
from __future__ import annotations

import re
from datetime import datetime

from aiogram import F
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot_app.dispatcher import dp
from bot_app.keyboards import main_menu_kb
from models import expense as expense_model
from storage import journals


class ExpenseStates(StatesGroup):
    waiting_amount = State()
    waiting_category = State()
    waiting_description = State()


def _expense_menu_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="➕ Додати витрату", callback_data="exp:add")],
            [InlineKeyboardButton(text="📊 Звіт за місяць", callback_data="exp:report")],
            [InlineKeyboardButton(text="📋 Останні у Бюджеті", callback_data="exp:last")],
        ]
    )


def _expense_cancel_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="❌ Скасувати", callback_data="exp:cancel")],
        ]
    )


def _month_title(dt: datetime) -> str:
    months = (
        "січень",
        "лютий",
        "березень",
        "квітень",
        "травень",
        "червень",
        "липень",
        "серпень",
        "вересень",
        "жовтень",
        "листопад",
        "грудень",
    )
    return f"{months[dt.month - 1]} {dt.year}"


def _fmt_amount(v: float) -> str:
    if float(v).is_integer():
        return str(int(v))
    return f"{v:.2f}"


@dp.message(F.text == "💸 Журнал витрат")
async def expenses_main(message: Message, state: FSMContext):
    await state.clear()
    expense_model.ensure_budget_journal()
    await message.answer(
        "💸 <b>Журнал витрат</b>\n"
        "Записи зберігаються в журналі «Бюджет» (та сама база, що й у HataOS / «Фінанси»).",
        parse_mode="HTML",
        reply_markup=_expense_menu_kb(),
    )


@dp.callback_query(F.data == "exp:cancel")
async def expenses_cancel(query: CallbackQuery, state: FSMContext):
    await query.answer()
    await state.clear()
    uid = query.from_user.id if query.from_user else None
    await query.message.answer(
        "Скасовано.",
        reply_markup=main_menu_kb(uid),
    )


@dp.callback_query(F.data == "exp:add")
async def expenses_add_start(query: CallbackQuery, state: FSMContext):
    await query.answer()
    await state.set_state(ExpenseStates.waiting_amount)
    await state.update_data(exp_amount=None, exp_category=None)
    await query.message.answer(
        "Введи <b>суму витрати</b> у гривнях (лише додатне число), наприклад: <code>250</code> або <code>199.50</code>",
        parse_mode="HTML",
        reply_markup=_expense_cancel_kb(),
    )


@dp.message(StateFilter(ExpenseStates.waiting_amount), F.text)
async def expenses_amount(message: Message, state: FSMContext):
    raw = (message.text or "").strip().replace(",", ".")
    if not re.fullmatch(r"\d+(?:\.\d+)?", raw):
        await message.answer("⚠️ Надішли суму числом, наприклад 250", reply_markup=_expense_cancel_kb())
        return
    amount = float(raw)
    if amount <= 0:
        await message.answer("⚠️ Сума має бути більша за 0", reply_markup=_expense_cancel_kb())
        return
    await state.update_data(exp_amount=amount)
    await state.set_state(ExpenseStates.waiting_category)
    await message.answer(
        "Введи <b>категорію</b> витрати (коротко), наприклад: <code>продукти</code>, <code>транспорт</code>",
        parse_mode="HTML",
        reply_markup=_expense_cancel_kb(),
    )


@dp.message(StateFilter(ExpenseStates.waiting_category), F.text)
async def expenses_category(message: Message, state: FSMContext):
    cat = (message.text or "").strip()
    if not cat:
        await message.answer("⚠️ Категорія не може бути порожньою", reply_markup=_expense_cancel_kb())
        return
    await state.update_data(exp_category=cat)
    await state.set_state(ExpenseStates.waiting_description)
    await message.answer(
        "Введи <b>опис</b> витрати (що саме купили / за що платили).",
        parse_mode="HTML",
        reply_markup=_expense_cancel_kb(),
    )


@dp.message(StateFilter(ExpenseStates.waiting_description), F.text)
async def expenses_description(message: Message, state: FSMContext):
    desc = (message.text or "").strip()
    if not desc:
        await message.answer("⚠️ Опис не може бути порожнім", reply_markup=_expense_cancel_kb())
        return
    data = await state.get_data()
    amount = float(data.get("exp_amount") or 0.0)
    category = str(data.get("exp_category") or "general")
    uid = message.from_user.id if message.from_user else None
    try:
        rid = expense_model.add_expense(
            amount_uah=amount,
            category=category,
            description=desc,
            metadata_extra={"tg_user_id": uid} if uid else None,
        )
    except ValueError as e:
        await message.answer(f"❌ {e}", reply_markup=_expense_cancel_kb())
        return
    await state.clear()
    await message.answer(
        f"✅ Записано витрату: −{_fmt_amount(amount)} грн\n"
        f"Категорія: {category}\n"
        f"Опис: {desc}\n"
        f"ID: {rid}",
        reply_markup=main_menu_kb(uid),
    )


@dp.callback_query(F.data == "exp:report")
async def expenses_report(query: CallbackQuery, state: FSMContext):
    await query.answer()
    await state.clear()
    now = datetime.now()
    totals = journals.monthly_income_expense_totals(now.year, now.month)
    by_cat = journals.monthly_budget_expense_by_category(now.year, now.month)
    lines = [
        f"📅 {_month_title(now)}",
        f"📥 Дохід: +{_fmt_amount(float(totals['income']))} грн",
        f"📤 Витрати: {_fmt_amount(float(totals['expense']))} грн",
        f"💰 Залишок: {_fmt_amount(float(totals['balance']))} грн",
    ]
    if by_cat:
        lines.append("")
        lines.append("Витрати «Бюджет» по категоріях:")
        for row in by_cat[:20]:
            lines.append(f"• {row['category']}: {_fmt_amount(float(row['total']))} грн")
    uid = query.from_user.id if query.from_user else None
    await query.message.answer("\n".join(lines), reply_markup=main_menu_kb(uid))


@dp.callback_query(F.data == "exp:last")
async def expenses_last(query: CallbackQuery, state: FSMContext):
    await query.answer()
    await state.clear()
    rows = expense_model.recent_expenses(12)
    uid = query.from_user.id if query.from_user else None
    if not rows:
        await query.message.answer("У «Бюджеті» ще немає записів.", reply_markup=main_menu_kb(uid))
        return
    lines = ["📋 Останні записи «Бюджет»:", ""]
    for r in rows:
        lines.append(
            f"{str(r['date'])[:10]} | {_fmt_amount(float(r['amount']))} грн | "
            f"{r['category']} | {r['description'][:60]}"
        )
    await query.message.answer("\n".join(lines), reply_markup=main_menu_kb(uid))
