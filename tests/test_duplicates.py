import asyncio
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.types import Message
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

from config import Config
from database import Database
from duplicates import check, parse, similar
from handlers.moderation import apply_decision
from max_bot import MaxBot
from pricing import Discount
from publishing import publish
from states import Deal
from texts import caption


def data(title="Кофе Jacobs Monarch", price=10000, district="Центр", shop="Магнит, ул. Кирова 8"):
    return dict(description=title, discount=Discount(price, 30000), district=district,
                shop=shop, category="#еда", photo="new-photo", pid="second")


def body(**kwargs):
    return caption(data(**kwargs), NS(first_name="Юля", username=None), 0)


class Duplicates(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = await self.enterAsyncContext(Database(":memory:"))
        for uid in (1, 2, 3, -2):
            await self.db.register(uid, "Юля")
        self.config = Config("tg", "@penza", "vision", 99, max_bot_token="max")
        self.bot = AsyncMock()
        self.mx = self.db.max_client = MaxBot(self.bot, self.db, self.config, "bot")
        self.mx.edit_deal = AsyncMock()
        self.mx.say = AsyncMock()
        self.mx.send_post = AsyncMock(return_value="mid.new")
        await self.db.publish("first", 1, "deal", body(), -10012345, 54, mid="mid.1")

    def test_match(self):
        key = parse(body())
        for price in (9000, 11000):
            self.assertTrue(similar(key, parse(body(title="Акция! JACOBS — кофе Monarch", price=price))))
        for price in (8999, 11001):
            self.assertFalse(similar(key, parse(body(price=price))))
        self.assertTrue(similar(key, parse(body(district="Арбеково", shop="Магнит"))))
        self.assertTrue(similar(key, parse(body(district="Спутник", shop="Кирова, д. 8"))))
        self.assertTrue(similar(key, parse(body(title="Кофе Jacobs Monarh", shop="Лента"))))
        self.assertFalse(similar(key, parse(body(district="Спутник", shop="Лента"))))
        self.assertFalse(similar(key, parse(body(title="Шоколад Milka"))))
        self.assertTrue(similar(parse(body(title="один два три четыре пять")),
                                parse(body(title="пять четыре три семь восемь"))))

    async def confirm(self, uid):
        return await check(self.bot, self.db, self.config.channel, uid, body())

    async def test_bonus_and_vote(self):
        self.assertIn("уже выкладывал", await self.confirm(1))
        self.assertEqual(await self.db.counts("first"), (0, 0, 0))
        replies = await asyncio.gather(*(self.confirm(2) for _ in range(8)))
        self.assertEqual(sum("+3 XP" in r for r in replies), 1)
        self.assertIn("https://t.me/penza/54", replies[0])
        self.assertEqual((await self.db.stats(2))[0]["xp"], 3)
        self.assertEqual((await self.db.stats(1))[0]["xp"], 50)
        await self.confirm(-2)
        self.assertEqual(await self.db.counts("first"), (2, 0, 0))
        self.assertIn("Поймали: 2 чел.", self.mx.edit_deal.await_args.args[1])
        self.assertIn("Поймали: 2 чел.", self.bot.edit_message_caption.await_args.kwargs["caption"])

    async def test_prior_vote(self):
        await self.db.vote("first", 2, "caught")
        await self.confirm(2)
        await self.confirm(2)
        self.assertEqual(await self.db.counts("first"), (1, 0, 0))
        self.assertEqual((await self.db.stats(2))[0]["xp"], 3)
        self.assertEqual((await self.db.stats(1))[0]["xp"], 150)

    async def test_active(self):
        async with self.db.transaction():
            await self.db.conn.execute("UPDATE posts SET created_at=datetime('now','-48 hours','-1 second')")
        self.assertIsNone(await self.confirm(2))
        async with self.db.transaction():
            await self.db.conn.execute("UPDATE posts SET created_at=datetime('now','-47 hours','-59 minutes')")
        self.assertIn("+3 XP", await self.confirm(2))
        for uid in (3, 4, 5):
            await self.db.vote("first", uid, "gone")
        self.assertIsNone(await self.confirm(-2))

    async def tg(self, title):
        state = FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=2, user_id=2))
        await state.set_data(data(title=title))
        await state.set_state(Deal.preview)
        msg = MagicMock(spec=Message)
        msg.chat = NS(id=2)
        msg.answer = AsyncMock()
        msg.edit_reply_markup = AsyncMock()
        cb = NS(message=msg, from_user=NS(id=2, first_name="Юля", username="ul"),
                data="publish:second", bot=self.bot, answer=AsyncMock())
        await publish(cb, state, self.db, self.config, "bot")
        self.assertIsNone(await state.get_state())
        return msg.answer.await_args.args[0]

    async def max_submit(self, title):
        draft = dict(data(title=title), body=body(title=title))
        draft.update(pid="third", photo=NS(data=b"jpeg"))
        self.mx.states[2] = draft
        await self.mx.publish(NS(id=-2), draft)

    async def test_both_platforms_skip_vision(self):
        with patch("publishing.screen_photo") as tg, patch("media.screen_bytes") as mx:
            self.assertIn("+3 XP", await self.tg("Кофе Jacobs Monarch"))
            await self.max_submit("Кофе Jacobs Monarch")
            self.assertIn("+3 XP", self.mx.say.await_args.args[1])
            tg.assert_not_awaited()
            mx.assert_not_awaited()
            self.bot.send_photo.assert_not_awaited()
            self.mx.send_post.assert_not_awaited()

    async def test_race_between_platforms(self):
        self.bot.send_photo.return_value = NS(message_id=55, chat=NS(id=-10012345),
                                              photo=[NS(file_id="file")])
        with patch("publishing.screen_photo", return_value="ALLOW") as tg, patch(
                "media.screen_bytes", return_value="ALLOW") as mx:
            await asyncio.gather(self.tg("Лимонад Байкал"), self.max_submit("Лимонад Байкал"))
            self.assertEqual(tg.await_count + mx.await_count, 1)
            self.bot.send_photo.assert_awaited_once()
            self.mx.send_post.assert_awaited_once()
            self.assertEqual(len(await self.db.active_deals()), 2)

    async def test_review(self):
        await self.db.queue_review("pending", 2, None, "pic", body(), None)
        await apply_decision(self.bot, self.db, self.config, "approve", await self.db.draft("pending"))
        self.assertIsNone(await self.db.draft("pending"))
        self.bot.send_photo.assert_not_awaited()
        self.assertIn("+3 XP", self.bot.send_message.await_args.args[1])

