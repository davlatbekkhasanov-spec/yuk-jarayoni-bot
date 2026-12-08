"""Mas'ul / operator: yuk boshlash, yakunlash, fotolar."""

from __future__ import annotations

import logging

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from callbacks import FinishCb
from config import has_admins, is_admin, railway_setup_hint, settings
from db import (
    abandon_session,
    create_session,
    get_active_session,
    get_latest_open_session,
    get_session,
    list_participants,
    update_session,
)
from hub_live_sync import abandon_stuck_active_yuk
from keyboards import cancel_inline, masul_finish_confirm, masul_main_menu
from roles import can_manage_yuk
from services.group_check import GroupConfigError, group_fix_message, verify_group_access
from services.load_service import publish_final_report, publish_load_to_group, push_live_session_end, refresh_group_status
from states import LoadFinishStates, LoadStartStates
from texts import (
    BTN_HOLAT_ALL,
    BTN_YAKUNLASH_ALL,
    BTN_YUK_KELDI_ALL,
)
from time_util import now_iso
from ui import finish_success, masul_status_panel, photo_prompt, publish_success

router = Router()
log = logging.getLogger(__name__)


def _menu(uid: int, *, can_finish: bool):
    return masul_main_menu(
        can_finish=can_finish,
        show_staff=is_admin(uid),
    )


async def _require_operator(message: Message) -> bool:
    uid = message.from_user.id if message.from_user else None
    if not has_admins():
        if uid:
            await message.answer(railway_setup_hint(uid), parse_mode="HTML")
        return False
    if not can_manage_yuk(uid):
        await message.answer(
            "⚠️ Этот раздел только для <b>ответственного</b>.\n\n"
            "<i>Главный админ добавит вас через «Добавить ответственного». "
            "ID в Railway не нужен.</i>",
            parse_mode="HTML",
        )
        return False
    return True


@router.message(F.text.in_(BTN_YUK_KELDI_ALL), F.chat.type == "private")
async def start_load_flow(message: Message, state: FSMContext) -> None:
    if not await _require_operator(message):
        return

    if not settings()["group_id"]:
        await message.answer(
            "⚠️ <b>GROUP_ID</b> не задан.\n"
            "Возьмите /id в группе и пропишите в Railway Variables.",
            parse_mode="HTML",
        )
        return

    try:
        await verify_group_access(message.bot)
    except GroupConfigError:
        await message.answer(group_fix_message(), parse_mode="HTML")
        return

    abandon_stuck_active_yuk(max_age_hours=6.0)

    blocking = get_latest_open_session()
    if blocking and blocking.get("status") in ("active", "finishing", "draft"):
        st = blocking.get("status")
        sid = blocking.get("id")
        can_finish = st in ("active", "finishing")
        hint = (
            "⚠️ Сначала завершите текущий груз."
            if st == "active"
            else "⚠️ Завершение уже начато — отправьте оставшиеся фото или нажмите «Отмена»."
            if st == "finishing"
            else "⚠️ Предыдущий груз ещё не закрыт — отправьте фото или нажмите «Отмена»."
        )
        await message.answer(
            f"{hint}\n\n🆔 Груз <b>#{sid}</b>",
            parse_mode="HTML",
            reply_markup=_menu(
                message.from_user.id,
                can_finish=can_finish,
            ),
        )
        return

    masul_name = message.from_user.full_name if message.from_user else "Ответственный"
    sid = create_session(
        masul_id=message.from_user.id,
        masul_name=masul_name,
    )
    await state.set_state(LoadStartStates.car_photo)
    await state.update_data(session_id=sid)

    await message.answer(
        photo_prompt(
            1,
            2,
            "🚛 Фото машины",
            "Снимите прибывшую машину так, чтобы она была видна целиком",
        ),
        parse_mode="HTML",
        reply_markup=cancel_inline(),
    )


@router.message(LoadStartStates.car_photo, F.photo, F.chat.type == "private")
async def start_car_photo(message: Message, state: FSMContext) -> None:
    if not await _require_operator(message):
        return
    data = await state.get_data()
    sid = data.get("session_id")
    update_session(sid, car_photo_start=message.photo[-1].file_id)
    await state.set_state(LoadStartStates.extra_photo)
    await message.answer(
        photo_prompt(
            2,
            2,
            "➕ Дополнительное фото",
            "Нужное дополнительное фото (этикетка, документ, состояние груза и т.д.)",
        ),
        parse_mode="HTML",
        reply_markup=cancel_inline(),
    )


@router.message(LoadStartStates.extra_photo, F.photo, F.chat.type == "private")
async def start_extra_photo(message: Message, state: FSMContext, bot: Bot) -> None:
    if not await _require_operator(message):
        return
    data = await state.get_data()
    sid = int(data.get("session_id"))
    update_session(sid, unload_photo_start=message.photo[-1].file_id)

    try:
        await publish_load_to_group(bot, sid)
    except GroupConfigError as e:
        log.warning("publish_load group: %s", e)
        push_live_session_end(sid)
        abandon_session(sid)
        await message.answer(group_fix_message(detail=str(e)), parse_mode="HTML")
        await state.clear()
        return
    except Exception as e:
        log.exception("publish_load")
        push_live_session_end(sid)
        abandon_session(sid)
        await message.answer(
            group_fix_message(detail=str(e)[:200]),
            parse_mode="HTML",
        )
        await state.clear()
        return

    await state.clear()
    uid = message.from_user.id
    await message.answer(
        publish_success(sid),
        parse_mode="HTML",
        reply_markup=_menu(uid, can_finish=True),
    )


@router.message(F.text.in_(BTN_HOLAT_ALL), F.chat.type == "private")
async def status_panel(message: Message) -> None:
    if not await _require_operator(message):
        return
    active = get_active_session()
    parts = list_participants(active["id"]) if active else []
    uid = message.from_user.id
    await message.answer(
        masul_status_panel(active, parts),
        parse_mode="HTML",
        reply_markup=_menu(
            uid,
            can_finish=bool(
                active and active.get("status") in ("active", "finishing")
            ),
        ),
    )


@router.message(F.text.in_(BTN_YAKUNLASH_ALL), F.chat.type == "private")
async def finish_prompt(message: Message, state: FSMContext) -> None:
    if not await _require_operator(message):
        return
    active = get_active_session()
    if not active:
        await message.answer(
            "⚠️ Нет активного груза.",
            reply_markup=_menu(message.from_user.id, can_finish=False),
        )
        return

    status = active.get("status")
    sid = int(active["id"])

    if status == "finishing":
        await state.set_state(
            LoadFinishStates.extra_photo
            if active.get("car_photo_end")
            else LoadFinishStates.car_photo
        )
        await state.update_data(session_id=sid)
        step = 2 if active.get("car_photo_end") else 1
        await message.answer(
            f"🏁 <b>Груз #{sid}</b> — завершение продолжается ({step}/2)\n\n"
            "Отправьте оставшиеся фото.",
            parse_mode="HTML",
            reply_markup=cancel_inline(),
        )
        return

    if status != "active":
        await message.answer(
            "⚠️ Нет активного груза.",
            reply_markup=_menu(message.from_user.id, can_finish=False),
        )
        return

    parts = list_participants(sid)
    await message.answer(
        f"🏁 <b>Завершить груз #{sid}?</b>\n\n"
        f"👷 Участников: <b>{len(parts)}</b>\n\n"
        "После подтверждения — машина + доп. фото и <b>отчёт</b>.",
        parse_mode="HTML",
        reply_markup=masul_finish_confirm(sid),
    )


@router.callback_query(FinishCb.filter(F.confirm == 1))
async def finish_confirmed(
    callback: CallbackQuery, callback_data: FinishCb, state: FSMContext, bot: Bot
) -> None:
    if not can_manage_yuk(callback.from_user.id):
        await callback.answer("Только для ответственного", show_alert=True)
        return

    session = get_session(callback_data.session_id)
    if not session or session.get("status") != "active":
        await callback.answer("Сессия не найдена", show_alert=True)
        return

    update_session(callback_data.session_id, status="finishing")
    await refresh_group_status(bot, callback_data.session_id, phase="finishing")

    await callback.message.edit_text(
        "🏁 <b>Завершение начато</b>",
        parse_mode="HTML",
    )
    await state.set_state(LoadFinishStates.car_photo)
    await state.update_data(session_id=callback_data.session_id)
    await callback.message.answer(
        photo_prompt(1, 2, "🚛 Машина — финал", "Состояние машины после разгрузки"),
        parse_mode="HTML",
        reply_markup=cancel_inline(),
    )
    await callback.answer()


@router.callback_query(FinishCb.filter(F.confirm == 0))
async def finish_cancel(callback: CallbackQuery) -> None:
    await callback.message.edit_text("↩️ Завершение отменено.", parse_mode="HTML")
    await callback.answer()


@router.message(LoadFinishStates.car_photo, F.photo, F.chat.type == "private")
async def finish_car_photo(message: Message, state: FSMContext) -> None:
    if not await _require_operator(message):
        return
    data = await state.get_data()
    sid = data.get("session_id")
    update_session(sid, car_photo_end=message.photo[-1].file_id)
    await state.set_state(LoadFinishStates.extra_photo)
    await message.answer(
        photo_prompt(2, 2, "➕ Доп. фото — финал", "Нужное дополнительное фото"),
        parse_mode="HTML",
        reply_markup=cancel_inline(),
    )


@router.message(LoadFinishStates.extra_photo, F.photo, F.chat.type == "private")
async def finish_extra_photo(message: Message, state: FSMContext, bot: Bot) -> None:
    if not await _require_operator(message):
        return
    data = await state.get_data()
    sid = int(data.get("session_id"))
    unload_id = message.photo[-1].file_id
    update_session(
        sid,
        unload_photo_end=unload_id,
        status="completed",
        finished_at=now_iso(),
    )

    await publish_final_report(bot, sid)
    await state.clear()

    await message.answer(
        finish_success(),
        parse_mode="HTML",
        reply_markup=_menu(message.from_user.id, can_finish=False),
    )


@router.message(LoadStartStates.car_photo)
@router.message(LoadStartStates.extra_photo)
@router.message(LoadFinishStates.car_photo)
@router.message(LoadFinishStates.extra_photo)
async def expect_photo(message: Message) -> None:
    if not await _require_operator(message):
        return
    await message.answer(
        "📸 Пожалуйста, отправьте <b>фото</b> (не документ).",
        parse_mode="HTML",
        reply_markup=cancel_inline(),
    )
