import secrets
import duplicates
from delivery import broadcast
from contextlib import suppress

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

import keyboards as kb
from handlers.moderation import DENIED, author_locks, deliver_review
from media import screen_photo
from states import Deal, Search
from texts import caption, display, promotion
from compact_posts import compact, clean

router = Router()


async def ask_category(message, state, step):
    prompt = await message.answer("Выбери категорию 👇", reply_markup=kb.categories())
    await state.update_data(category_message=prompt.message_id)
    await state.set_state(step)


@router.callback_query(F.data.startswith("category:"))
async def select_category(callback: CallbackQuery, state: FSMContext, db):
    message = callback.message
    step = await state.get_state()
    key = callback.data.split(":", 1)[1]
    if (step not in (Deal.category.state, Search.category.state)
            or not isinstance(message, Message) or message.chat.id != callback.from_user.id
            or message.message_id != (await state.get_data()).get("category_message")
            or key not in kb.CATEGORIES):
        return await callback.answer("Эта кнопка уже неактуальна")
    label, tag = kb.CATEGORIES[key]
    with suppress(TelegramAPIError):
        await callback.answer()
    await state.update_data(category=tag)
    if step == Deal.category.state:
        await message.answer("В каком районе ловить скидку?", reply_markup=kb.areas)
        await state.set_state(Deal.district)
    else:
        await show_preview(message, state, db, Search.preview, user=callback.from_user)
    with suppress(TelegramAPIError):
        await message.edit_text(f"Категория: {label}")


async def show_preview(message, state, db, step, *, user=None):
    user = user or message.from_user
    name = display(user)
    xp = await db.register(user.id, name)
    data = await state.get_data()
    pid = secrets.token_hex(10)
    body = caption(data, user, xp)
    if step == Deal.preview:
        preview = await message.answer_photo(data["photo"], caption=compact(body), parse_mode="HTML", reply_markup=kb.preview(pid))
        await state.update_data(photo=preview.photo[-1].file_id)
    else:
        await message.answer(clean(body), reply_markup=kb.preview(pid))
    await state.update_data(pid=pid)
    await state.set_state(step)


@router.callback_query(F.data.regexp(r"^(publish|cancel):"))
async def publish(callback: CallbackQuery, state: FSMContext, db, config, bot_name):
    uid = callback.from_user.id
    async with author_locks[uid % len(author_locks)]:
        if await db.banned(uid):
            return await callback.answer(DENIED, show_alert=True)
        return await publish_preview(callback, state, db, config, bot_name)


async def publish_preview(callback, state, db, config, bot_name):
    message = callback.message
    user = callback.from_user
    action, pid = callback.data.split(":", 1)
    data = await state.get_data()
    if (not isinstance(message, Message) or message.chat.id != user.id
            or pid != data.get("pid") or await state.get_state() not in
            (Deal.preview.state, Search.preview.state)):
        return await callback.answer("Этот черновик уже закрыт 👋")
    with suppress(TelegramAPIError):
        await callback.answer()
    result = "Отменили, в канал ничего не ушло 👍"
    if action == "publish":
        name = display(user)
        xp = await db.register(user.id, name)
        body = caption(data, user, xp)
        kind = "search" if "query" in data else "deal"
        async with db.reservations.hold(body if kind == "deal" else ""):
            duplicate = await duplicates.check(callback.bot, db, config.channel, user.id, body) if kind == "deal" else None
            if duplicate:
                await state.clear()
                with suppress(TelegramAPIError):
                    await message.edit_reply_markup(reply_markup=None)
                return await message.answer(duplicate, reply_markup=kb.menu)
            verdict = "ALLOW"
            if kind == "deal" and user.id != config.admin_id and config.vision_key:
                verdict = await screen_photo(callback.bot, data["photo"], config)
            if verdict == "BLOCK":
                await db.block_photo(pid, user.id, user.username, user.first_name, data["description"])
                await state.clear()
                await deliver_review(callback.bot, db, config, pid)
                result = "🚫 Публикация отклонена фильтром безопасности. Аккаунт заблокирован"
            elif verdict is None:
                await db.queue_review(pid, user.id, user.username, data["photo"], body, data.get("discount"))
                await state.clear()
                await deliver_review(callback.bot, db, config, pid)
                result = "⏳ Автопроверка недоступна. Твой пост сохранён и передан модератору."
            else:
                try:
                    sent, mid = await broadcast(callback.bot, db, config.channel, pid, body,
                                                data.get("photo"), bot_name)
                except TelegramAPIError:
                    return await message.answer("Не могу подтвердить публикацию 😕 Проверь канал. "
                                                "Если поста нет, попробуй ещё раз.")
                await state.clear()
                before, after = await db.publish(pid, user.id, kind, body, sent.chat.id,
                                                 sent.message_id, discount=data.get("discount"),
                                                 photo=data.get("photo"), mid=mid)
                result = (f"🔥 Уже в канале! +{after - before} XP" + promotion(before, after)
                          if kind == "deal" else "Запрос в канале! Наводки прилетят сюда 👀")
    else:
        await state.clear()
    with suppress(TelegramAPIError):
        await message.edit_reply_markup(reply_markup=None)
    await message.answer(result, reply_markup=kb.menu)
