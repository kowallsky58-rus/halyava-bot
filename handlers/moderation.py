from delivery import DeliveryError, identity, notify, broadcast
import asyncio
import duplicates
import logging
from contextlib import suppress

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramForbiddenError
from aiogram.filters import Command
from aiogram.types import CallbackQuery, LinkPreviewOptions, Message

import keyboards as kb
from texts import public_stored_body

router = Router()
locks = [asyncio.Lock() for _ in range(64)]
author_locks = [asyncio.Lock() for _ in range(64)]
DENIED = "🚫 Доступ к боту заблокирован"


async def guard(handler, event, data):
    if event.from_user and await data["db"].banned(event.from_user.id):
        if isinstance(event, CallbackQuery):
            return await event.answer(DENIED, show_alert=True)
        return await event.answer(DENIED)
    return await handler(event, data)


UNBAN_TEXT = "✅ Ваш аккаунт разблокирован модератором. Можете снова публиковать находки!"


async def notify_unban(bot, db, uid):
    if not await db.needs_unban_notice(uid):
        return
    try:
        if not await db.banned(uid):
            await notify(bot, db, uid, UNBAN_TEXT)
    except TelegramForbiddenError:
        logging.info("Пользователь %s запретил личные сообщения", uid)
    except (TelegramAPIError, DeliveryError):
        logging.warning("Не удалось уведомить о разбане %s", uid)
        return
    await db.finish_unban_notice(uid)


async def restore_access(bot, db, uid, admin_message=None):
    async with author_locks[uid % len(author_locks)]:
        changed = await db.unban(uid, admin_message)
        if changed:
            await notify_unban(bot, db, uid)
        return changed


def valid_user_id(arg):
    return arg.isascii() and arg.isdecimal() and len(arg) <= 19 and 0 < int(arg) < 2**63


@router.message(Command("unban"))
async def unban(message: Message, command, db, config):
    if not message.from_user or message.from_user.id != config.admin_id:
        return await message.answer("Команда доступна только администратору.")
    arg = (command.args or "").strip()
    if not valid_user_id(arg.removeprefix("max:")):
        return await message.answer("Использование: /unban <user_id> или /unban max:<user_id>")
    uid = -int(arg[4:]) if arg.startswith("max:") else int(arg)
    changed = await restore_access(message.bot, db, uid)
    if changed is None:
        return await message.answer("Пользователь не найден.")
    if not changed:
        return await message.answer(f"Пользователь {identity(uid)} уже разблокирован.")
    await message.answer(f"✅ Пользователь {identity(uid)} успешно разблокирован")


@router.callback_query(F.data.startswith("unban:"))
async def unban_button(callback: CallbackQuery, db, config):
    message = callback.message
    if (callback.from_user.id != config.admin_id or not isinstance(message, Message)
            or message.chat.id != config.admin_id):
        return await callback.answer("Только для администратора", show_alert=True)
    arg = callback.data.partition(":")[2]
    if not valid_user_id(arg.removeprefix("max:")):
        return await callback.answer("Некорректный ID", show_alert=True)
    uid = -int(arg[4:]) if arg.startswith("max:") else int(arg)
    changed = await restore_access(callback.bot, db, uid, message.message_id)
    if not changed and await db.banned(uid):
        return await callback.answer("Кнопка устарела", show_alert=True)
    status = f"✅ Пользователь {identity(uid)} разблокирован"
    with suppress(TelegramAPIError):
        await message.edit_reply_markup(reply_markup=kb.inline(identity(uid), (status, "unban_done")))
    with suppress(TelegramAPIError):
        await callback.answer(status)


@router.callback_query(F.data.startswith("unban_done:"))
async def unban_done(callback: CallbackQuery):
    await callback.answer("Эта разблокировка уже выполнена.")


@router.callback_query(F.data.startswith("forgive:"))
async def forgive(callback: CallbackQuery, db, config):
    if (callback.from_user.id != config.admin_id or not isinstance(callback.message, Message)
            or callback.message.chat.id != config.admin_id):
        return await callback.answer("Только для администратора", show_alert=True)
    pid = callback.data.split(":", 1)[1]
    changed = await db.forgive(pid)
    with suppress(TelegramAPIError):
        await callback.answer("Страйк снят. Автору +100 XP, каждому заявителю −50 XP" if changed else "Страйк уже снят")
    with suppress(TelegramAPIError):
        await callback.message.edit_reply_markup(reply_markup=None)


async def deliver(bot, db, admin_id, case):
    pid, author, n = case["id"], case["author"], case["strike_no"]
    banned = n >= 3
    if not case["deleted"]:
        try:
            await bot.delete_message(case["channel"], case["message"])
        except TelegramBadRequest as exc:
            if "message to delete not found" in str(exc).lower():
                await db.mark(pid, "deleted")
            else:
                logging.warning("Не удалось удалить пост %s: %s", pid, exc)
        except (TelegramAPIError, DeliveryError):
            logging.warning("Сбой удаления %s", pid)
        else:
            await db.mark(pid, "deleted")
    if not case["active"]:
        return
    if not case["notified"]:
        notice = ("🚫 Ты набрал 3/3 страйка за фейки. Доступ к боту заблокирован" if banned else
                  f"⚠️ Твой пост удален по жалобам участников. Выдан страйк ({n}/3) "
                  "и списано 100 XP. На 3-м страйке сработает автобан!")
        if not (await db.case(pid))["deleted"] and not banned:
            notice = notice.replace("удален", "отмечен")
        try:
            await notify(bot, db, author, notice)
        except TelegramForbiddenError:
            logging.info("Автор %s недоступен", author)
            await db.mark(pid, "notified")
        except (TelegramAPIError, DeliveryError):
            logging.warning("Ошибка уведомления автора %s", author)
        else:
            await db.mark(pid, "notified")
    if not case["reviewed_msg"]:
        title = "🚫 Автобан" if banned else "⚠️ Страйк"
        label = "🕊 Помиловать (разбанить и снять страйк)" if banned else "🕊 Снять страйк"
        markup = kb.inline(pid, (label, "forgive"))
        status = "Пост удалён" if (await db.case(pid))["deleted"] else "Не удалось удалить пост"
        details = (f"{title} ({n}/3) · −100 XP\n{status} · 3 жалобы\n"
                   "При снятии страйка каждый заявитель потеряет 50 XP.\n"
                   f"Автор: {case['name']} · ID {identity(author)}\nПост {case['channel']}/{case['message']}")
        try:
            if case["photo"]:
                await bot.send_photo(admin_id, case["photo"], caption=case["body"])
                await bot.send_message(admin_id, details, reply_markup=markup)
            else:
                await bot.send_message(admin_id, details + "\n\n" + case["body"], reply_markup=markup)
        except (TelegramAPIError, DeliveryError):
            logging.warning("Не удалось отправить админу пост %s", pid)
        else:
            await db.mark(pid, "reviewed_msg")


async def request_review(bot, db, config, pid):
    post = await db.pending_review(pid)
    if not post:
        return
    channel = str(config.channel)
    if channel.startswith("@"):
        path = channel[1:]
    else:
        path = "c/" + str(post["channel"]).removeprefix("-100")
    link = f"https://t.me/{path}/{post['message']}"
    try:
        await bot.send_message(config.admin_id,
            f"⚠️ Пост опытного охотника набрал 3 жалобы, проверь вручную\n{link}")
    except (TelegramAPIError, DeliveryError):
        logging.warning("Не удалось отправить пост %s на ручную проверку", pid)
    else:
        await db.mark(pid, "review_sent")


async def deliver_review(bot, db, config, pid):
    async with locks[hash(pid) % len(locks)]:
        draft = await db.draft(pid)
        try:
            shield = await db.shield_notice(pid)
            if shield:
                username = "@" + shield["username"] if shield["username"] else "без username"
                uid = shield["author"]
                name = " ".join((shield["first_name"] or "Охотник").split()) or "Охотник"
                title = " ".join((shield["title"] or "Название не сохранено").split())
                text = (f"🛡 ИИ-щит заблокировал публикацию\n"
                        f"Автор: {name} ({username}, ID: {identity(uid)})\nТовар: {title}")
                markup = kb.inline(identity(uid), ("🔓 Разбанить пользователя", "unban")) if shield["active"] else None
                sent = await bot.send_message(config.admin_id, text, reply_markup=markup,
                                              link_preview_options=LinkPreviewOptions(is_disabled=True))
                await db.shield_delivered(pid, sent.message_id)
                return
            if draft and not draft["review_sent"]:
                photo = await bot.send_photo(config.admin_id, draft["photo"], caption=draft["body"])
                name = "@" + draft["username"] if draft["username"] else "без username"
                await bot.send_message(config.admin_id, f"Автор: {name} · user_id: {draft['author']}",
                                       reply_to_message_id=photo.message_id,
                                       reply_markup=kb.inline(pid, ("✅ Одобрить и в канал", "approve"),
                                                              ("🚫 Отклонить + Бан", "reject")))
                await db.mark(pid, "quarantine_sent")
            author = await db.notice_author(pid)
            if author:
                try:
                    await bot.send_message(author["author"], "🎉 Твой пост одобрен и уже в канале!")
                except TelegramForbiddenError:
                    logging.info("Автор %s недоступен", author["author"])
                await db.mark(pid, "approval_notified")
        except (TelegramAPIError, DeliveryError):
            logging.warning("Не удалось доставить сообщение премодерации %s", pid)


@router.callback_query(F.data.regexp(r"^(approve|reject):"))
async def decide_review(callback: CallbackQuery, db, config):
    message = callback.message
    if (callback.from_user.id != config.admin_id or not isinstance(message, Message)
            or message.chat.id != config.admin_id):
        return await callback.answer("Только для администратора", show_alert=True)
    action, pid = callback.data.split(":", 1)
    # Both buttons are handled in the same admin chat, serialized by SimpleEventIsolation.
    draft = await db.draft(pid)
    if not draft:
        status = "Заявка уже закрыта."
    else:
        async with author_locks[draft["author"] % len(author_locks)]:
            # A simultaneous Vision block removes all pending drafts for this author.
            draft = await db.draft(pid)
            if draft:
                try:
                    status = await apply_decision(callback.bot, db, config, action, draft)
                except (TelegramAPIError, DeliveryError):
                    return await callback.answer("Не удалось подтвердить отправку. Проверь канал.", show_alert=True)
            else:
                status = "Заявка уже закрыта."
    with suppress(TelegramAPIError):
        await callback.answer(status)
    with suppress(TelegramAPIError):
        await message.edit_text(f"{message.text or ''}\n{status}")


async def apply_decision(bot, db, config, action, draft):
    pid = draft['id']
    if action == "reject":
        await db.reject_drafts(pid)
        return "Отклонено. Автор заблокирован."
    if await db.banned(draft["author"]):
        return "Автор заблокирован"
    body = public_stored_body(draft["body"], draft["username"])
    async with db.reservations.hold(body):
        duplicate = await duplicates.check(bot, db, config.channel, draft["author"], body, pid)
        if duplicate:
            with suppress(TelegramAPIError, DeliveryError):
                await notify(bot, db, draft["author"], duplicate)
            return "Скидка уже в канале. Повторная публикация отменена."
        sent, mid = await broadcast(bot, db, config.channel, pid, body, draft["photo"])
        await db.record_approval(draft, sent, body, mid)
    await deliver_review(bot, db, config, pid)
    return "Одобрено и опубликовано."


async def maintain(bot, db, config, bot_name):
    """Retry unfinished deliveries and upgrade keyboards of pre-migration posts."""
    while True:
        for uid in await db.pending_unbans():
            async with author_locks[uid % len(author_locks)]:
                await notify_unban(bot, db, uid)
        for row in await db.review_backlog():
            await deliver_review(bot, db, config, row['id'])
        for row in await db.backlog():
            pid = row["id"]
            async with locks[hash(pid) % len(locks)]:
                case = await db.case(pid)
                if case:
                    await deliver(bot, db, config.admin_id, case)
                    continue
                await request_review(bot, db, config, pid)
                post = await db.lookup(pid)
                if post and post["kind"] == "deal":
                    from reactions import refresh
                    await refresh(bot, db, pid)
                    await asyncio.sleep(0.55)
                    continue
                if not post or post["buttons_ready"]:
                    continue
                caught, gone, reports = await db.counts(pid)
                markup = (kb.reactions(pid, caught, gone, reports) if post["kind"] == "deal"
                          else kb.search(pid, bot_name, reports))
                try:
                    await bot.edit_message_reply_markup(chat_id=post["channel"],
                        message_id=post["message"], reply_markup=markup)
                except TelegramBadRequest as exc:
                    if "message is not modified" not in str(exc).lower():
                        logging.warning("Не удалось обновить кнопки %s: %s", pid, exc)
                except (TelegramAPIError, DeliveryError):
                    break
                await db.mark(pid, "buttons_ready")
            await asyncio.sleep(1)
        await asyncio.sleep(120)
