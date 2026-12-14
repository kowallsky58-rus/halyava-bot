import asyncio
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from aiogram.exceptions import TelegramAPIError
from aiogram.types import Chat, Message

from database import Database, ReportDenied, REPORT_LIMIT, REPORT_DISABLED
from handlers.channel_callbacks import vote
from handlers.moderation import request_review


class ReportTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = await self.enterAsyncContext(Database(":memory:"))
        await self.db.register(1, "Автор")
        self.bot = AsyncMock()
        self.config = NS(admin_id=99, channel=-100123456)
        for i in range(1, 8):
            await self.db.publish(str(i), 1, "search", "Текст", self.config.channel, i)

    async def press(self, i, uid):
        msg = Message(chat=Chat(id=-100123456, type="channel"), date=1700000000, message_id=i)
        cb = NS(message=msg, data=f"report:{i}", from_user=NS(id=uid),
                answer=AsyncMock(), bot=self.bot)
        await vote(cb, self.db, self.config, "test_bot")
        return cb.answer

    async def test_window(self):
        with patch("database.time", return_value=100000):
            await self.db.report("1", 2)
            with self.assertRaises(ValueError):
                await self.db.report("1", 2)
        with patch("database.time", return_value=186399):
            await self.db.report("2", 2)
            await self.db.report("3", 2)
            answer = await self.press(4, 2)
            answer.assert_awaited_once_with(REPORT_LIMIT, show_alert=True)
            self.assertEqual((await self.db.counts("4"))[2], 0)
        with patch("database.time", return_value=186400):
            self.assertEqual(await self.db.report("4", 2), 1)
            with self.assertRaises(ReportDenied):
                await self.db.report("5", 2)

    async def test_concurrent_reports(self):
        results = await asyncio.gather(*(self.db.report(str(i), 2) for i in range(1, 8)),
                                       return_exceptions=True)
        self.assertEqual(results.count(1), 3)
        self.assertEqual(sum(isinstance(x, ReportDenied) for x in results), 4)

    async def test_false_reports(self):
        await self.db.register(2, "Имя")
        for i in (1, 2):
            for uid in (2, 3, 4):
                await self.db.report(str(i), uid)
            results = await asyncio.gather(*(self.db.forgive(str(i)) for _ in range(4)))
            self.assertEqual(sum(results), 1)
            for uid in (2, 3, 4):
                user = (await self.db.stats(uid))[0]
                self.assertEqual((user["xp"], user["false_reports"]), (-50*i, i))
        self.assertEqual((await self.db.stats(2))[0]["name"], "Имя")
        self.assertEqual(await self.db.register(3, "Новый"), -100)
        answer = await self.press(3, 3)
        answer.assert_awaited_once_with(REPORT_DISABLED, show_alert=True)
        self.assertFalse(await self.db.banned(3))
        await self.db.publish("deal", 1, "deal", "Товар", -100123456, 9)
        self.assertTrue((await self.db.vote("deal", 3, "gone"))[0])

    async def test_immunity(self):
        for i, xp in enumerate((500, 1500, 4000), 1):
            await self.db.conn.execute("UPDATE users SET xp=? WHERE id=1", (xp,))
            await self.db.conn.commit()
            for uid in range(2, 6):
                await self.press(i, uid)
            self.assertIsNotNone(await self.db.lookup(str(i)))
            self.assertIsNone(await self.db.case(str(i)))
            self.assertEqual(self.bot.send_message.await_count, i)
            self.assertEqual(self.bot.send_message.await_args.args,
                (99, f"⚠️ Пост опытного охотника набрал 3 жалобы, проверь вручную\nhttps://t.me/c/123456/{i}"))
            user = (await self.db.stats(1))[0]
            self.assertEqual((user["xp"], user["strikes"]), (xp, 0))
            self.assertEqual(await self.db.backlog(), [])
        self.bot.delete_message.assert_not_awaited()

    async def test_retry_public(self):
        self.config.channel = "@deals"
        await self.db.conn.execute("UPDATE users SET xp=500 WHERE id=1")
        await self.db.conn.commit()
        self.bot.send_message.side_effect = TelegramAPIError(method=None, message="offline")
        with self.assertLogs(level="WARNING"):
            for uid in (2, 3, 4):
                await self.press(1, uid)
        self.assertEqual((await self.db.backlog())[0][0], "1")
        self.bot.send_message.side_effect = None
        await request_review(self.bot, self.db, self.config, "1")
        await request_review(self.bot, self.db, self.config, "1")
        self.assertEqual(self.bot.send_message.await_count, 2)
        self.assertIn("https://t.me/deals/1", self.bot.send_message.await_args.args[1])
        self.assertEqual(await self.db.backlog(), [])

    async def test_previous_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "old.db"
            con = sqlite3.connect(path)
            con.executescript("""
                CREATE TABLE users(id INTEGER PRIMARY KEY,name TEXT,xp INTEGER,
                                   strikes INTEGER DEFAULT 0,is_banned INTEGER DEFAULT 0);
                INSERT INTO users VALUES(1,'A',499,1,0);
                CREATE TABLE reports(post TEXT, reporter INTEGER, PRIMARY KEY(post,reporter));
                INSERT INTO reports VALUES('a',2);
            """)
            con.close()
            async with Database(path) as db:
                await db.publish("a", 1, "search", "Текст", -100123456, 1)
                await db.report("a", 3)
                await db.report("a", 4)
                self.assertEqual((await db.case("a"))["strike_no"], 2)
                self.assertTrue(await db.forgive("a"))
            async with Database(path) as db:
                self.assertEqual((await db.stats(2))[0]["false_reports"], 1)
                self.assertEqual((await db.stats(1))[0]["xp"], 499)
