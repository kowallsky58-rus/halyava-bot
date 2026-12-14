from delivery import DeliveryError, notify
import logging
from contextlib import suppress

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.types import CallbackQuery, Message

import keyboards as kb
from texts import promotion, public_stored_body
from database import ReportDenied
from handlers.moderation import locks, deliver, request_review

router = Router()

@router.callback_query(F.data.regexp(r"^(caught|gone|report):"))
async def vote(callback: CallbackQuery, db, config=None, bot_name=None):
    action, pid = callback.data.split(":", 1)
    message = callback.message
    award = None
    async with locks[hash(pid) % len(locks)]:
        post = await db.lookup(pid)
        if (not post or not isinstance(message, Message)
                or (message.chat.id, message.message_id) != (post["channel"], post["message"])):
            return await callback.answer("Открой оригинал поста в канале 👀")
        try:
            if action == "report":
                photo = message.photo[-1].file_id if message.photo else None
                count = await db.report(pid, callback.from_user.id, photo)
                with suppress(TelegramAPIError):
                    await callback.answer("Жалоба принята")
                if count == 3:
                    case = await db.case(pid)
                    if case:
                        return await deliver(callback.bot, db, config.admin_id, case)
                    await request_review(callback.bot, db, config, pid)
            else:
                added, _, _, award = await db.vote(pid, callback.from_user.id, action)
                with suppress(TelegramAPIError):
                    await callback.answer("Спасибо, голос в деле! 🙌" if added else "Твой голос уже учтён 👌")
        except ReportDenied as error:
            return await callback.answer(str(error), show_alert=True)
        except ValueError as error:
            return await callback.answer(str(error))
        caught, gone, reports = await db.counts(pid)
        # Repeating a vote also repairs the display after a failed Telegram edit.
        body = public_stored_body(post["body"])
        if gone >= 3:
            heading, sep, rest = body.partition("\n\n")
            if sep and heading.startswith(("🔥 ИНТЕРЕСНО", "💣 ХАЛЯВА!", "🤯 ПРОСТО АНРИЛ",
                                           "💎 КРУПНЫЙ УЛОВ", "Выгода ")):
                body = heading + "\n❌ РАЗОБРАЛИ\n\n" + rest
            else:
                body = "❌ РАЗОБРАЛИ\n\n" + body
        try:
            if post["kind"] == "search":
                return await callback.bot.edit_message_reply_markup(
                    chat_id=post["channel"], message_id=post["message"],
                    reply_markup=kb.search(pid, bot_name, reports))
            await callback.bot.edit_message_caption(
                chat_id=post["channel"], message_id=post["message"], caption=body,
                reply_markup=kb.reactions(pid, caught, gone, reports))
        except TelegramBadRequest as error:
            if "message is not modified" not in str(error):
                logging.warning("Не удалось обновить пост %s", pid)
        except (TelegramAPIError, DeliveryError):
            logging.warning("Нет связи с Telegram для поста %s", pid)
    if award:
        with suppress(TelegramAPIError, DeliveryError):
            await notify(callback.bot, db,
                post["author"], "🔥 По твоей наводке поймали халяву! +100 XP"
                + promotion(*award) + "\n\n" + post["body"])
