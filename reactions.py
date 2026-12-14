"""Render from immutable original captions. Callers hold the per-post lock."""
import asyncio
import logging
import re
from contextlib import suppress
from html import escape

from aiogram.exceptions import TelegramAPIError, TelegramBadRequest

import keyboards as kb
from database import GONE_LIMIT
from delivery import DeliveryError, max_text, notify
from texts import promotion, public_stored_body


def render(original, caught, gone):
    body = public_stored_body(original)
    first, _, tail = body.partition("\n\n")
    percent = re.search(r"(\d+)%", first)
    if gone >= GONE_LIMIT:
        heading = "❌ УЖЕ РАЗОБРАЛИ · Полка пуста\n\n"
        content = tail if percent and tail else body
        # The generated price line follows the full, possibly multiline title.
        price = re.search(r"\n\d+(?:,\d+)?₽ вместо \d+(?:,\d+)?₽", content)
        end = price.start() if price else len(content.split("\n", 1)[0])
        title, rest = content[:end], content[end:]
        return (heading + "<s>" + escape(title) + "</s>" + escape(rest),
                max_text(heading + "[РАЗОБРАНО] " + content))
    if caught >= 2 and percent and tail:
        body = f"⚡ ГОРЯЧИЙ ДВИЖ · Поймали: {caught} чел. | Скидка {percent[1]}%\n\n{tail}"
    return body, max_text(body)


async def refresh(bot, db, pid):
    post = await db.lookup(pid)
    if not post:
        return
    caught, gone, reports = await db.counts(pid)
    tg, mx = render(post["body"], caught, gone)
    closed = gone >= GONE_LIMIT

    async def telegram():
        try:
            await bot.edit_message_caption(
                chat_id=post["channel"], message_id=post["tg_message_id"], caption=tg,
                parse_mode="HTML" if closed else None,
                reply_markup=kb.reactions(pid, caught, gone, reports))
        except TelegramBadRequest as exc:
            if "message is not modified" not in str(exc).lower():
                logging.warning("Не удалось обновить Telegram %s: %s", pid, exc)
                return
        except (TelegramAPIError, OSError):
            logging.warning("Нет связи с Telegram для поста %s", pid)
            return
        await db.mark(pid, "buttons_ready")

    async def maximum():
        if not (post["max_dirty"] and post["max_message_id"] and db.max_client):
            return
        try:
            if closed or caught >= 2:
                await db.max_client.edit_deal(post["max_message_id"], mx, closed)
        except Exception as exc:
            logging.warning("Повтор обновления MAX %s: %s", pid, type(exc).__name__)
            return
        await db.mark(pid, "max_ready")

    await asyncio.gather(telegram(), maximum())


async def reward_notice(bot, db, post, award):
    if award:
        with suppress(TelegramAPIError, DeliveryError):
            await notify(bot, db, post["author"], "🔥 По твоей наводке поймали халяву! +100 XP"
                         + promotion(*award) + "\n\n" + post["body"])
