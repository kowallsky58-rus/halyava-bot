import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiogram.types import Chat, Message
from config import Config
from database import Database
from handlers.channel_callbacks import vote
from max_bot import MaxBot
from reactions import refresh, render


BODY = ("💣 ХАЛЯВА! · Скидка 55%\n\nЧай <A> & B\n45₽ вместо 100₽ · Экономия 55₽"
        "\n\n📍 Центр · ТЦ\nНашёл: 🐣 Новичок Иван\n\n#еда #центр")


class ReactionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = await self.enterAsyncContext(Database(":memory:"))
        self.bot = AsyncMock()
        self.mx = self.db.max_client = MaxBot(self.bot, self.db, Config("t", -1001, "", 77), "bot")
        self.mx.request = AsyncMock(return_value={"body": {"attachments": [
            {"type": "image", "payload": {"token": "jpeg"}}, {"type": "inline_keyboard"}]}})
        await self.db.register(1, "Иван")
        await self.db.publish("p", 1, "deal", BODY, -1001, 7, mid="mid.1")

    async def tg(self, uid, action):
        msg = Message(chat=Chat(id=-1001, type="channel"), message_id=7, date=1700000000)
        await vote(SimpleNamespace(message=msg, data=action + ":p", bot=self.bot,
                   from_user=SimpleNamespace(id=uid), answer=AsyncMock()), self.db)

    async def max_vote(self, uid, action, mid="mid.1"):
        await self.mx.handle({"update_type": "message_callback", "callback": {
            "user": {"user_id": uid}, "payload": action + ":p", "callback_id": "id"},
            "message": {"recipient": {"chat_type": "channel"}, "body": {"mid": mid}}})

    async def test_mixed(self):
        await self.tg(2, "caught")
        await self.tg(2, "caught")
        await self.max_vote(2, "caught", "wrong")
        self.assertEqual(await self.db.counts("p"), (1, 0, 0))
        await self.max_vote(2, "caught")
        await self.max_vote(2, "caught")
        self.assertIn("ДВИЖ (2)", self.bot.edit_message_caption.await_args.kwargs["caption"])
        await self.tg(3, "caught")
        hot = "⚡ ДВИЖ (3) · -55% | Чай &lt;A&gt; &amp; B"
        self.assertEqual(self.mx.request.await_args.args[2]["text"].splitlines()[0], hot)
        self.assertEqual(self.mx.request.await_args.kwargs["message_id"], "mid.1")
        await self.tg(2, "gone")
        await self.max_vote(2, "gone")
        await self.max_vote(2, "gone")
        self.assertEqual(await self.db.counts("p"), (3, 2, 0))
        await self.max_vote(3, "gone")
        final = self.bot.edit_message_caption.await_args.kwargs
        self.assertEqual(final["message_id"], 7)
        self.assertEqual(final["parse_mode"], "HTML")
        self.assertIn("<s>Чай &lt;A&gt; &amp; B</s>", final["caption"])
        keys = final["reply_markup"].inline_keyboard
        self.assertEqual(len(keys), 1)
        self.assertTrue(keys[0][0].url)
        mx = self.mx.request.await_args.args[2]
        self.assertTrue(mx["text"].startswith("❌ РАЗОБРАНО | <s>Чай &lt;A&gt; &amp; B</s>"))
        self.assertEqual(mx["attachments"][0], {"type":"image","payload":{"token":"jpeg"}})
        self.assertEqual(mx["attachments"][1]["type"], "inline_keyboard")
        await self.tg(9, "caught")
        await self.max_vote(10, "gone")
        await self.tg(5, "report")
        self.assertEqual(await self.db.counts("p"), (3, 3, 0))
        self.assertEqual((await self.db.stats(1))[0]["xp"], 350)
        self.bot.delete_message.assert_not_awaited()
        self.assertEqual(await self.db.backlog(), [])

    async def test_retry(self):
        await self.tg(2, "caught")
        self.mx.request.side_effect = TimeoutError()
        await self.tg(3, "caught")
        self.assertEqual((await self.db.backlog())[0][0], "p")
        self.mx.request.side_effect = None
        await refresh(self.bot, self.db, "p")
        self.assertEqual(await self.db.backlog(), [])
        self.assertEqual((await self.db.lookup("p"))["body"], BODY)

    async def test_legacy(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "old.db"
            c = sqlite3.connect(path)
            c.executescript("""
                CREATE TABLE posts(id TEXT PRIMARY KEY, author INTEGER, kind TEXT, body TEXT,
                    channel INTEGER, message INTEGER, buttons_ready INTEGER);
                CREATE TABLE votes(post TEXT, voter INTEGER, action TEXT, PRIMARY KEY(post,voter));
                CREATE TABLE max_outbox(post TEXT PRIMARY KEY, mid TEXT);
                INSERT INTO posts VALUES('x',1,'deal','old',-1001,77,1);
                INSERT INTO votes VALUES('x',2,'caught');
                INSERT INTO max_outbox VALUES('x','mid.7');
            """)
            c.close()
            async with Database(path) as db:
                row = await db.lookup("x")
                self.assertEqual((row["tg_message_id"], row["max_message_id"]), (77, "mid.7"))
                self.assertFalse((await db.vote("x", 2, "caught"))[0])
                self.assertTrue((await db.vote("x", 2, "gone"))[0])
                self.assertEqual(await db.counts("x"), (1, 1, 0))

    def test_savings_heading(self):
        text = "Выгода 3000₽ (-10%)\n\nКофе\n27000₽ вместо 30000₽\n\n📍 Центр · ТЦ\nНашёл: 🐣 Новичок Иван\n\n#еда #центр"
        self.assertIn("-10%", render(text, 2, 1)[0])

