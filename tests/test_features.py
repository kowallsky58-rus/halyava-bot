import asyncio
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.exceptions import TelegramNetworkError
from aiogram.methods import SendMessage
from aiogram.types import Chat, Message, CallbackQuery
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

import keyboards as kb
from config import Config
from database import Database
from handlers import moderation, post_deal
from handlers.channel_callbacks import vote
from media import MODERATION_PROMPT, screen_photo, suggest, vision_endpoint
from states import Deal
from texts import rank


class Features(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = await self.enterAsyncContext(Database(":memory:"))
        await self.db.register(1, "Автор")
        self.config = Config("token", -1001, "key", 99)
        self.bot = AsyncMock()

    async def strike(self, pid):
        await self.db.publish(pid, 1, "search", "Запрос", -1001, int(pid))
        for uid in range(2 + 3*int(pid), 5 + 3*int(pid)):
            await self.db.report(pid, uid)

    async def test_unique_and_atomic(self):
        await self.db.publish("a", 1, "deal", "A", -1001, 7)
        with self.assertRaises(ValueError):
            await self.db.report("a", 1)
        await self.db.vote("a", 2, "gone")
        await self.db.report("a", 2)
        with self.assertRaises(ValueError):
            await self.db.report("a", 2)
        results = await asyncio.gather(*(self.db.report("a", i) for i in range(3, 12)),
                                       return_exceptions=True)
        self.assertEqual(sum(x == 3 for x in results), 1)
        self.assertEqual(await self.db.counts("a"), (0, 1, 3))
        self.assertIsNone(await self.db.lookup("a"))
        self.assertEqual(await self.db.register(1, "Автор"), -50)
        self.assertEqual(rank(-50), "🐣 Новичок")
        self.assertEqual(sum(await asyncio.gather(*(self.db.forgive("a") for _ in range(5)))), 1)
        self.assertEqual(await self.db.register(1, "Автор"), 50)

    async def test_ban_and_guard(self):
        for i in range(1, 4):
            await self.strike(str(i))
            await moderation.deliver(self.bot, self.db, 99, await self.db.case(str(i)))
            self.assertEqual(await self.db.banned(1), i == 3)
            sent = self.bot.send_message.await_args_list
            self.assertIn(f"{i}/3", sent[-2].args[1])
            self.assertIn("Помиловать" if i == 3 else "Снять страйк",
                          sent[-1].kwargs["reply_markup"].inline_keyboard[0][0].text)
        self.assertEqual(self.bot.delete_message.await_count, 3)
        handler = AsyncMock()
        for cls in (Message, CallbackQuery):
            event = MagicMock(spec=cls)
            event.from_user = NS(id=1)
            event.answer = AsyncMock()
            await moderation.guard(handler, event, {"db": self.db})
            self.assertEqual(event.answer.await_args.args[0], moderation.DENIED)
        handler.assert_not_awaited()
        self.assertTrue(await self.db.forgive("3"))
        self.assertFalse(await self.db.banned(1))
        await self.strike("4")
        msg = NS(from_user=NS(id=4), answer=AsyncMock(), bot=self.bot)
        await moderation.unban(msg, NS(args="1"), self.db, self.config)
        self.assertTrue(await self.db.banned(1))
        msg.from_user.id = 99
        await moderation.unban(msg, NS(args="1"), self.db, self.config)
        self.assertFalse(await self.db.banned(1))
        msg.answer.assert_awaited_with("✅ Пользователь 1 успешно разблокирован")
        self.bot.send_message.assert_awaited_with(1, moderation.UNBAN_TEXT)
        self.assertFalse(await self.db.forgive("4"))
        self.assertEqual((await self.db.stats(1))[0]["strikes"], 0)

    async def test_shield_and_unban_delivery_after_restart(self):
        failed = TelegramNetworkError(SendMessage(chat_id=99, text="x"), "offline")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.sqlite3"
            # Original three-column queue can already contain an undelivered alert.
            with sqlite3.connect(path) as old:
                old.execute("CREATE TABLE shield_notices(id TEXT PRIMARY KEY,author INTEGER,username TEXT)")
                old.execute("INSERT INTO shield_notices VALUES('old',1,NULL)")
            old.close()
            async with Database(path) as db:
                await db.register(1, "Автор")
                await db.block_photo("new", 1, None, "Алина", "Товар")
                self.bot.send_message.side_effect = failed
                await moderation.deliver_review(self.bot, db, self.config, "new")
                self.assertIsNotNone(await db.shield_notice("new"))
            async with Database(path) as db:
                self.bot.send_message.side_effect = None
                self.bot.send_message.return_value = NS(message_id=7)
                await moderation.deliver_review(self.bot, db, self.config, "old")
                await moderation.deliver_review(self.bot, db, self.config, "new")
                self.bot.send_photo.assert_not_awaited()
                self.assertEqual(await db.review_backlog(), [])
                self.bot.send_message.side_effect = failed
                self.assertTrue(await moderation.restore_access(self.bot, db, 1, 7))
                self.assertEqual(await db.pending_unbans(), [1])
            async with Database(path) as db:
                self.bot.send_message.side_effect = None
                await moderation.notify_unban(self.bot, db, 1)
                self.bot.send_message.assert_awaited_with(1, moderation.UNBAN_TEXT)
                self.assertEqual(await db.pending_unbans(), [])
                self.assertFalse(await db.banned(1))

    async def test_photo_report(self):
        await self.db.publish("a", 1, "deal", "Описание", -1001, 7)
        msg = Message(chat=Chat(id=-1001, type="channel"), message_id=7, date=1700000000,
                      photo=[dict(file_id="pic", file_unique_id="x", width=10, height=10)])
        for uid, action in [(2, "report"), (3, "gone"), (3, "report"), (4, "report")]:
            cb = NS(from_user=NS(id=uid), bot=self.bot, data=action+":a", message=msg, answer=AsyncMock())
            await vote(cb, self.db, self.config)
        self.bot.send_photo.assert_awaited_once_with(99, "pic", caption="Описание")
        self.bot.delete_message.assert_awaited_once_with(-1001, 7)
        buttons = self.bot.edit_message_caption.await_args.kwargs["reply_markup"].inline_keyboard
        self.assertEqual(buttons[-2][0].text, "⚠️ Фейк / Спам (2)")
        self.assertIn("(1)", buttons[1][0].text)
        self.assertEqual(await self.db.backlog(), [])

    async def test_migration(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "old.db"
            conn = sqlite3.connect(path)
            conn.executescript("""
                CREATE TABLE users(id INTEGER PRIMARY KEY,name TEXT NOT NULL,
                    xp INTEGER DEFAULT 0 CHECK(xp>=0));
                CREATE TABLE posts(id TEXT PRIMARY KEY, author INTEGER REFERENCES users(id),
                    kind TEXT,body TEXT,channel INTEGER,message INTEGER);
                INSERT INTO users VALUES(1,'A',50);
                INSERT INTO posts VALUES('a',1,'deal','test',-1001,5);
            """)
            conn.close()
            async with Database(path) as db:
                for uid in (2,3,4):
                    await db.report("a", uid)
            async with Database(path) as db:
                self.assertEqual((await db.stats(1))[0]["xp"], -50)
                self.assertEqual((await db.case("a"))["strike_no"], 1)
                self.assertEqual((await db._one("PRAGMA foreign_keys"))[0], 1)

    async def test_vision(self):
        self.assertEqual(vision_endpoint(self.config.openai_base_url),
                         "https://api.openai.com/v1/chat/completions")
        custom = Config("token", -1001, "key", 99, "https://example.org/v1/", "custom")
        with patch("media.aiohttp.ClientSession") as client:
            session = client.return_value.__aenter__.return_value
            session.post = MagicMock()
            response = session.post.return_value.__aenter__.return_value
            response.raise_for_status = MagicMock()
            response.json.return_value = {"choices":[{"message":{"content":"Чай, 99₽"}}]}
            self.assertEqual(await suggest([b"a", b"b"], custom), "Чай, 99₽")
            self.assertEqual(session.post.call_args.args[0], "https://example.org/v1/chat/completions")
            payload = session.post.call_args.kwargs["json"]
            self.assertEqual(payload["model"], "custom")
            self.assertEqual(len(payload["messages"][-1]["content"]), 3)
            response.json.side_effect = TimeoutError
            with self.assertLogs(level="WARNING"):
                self.assertIsNone(await suggest([b"a"], self.config))

    async def test_screen_photo(self):
        async def download(file_id, *, destination, timeout):
            self.assertEqual(file_id, "preview")
            destination.write(b"abc")

        self.bot.download.side_effect = download
        with patch("media.aiohttp.ClientSession") as client:
            session = client.return_value.__aenter__.return_value
            session.post = MagicMock()
            response = session.post.return_value.__aenter__.return_value
            response.raise_for_status = MagicMock()
            for content, expected in [(" ALLOW\n", "ALLOW"), ("BLOCK", "BLOCK"),
                                      ("ALLOW or BLOCK", None), ("block", None), (None, None)]:
                response.json.return_value = {"choices": [{"message": {"content": content}}]}
                self.assertEqual(await screen_photo(self.bot, "preview", self.config), expected)
            payload = session.post.call_args.kwargs["json"]
            self.assertEqual(payload["messages"][0], {"role": "system", "content": MODERATION_PROMPT})
            self.assertEqual(payload["messages"][1]["content"][-1]["image_url"]["url"],
                             "data:image/jpeg;base64,YWJj")
            response.json.side_effect = TimeoutError
            self.assertIsNone(await screen_photo(self.bot, "preview", self.config))
            self.bot.download.side_effect = TimeoutError
            self.assertIsNone(await screen_photo(self.bot, "preview", self.config))

    async def test_photo_steps(self):
        state = FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=2, user_id=2))
        await state.update_data(ids=["pic"])
        msg = NS(bot=self.bot, answer=AsyncMock(), photo=None, text=kb.NEXT)
        await post_deal.photos(msg, state, Config("token", -1001, "", 99))
        self.bot.download.assert_not_awaited()
        self.bot.download.return_value = MagicMock()
        with patch("handlers.post_deal.suggest", return_value="Чай, 99₽"):
            for action in (kb.CORRECT, kb.CONFIRM):
                msg.text = kb.NEXT
                await post_deal.photos(msg, state, self.config)
                self.assertIn("🤖 ИИ распознал: Чай, 99₽. Всё верно?", msg.answer.await_args.args)
                msg.text = action
                await post_deal.description(msg, state)
                if action == kb.CORRECT:
                    self.assertIsNone((await state.get_data())["idea"])
                    msg.text = "Кофе 150₽"
                    await post_deal.description(msg, state)
                self.assertEqual(await state.get_state(), Deal.prices.state)
                self.assertEqual((await state.get_data())["description"],
                                 "Чай" if action == kb.CONFIRM else "Кофе")
