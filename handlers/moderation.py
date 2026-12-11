import asyncio
import logging
from contextlib import suppress

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramForbiddenError
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message

import keyboards as kb

router = Router()
locks = [asyncio.Lock() for _ in range(64)]
DENIED = "🚫 Доступ закрыт за 3 страйка"


async def guard(handler, event, data):
    if event.from_user and await data["db"].banned(event.from_user.id):
        if isinstance(event, CallbackQuery):
            return await event.answer(DENIED, show_alert=True)
        return await event.answer(DENIED)
    return await handler(event, data)


@router.message(Command("unban"))
async def unban(message: Message, command, db, config):
    if not message.from_user or message.from_user.id != config.admin_id:
        return await message.answer("Команда доступна только администратору.")
    arg = (command.args or "").strip()
    if not arg.isdecimal() or len(arg) > 19 or not 0 < int(arg) < 2**63:
        return await message.answer("Использование: /unban <user_id>")
    if await db.unban(int(arg)):
        return await message.answer("Блокировка снята, страйки обнулены.")
    await message.answer("Пользователь не найден.")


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
        except TelegramAPIError:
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
            await bot.send_message(author, notice)
        except TelegramForbiddenError:
            logging.info("Автор %s недоступен", author)
            await db.mark(pid, "notified")
        except TelegramAPIError:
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
                   f"Автор: {case['name']} · ID {author}\nПост {case['channel']}/{case['message']}")
        try:
            if case["photo"]:
                await bot.send_photo(admin_id, case["photo"], caption=case["body"])
                await bot.send_message(admin_id, details, reply_markup=markup)
            else:
                await bot.send_message(admin_id, details + "\n\n" + case["body"], reply_markup=markup)
        except TelegramAPIError:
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
    except TelegramAPIError:
        logging.warning("Не удалось отправить пост %s на ручную проверку", pid)
    else:
        await db.mark(pid, "review_sent")


async def maintain(bot, db, config, bot_name):
    """Retry unfinished deliveries and upgrade keyboards of pre-migration posts."""
    while True:
        for row in await db.backlog():
            pid = row["id"]
            async with locks[hash(pid) % len(locks)]:
                case = await db.case(pid)
                if case:
                    await deliver(bot, db, config.admin_id, case)
                    continue
                await request_review(bot, db, config, pid)
                post = await db.lookup(pid)
                if post["buttons_ready"]:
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
                except TelegramAPIError:
                    break
                await db.mark(pid, "buttons_ready")
            await asyncio.sleep(1)
        await asyncio.sleep(120)
