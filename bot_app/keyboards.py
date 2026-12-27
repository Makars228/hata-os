# -*- coding: utf-8 -*-
from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)
from config import ADMIN_ID, USER2_ID


def main_menu_kb(user_id: int | None = None) -> ReplyKeyboardMarkup:
    if user_id is None:
        user_id = ADMIN_ID
    is_admin = user_id == ADMIN_ID
    is_user2 = USER2_ID != 0 and user_id == USER2_ID
    if is_user2:
        rows = [
            [KeyboardButton(text="\U0001f4dd Нотатки"), KeyboardButton(text="\u23f0 Нагадування")],
            [KeyboardButton(text="\U0001f4d6 Журнали")],
            [KeyboardButton(text="\U0001f324 Погода"), KeyboardButton(text="🔄 Конвертер")],
        ]
    elif is_admin:
        rows = [
            [
                KeyboardButton(text="\U0001f6e0 Адмін"),
                KeyboardButton(text="\U0001f4e5 Torrents"),
                KeyboardButton(text="\U0001f4d6 Журнали"),
            ],
            [
                KeyboardButton(text="\u23f0 Нагадування"),
                KeyboardButton(text="\U0001f4dd Нотатки"),
                KeyboardButton(text="🚗 Авто"),
            ],
            [
                KeyboardButton(text="\U0001f324 Погода"),
                KeyboardButton(text="🔄 Конвертер"),
            ],
        ]
    else:
        rows = [[KeyboardButton(text="\U0001f324 Погода"), KeyboardButton(text="🔄 Конвертер")]]
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


def admin_panel_kb() -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(text="🤖 Claude", callback_data="adm:claude"),
            InlineKeyboardButton(text="💻 Термінал", callback_data="adm:term"),
        ],
        [
            InlineKeyboardButton(text="\U0001f5a5 Статус сервера", callback_data="adm:status"),
            InlineKeyboardButton(text="🔋 Статус інвертора", callback_data="adm:inverter"),
        ],
        [
            InlineKeyboardButton(
                text="🖥️ Віддалене керування",
                url="https://remotedesktop.google.com/access/",
            )
        ],
        [InlineKeyboardButton(text="🧹 Клінінг компанія", callback_data="adm:clean")],
        [
            InlineKeyboardButton(
                text="▶️ Увімкнути HataOS", callback_data="adm:hataos:on"
            ),
            InlineKeyboardButton(
                text="⏹ Вимкнути HataOS", callback_data="adm:hataos:off"
            ),
        ],
        [InlineKeyboardButton(text="🔄 Сервіси", callback_data="adm:services")],
        [
            InlineKeyboardButton(
                text="\U0001f3e0 Локальна адреса", callback_data="adm:localip"
            )
        ],
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def services_menu_kb() -> InlineKeyboardMarkup:
    from system.service_restart import build_services_menu_markup

    return build_services_menu_markup()


def torrents_menu_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="\U0001f4e5 Завантаження", callback_data="tr:dl")],
            [InlineKeyboardButton(text="\U0001f4ed Список торрентів", callback_data="tr:list")],
        ]
    )
