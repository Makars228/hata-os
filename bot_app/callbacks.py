# -*- coding: utf-8 -*-
import asyncio
import os

from aiogram import F
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
)

from bot_app.auth import is_admin_cq
from bot_app.dispatcher import dp
from bot_app.keyboards import admin_panel_kb, main_menu_kb, services_menu_kb
from system.service_restart import (
    collect_menu_entries,
    invalidate_services_menu_cache,
    parse_service_callback,
    restart_docker_container,
    restart_systemd_unit,
)
from bot_app.handlers_commands import (
    send_downloads_report,
    send_system_status,
    send_torrent_management,
)
from dess_hataos_telegram import fetch_inverter_status_for_admin
from config import HATA_LOCAL_HATAOS_URL, HATAOS_PORT, HOST_IP, TORRENT_ADD_OK_TEXT, TORRENT_DESTINATIONS
from storage.network import resolve_local_access_url
from system.hataos_site_control import (
    start_tunnel,
    stop_tunnel,
    wait_trycloudflare_url_after_start,
)
from integrations.qbittorrent import (
    get_pending_lock,
    get_pending_torrents,
    qbc,
    qm_get_action,
    qm_pop_action,
    torrent_add_ok,
)
@dp.callback_query(F.data.startswith("tr:"))
async def torrents_menu_callback(query: CallbackQuery):
    action = query.data.split(":", 1)[1] if ":" in query.data else ""
    await query.answer()
    uid = query.from_user.id if query.from_user else None
    if action == "dl":
        await send_downloads_report(query.message, menu_user_id=uid)
        return
    if action == "list":
        await send_torrent_management(query.message, menu_user_id=uid)
        return


@dp.callback_query(F.data == "adm:services")
async def adm_services_menu(query: CallbackQuery):
    if not is_admin_cq(query):
        await query.answer("Немає доступу", show_alert=True)
        return
    await query.answer()
    if not collect_menu_entries():
        await query.message.answer(
            "🔄 Сервіси: не знайдено жодного пункту для рестарту.\n\n"
            "Перевір: systemctl, імена в config.DOCKER_CONTAINERS, sudo для бота "
            "(див. коментар на початку system/service_restart.py).",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(
                            text="⬅️ Назад", callback_data="adm:back"
                        )
                    ]
                ]
            ),
        )
        return
    await query.message.answer(
        "🔄 Керування сервісами (лише виявлені на цьому хості):",
        reply_markup=services_menu_kb(),
    )


@dp.callback_query(F.data == "adm:hataos:on")
async def adm_hataos_tunnel_on(query: CallbackQuery):
    if not is_admin_cq(query):
        await query.answer("Немає доступу", show_alert=True)
        return
    await query.answer()
    uid = query.from_user.id if query.from_user else None
    prog = await query.message.answer(
        "⏳ Запускаю Ngrok…",
        reply_markup=main_menu_kb(uid),
    )
    ok, details = await asyncio.to_thread(start_tunnel)
    if not ok:
        body = f"❌ Не вдалося виконати start:\n{(details or '')[:3500]}"
        try:
            await prog.edit_text(body, reply_markup=main_menu_kb(uid))
        except Exception:
            await query.message.answer(body, reply_markup=main_menu_kb(uid))
        return
    await asyncio.sleep(4.0)
    url = await asyncio.to_thread(wait_trycloudflare_url_after_start)
    if url:
        body = f"🔗 Публічне посилання (Ngrok): {url}"
    else:
        body = (
            "❌ Не вдалося отримати URL Ngrok. Перевір NGROK_AUTHTOKEN у .env і "
            "`docker compose logs ngrok`."
        )
    try:
        await prog.edit_text(body, reply_markup=main_menu_kb(uid))
    except Exception:
        await query.message.answer(body, reply_markup=main_menu_kb(uid))


@dp.callback_query(F.data == "adm:hataos:off")
async def adm_hataos_tunnel_off(query: CallbackQuery):
    if not is_admin_cq(query):
        await query.answer("Немає доступу", show_alert=True)
        return
    await query.answer()
    uid = query.from_user.id if query.from_user else None
    prog = await query.message.answer(
        "⏳ Зупиняю тунель…",
        reply_markup=main_menu_kb(uid),
    )
    ok, details = await asyncio.to_thread(stop_tunnel)
    if ok:
        body = "✅ Тунель зупинено, посилання більше не працює."
    else:
        body = f"❌ Не вдалося виконати stop:\n{(details or '')[:3500]}"
    try:
        await prog.edit_text(body, reply_markup=main_menu_kb(uid))
    except Exception:
        await query.message.answer(body, reply_markup=main_menu_kb(uid))


@dp.callback_query(F.data == "adm:localip")
async def adm_local_hataos_url(query: CallbackQuery):
    if not is_admin_cq(query):
        await query.answer("Немає доступу", show_alert=True)
        return
    await query.answer()

    uid = query.from_user.id if query.from_user else None
    resolved, _diag = resolve_local_access_url(
        port=HATAOS_PORT,
        fallback_host_ip=HOST_IP or None,
    )
    url = resolved or HATA_LOCAL_HATAOS_URL or "не визначено"
    if not resolved and _diag:
        print(f"[LOCAL_IP] diagnostic: {_diag}")
    await query.message.answer(
        f"Локальна адреса HataOS: {url}",
        reply_markup=main_menu_kb(uid),
    )


@dp.callback_query(F.data == "adm:status")
async def adm_status_callback(query: CallbackQuery):
    if not is_admin_cq(query):
        await query.answer("Немає доступу", show_alert=True)
        return
    await query.answer()
    uid = query.from_user.id if query.from_user else None
    await send_system_status(query.message, menu_user_id=uid)


@dp.callback_query(F.data == "adm:inverter")
async def adm_inverter_status_callback(query: CallbackQuery):
    if not is_admin_cq(query):
        await query.answer("Немає доступу", show_alert=True)
        return
    await query.answer()
    uid = query.from_user.id if query.from_user else None
    try:
        body = await asyncio.to_thread(fetch_inverter_status_for_admin)
    except Exception as exc:
        body = f"❌ Не вдалося отримати статус інвертора:\n{exc}"
    await query.message.answer(body, reply_markup=main_menu_kb(uid))


@dp.callback_query(F.data == "adm:back")
async def adm_back_callback(query: CallbackQuery):
    if not is_admin_cq(query):
        await query.answer("Немає доступу", show_alert=True)
        return
    await query.answer()
    await query.message.answer(
        "🛠 Панель адміністратора\nОбери дію:",
        reply_markup=admin_panel_kb(),
    )


@dp.callback_query(F.data.startswith("adm:svc:"))
async def adm_service_restart(query: CallbackQuery):
    if not is_admin_cq(query):
        await query.answer("Немає доступу", show_alert=True)
        return
    parsed = parse_service_callback(query.data or "")
    if not parsed:
        await query.answer("Кнопка застаріла. Відкрий Адмін → Сервіси знову.", show_alert=True)
        return
    kind, target = parsed
    await query.answer()
    uid = query.from_user.id if query.from_user else None
    prog = await query.message.answer(
        f"⏳ Виконується перезапуск: {target}…",
        reply_markup=main_menu_kb(uid),
    )
    if kind == "systemd":
        ok, details = await asyncio.to_thread(restart_systemd_unit, target)
    else:
        ok, details = await asyncio.to_thread(restart_docker_container, target)
    invalidate_services_menu_cache()
    if ok:
        body = f"✅ Успішно перезапущено: {target}\n{details}"
    else:
        detail = (details or "")[:3500]
        body = f"❌ Помилка перезапуску: {target}\n{detail}"
    try:
        await prog.edit_text(body, reply_markup=main_menu_kb(uid))
    except Exception:
        try:
            await prog.delete()
        except Exception:
            pass
        await query.message.answer(body, reply_markup=main_menu_kb(uid))


@dp.callback_query(F.data.startswith("qm:"))
async def qb_torrent_manage_callback(query: CallbackQuery):
    parts = query.data.split(":", 2)
    if len(parts) != 3:
        await query.answer()
        return
    _, action, token = parts
    if action not in ("p", "s", "d"):
        await query.answer()
        return
    entry = await qm_get_action(token)
    if not entry:
        await query.answer(
            text="Дія застаріла. Натисни «Torrents» знову.", show_alert=True
        )
        return
    kind, thash = entry
    valid = (
        (action == "p" and kind == "pause")
        or (action == "s" and kind == "start")
        or (action == "d" and kind == "delete")
    )
    if not valid:
        await query.answer(text="Помилка дії.", show_alert=True)
        return
    try:
        if action == "p":
            await asyncio.to_thread(lambda: qbc.torrents_pause(torrent_hashes=thash))
        elif action == "s":
            await asyncio.to_thread(lambda: qbc.torrents_resume(torrent_hashes=thash))
        else:
            await asyncio.to_thread(
                lambda: qbc.torrents_delete(torrent_hashes=thash, delete_files=True)
            )
    except Exception as e:
        await query.answer(text=str(e), show_alert=True)
        return
    await qm_pop_action(token)
    await query.answer()
    try:
        await query.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    uid = query.from_user.id if query.from_user else None
    await query.message.answer("Готово.", reply_markup=main_menu_kb(uid))


@dp.callback_query(F.data.startswith("qb:"))
async def qb_torrent_category_callback(query: CallbackQuery):
    print(f"DEBUG: Button pressed! Data: {query.data}")
    parts = query.data.split(":", 2)
    if len(parts) != 3:
        await query.answer()
        return
    _, cat_key, job_id = parts
    if cat_key not in TORRENT_DESTINATIONS:
        await query.answer()
        return
    pending_lock = get_pending_lock()
    pending = get_pending_torrents()
    async with pending_lock:
        real_path = pending.get(job_id)
    if not real_path or not os.path.isfile(real_path):
        await query.answer()
        try:
            await query.message.edit_text(
                "\u274c Файл торрента більше недоступний. Надішли .torrent ще раз.",
                reply_markup=None,
            )
        except Exception:
            pass
        uid = query.from_user.id if query.from_user else None
        await query.message.answer("Головне меню:", reply_markup=main_menu_kb(uid))
        return
    chosen_path = TORRENT_DESTINATIONS[cat_key]
    # Відповідаємо одразу: qBittorrent може думати довше, ніж живе callback.
    await query.answer("⏳ Додаю в qBittorrent…")
    try:

        def _add():
            size_bytes = os.path.getsize(real_path)
            filename = os.path.basename(real_path)
            print(
                f"[DEBUG] Sending torrent file: {filename}, size: {size_bytes} bytes, "
                f"save_path={chosen_path}, absolute={os.path.isabs(chosen_path)}"
            )
            before_hashes = {
                getattr(t, "hash", "")
                for t in qbc.torrents_info()
                if getattr(t, "hash", "")
            }
            with open(real_path, "rb") as tf:
                torrent_data = tf.read()
                response = qbc.torrents_add(
                    torrent_files=torrent_data,
                    save_path=chosen_path,
                    use_auto_tmm=False,
                )
            print(f"DEBUG: qBit response: {response}")
            after_hashes = {
                getattr(t, "hash", "")
                for t in qbc.torrents_info()
                if getattr(t, "hash", "")
            }
            new_hashes = sorted(after_hashes - before_hashes)
            if new_hashes:
                print(f"[DEBUG] Resuming new torrents: {new_hashes}")
                qbc.torrents_resume(torrent_hashes="|".join(new_hashes))
            else:
                print("[DEBUG] No new torrent hash detected after add")
            return response

        result = await asyncio.to_thread(_add)
    except Exception as e:
        # Alert у Telegram обмежений 200 символами — довга помилка губилась мовчки.
        print(f"[ERROR] qBittorrent add: {e!r}")
        await query.message.answer(
            f"❌ Помилка qBittorrent: {str(e)[:3500]}", parse_mode=None
        )
        return
    if not torrent_add_ok(result):
        await query.message.answer(
            f"❌ qBittorrent повернув: {str(result)[:3500]}", parse_mode=None
        )
        return
    async with pending_lock:
        pending.pop(job_id, None)
    try:
        await query.message.edit_text(TORRENT_ADD_OK_TEXT, reply_markup=None)
    except Exception:
        await query.message.answer(TORRENT_ADD_OK_TEXT)
    uid = query.from_user.id if query.from_user else None
    await query.message.answer("Головне меню:", reply_markup=main_menu_kb(uid))
