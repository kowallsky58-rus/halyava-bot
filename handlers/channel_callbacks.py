from reactions import refresh, reward_notice
import logging
from contextlib import suppress

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.types import CallbackQuery, Message

import keyboards as kb
from database import GONE_LIMIT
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
        if (await db.counts(pid))[1] >= GONE_LIMIT:
            return await callback.answer("Акция уже закрыта")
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
        if post["kind"] == "search":
            try:
                await callback.bot.edit_message_reply_markup(
                    chat_id=post["channel"], message_id=post["message"],
                    reply_markup=kb.search(pid, bot_name, reports))
            except TelegramAPIError:
                logging.warning("Ошибка обновления запроса %s", pid)
            else:
                await db.mark(pid, "buttons_ready")
            return
        await refresh(callback.bot, db, pid)
    await reward_notice(callback.bot, db, post, award)
