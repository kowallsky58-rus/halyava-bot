"""Keep Telegram IDs intact. MAX users occupy the negative half of SQLite INTEGER."""
import asyncio
import logging

import keyboards as kb
from texts import CHANNEL_FOOTER, CHANNEL_BOT
from compact_posts import compact, clean


def identity(uid):
    return f"max:{-uid}" if uid < 0 else str(uid)


def max_text(body):
    return body.removesuffix("\n\n" + CHANNEL_FOOTER)


class DeliveryError(Exception):
    pass


async def notify(bot, db, uid, body):
    if uid > 0:
        return await bot.send_message(uid, body)
    if db.max_client is None:
        raise DeliveryError("MAX отключён")
    try:
        return await db.max_client.say(-uid, max_text(body))
    except Exception as exc:
        raise DeliveryError("MAX недоступен") from exc


async def broadcast(bot, db, channel, pid, body, photo=None, bot_name=None):
    """Send concurrently. A failed MAX copy is retried from the committed Telegram post."""
    tg = (bot.send_photo(channel, photo, caption=compact(body), parse_mode="HTML", reply_markup=kb.reactions(pid, bot_name=bot_name or CHANNEL_BOT))
          if photo else bot.send_message(channel, clean(body), reply_markup=kb.search(pid, bot_name or CHANNEL_BOT)))
    client = db.max_client
    if client is None:
        return await tg, None
    sent, mid = await asyncio.gather(tg, client.send_post(pid, body, photo), return_exceptions=True)
    if isinstance(mid, BaseException):
        logging.warning("MAX: отложена публикация %s (%s)", pid, type(mid).__name__)
        mid = None
    if isinstance(sent, BaseException):
        if mid:
            try:
                await client.request("DELETE", "/messages", message_id=mid)
            except Exception:
                logging.error("Проверьте копию MAX %s после ошибки Telegram", mid)
        raise sent
    return sent, mid
