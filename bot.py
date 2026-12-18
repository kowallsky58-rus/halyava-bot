import asyncio
import logging
import os
from handlers import moderation

from aiogram import Bot, Dispatcher, F
from aiogram.fsm.storage.memory import SimpleEventIsolation
from aiogram.types import Message

import keyboards as kb
import publishing
from config import Config, ROOT
from database import Database
from handlers import channel_callbacks, post_deal, request_deal, start_profile, deal_search


async def fallback(message: Message, state):
    if await state.get_state():
        await message.answer("Проверь подсказку выше 👆 Чтобы начать заново, отправь /cancel.")
    else:
        await message.answer("Что делаем сегодня? 👇", reply_markup=kb.menu)


async def main():
    logging.basicConfig(level=logging.INFO)
    config = Config.load()
    dp = Dispatcher(events_isolation=SimpleEventIsolation())
    dp.message.outer_middleware(moderation.guard)
    dp.callback_query.outer_middleware(moderation.guard)
    dp.include_routers(moderation.router, deal_search.router, request_deal.links, start_profile.router, post_deal.entry,
                       request_deal.entry, post_deal.router, request_deal.router,
                       publishing.router, channel_callbacks.router)
    request_deal.router.message.register(fallback, F.chat.type == "private")
    async with Bot(config.token) as bot, Database(os.getenv("BOT_DB_PATH") or ROOT / "city.sqlite3") as db:
        me = await bot.get_me()
        await bot.delete_webhook(drop_pending_updates=False)
        workers = [asyncio.create_task(moderation.maintain(bot, db, config, me.username))]
        if config.max_bot_token:
            from max_bot import MaxBot
            db.max_client = MaxBot(bot, db, config, me.username)
            workers.append(asyncio.create_task(db.max_client.run()))

        async def telegram():
            try:
                await dp.start_polling(bot, db=db, config=config, bot_name=me.username,
                                       close_bot_session=False)
            finally:
                for worker in workers:
                    worker.cancel()

        tg = asyncio.create_task(telegram())
        try:
            await asyncio.gather(tg, *workers)
        except asyncio.CancelledError:
            if not tg.done() or tg.cancelled():
                raise
            tg.result()
        finally:
            for task in [tg, *workers]:
                task.cancel()
            await asyncio.gather(tg, *workers, return_exceptions=True)


if __name__ == "__main__":
    asyncio.run(main())
