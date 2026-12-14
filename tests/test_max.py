import unittest
from io import BytesIO
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from PIL import Image

from config import Config
from database import Database
from delivery import broadcast
from handlers import moderation
from max_bot import MaxBot
from texts import CHANNEL_FOOTER


class MaxTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = await Database(":memory:").__aenter__()
        self.addAsyncCleanup(self.db.__aexit__, None, None, None)
        self.tg = AsyncMock()
        self.sent = NS(chat=NS(id=-1001), message_id=15, photo=[NS(file_id="file")])
        self.tg.send_photo.return_value = self.tg.send_message.return_value = self.sent
        self.config = Config("tg", -1001, "key", 77, max_bot_token="max", max_channel_id="-8")
        self.mx = self.db.max_client = MaxBot(self.tg, self.db, self.config, "test")
        self.mx.request = AsyncMock(return_value={"message": {"body": {"mid": "mx1"}}})
        self.mx.upload = AsyncMock(return_value={"token": "jpeg"})
        raw = BytesIO()
        Image.new("RGB", (20, 10), "red").save(raw, "PNG")
        self.mx.download = AsyncMock(return_value=raw.getvalue())
        await self.db.register(42, "tg")
        self.user = {"user_id": 42, "first_name": "Иван"}

    async def event(self, action="", text="", photos=0):
        msg = {"recipient": {"chat_type": "dialog"}, "sender": self.user,
               "body": {"text": text, "attachments": [
                   {"type": "image", "payload": {"url": "https://example.org"}} for _ in range(photos)]}}
        event = {"message": msg, "update_type": "message_created"}
        if action:
            event.update(update_type="message_callback",
                         callback={"user": self.user, "callback_id": "id", "payload": action})
        await self.mx.handle(event)

    async def draft(self):
        await self.event("deal")
        pid = self.mx.states[42]["pid"]
        for choice in ("food", "0"):
            await self.event(pid + ":" + choice)
        await self.event(photos=2)
        await self.event(pid + ":next")
        for value in ("Чай", "100", "20", "Лента"):
            await self.event(text=value)
        self.assertEqual(self.mx.states[42]["step"], "preview")
        return pid

    async def test_allow(self):
        pid = await self.draft()
        with patch("media.vision_request", return_value="ALLOW") as vision:
            await self.event(pid + ":publish")
            await self.event(pid + ":publish")
        self.tg.send_photo.assert_awaited_once()
        raw = self.tg.send_photo.await_args.args[1].data
        self.assertEqual(vision.await_args.args[0], [raw])
        self.assertEqual(Image.open(BytesIO(raw)).size, (40, 10))
        self.assertEqual((await self.db.stats(-42))[0]["xp"], 80)
        self.assertEqual((await self.db.stats(42))[0]["xp"], 0)
        self.assertEqual((await self.db._one("SELECT mid FROM max_outbox"))[0], "mx1")
        self.assertIn(CHANNEL_FOOTER, self.tg.send_photo.await_args.kwargs["caption"])
        channel = next(c.args[2] for c in self.mx.request.await_args_list if c.kwargs.get("chat_id") == -8)
        self.assertTrue(channel["text"].endswith("@se14899999_bot"))
        self.assertEqual(channel["attachments"][0]["type"], "image")

    async def test_block_and_unban(self):
        pid = await self.draft()
        with patch("media.vision_request", return_value="BLOCK"):
            await self.event(pid + ":publish")
        self.tg.send_photo.assert_not_awaited()
        self.assertTrue(await self.db.banned(-42))
        self.assertFalse(await self.db.banned(42))
        call = self.tg.send_message.await_args
        self.assertEqual(call.args[0], 77)
        self.assertEqual(call.kwargs["reply_markup"].inline_keyboard[0][0].callback_data, "unban:max:42")
        self.assertTrue(await moderation.restore_access(self.tg, self.db, -42, 15))
        self.assertFalse(await self.db.banned(-42))
        self.assertEqual(self.mx.request.await_args.kwargs["user_id"], 42)

    async def test_fail_closed(self):
        pid = await self.draft()
        with patch("media.vision_request", return_value=None):
            await self.event(pid + ":publish")
        self.tg.send_photo.assert_not_awaited()
        self.assertFalse(await self.db.banned(-42))
        self.assertIsNone(await self.db.lookup(pid))

    async def test_search(self):
        await self.event("search")
        await self.event(text="Ищу кеды")
        pid = self.mx.states[42]["pid"]
        await self.event(pid + ":clothes")
        await self.event(pid + ":publish")
        self.assertEqual((await self.db.lookup(pid))["author"], -42)
        self.assertEqual((await self.db.stats(-42))[0]["xp"], 0)

    async def test_retry(self):
        self.mx.request.side_effect = TimeoutError()
        sent, mid = await broadcast(self.tg, self.db, -1001, "pid", CHANNEL_FOOTER, None, "test")
        self.assertIsNone(mid)
        await self.db.publish("pid", 42, "search", CHANNEL_FOOTER, -1001, sent.message_id, mid=mid)
        self.mx.request.side_effect = None
        row = await self.db._one("SELECT *,0 AS removed FROM max_outbox JOIN posts ON posts.id=post")
        await self.mx.forward(row)
        self.assertEqual((await self.db._one("SELECT mid FROM max_outbox"))[0], "mx1")
        self.tg.send_message.assert_awaited_once()
        self.assertEqual((await self.db.lookup("pid"))["max_message_id"], "mx1")

    async def test_discovery(self):
        self.mx.config = Config("tg", -1001, "key", 77, max_bot_token="max")
        self.mx.request.return_value = {"type": "channel"}
        await self.mx.handle({"update_type": "bot_added", "chat_id": -88})
        self.assertEqual(await self.mx.resolve(), -88)
        await self.mx.remember(-89)
        with self.assertRaisesRegex(Exception, "MAX_CHANNEL_ID"):
            await self.mx.resolve()


    async def test_manual_telegram_approval(self):
        await self.db.queue_review("review", 42, None, "file", "Товар", None)
        self.tg.download.return_value = BytesIO(b"jpeg")
        await moderation.apply_decision(self.tg, self.db, self.config, "approve",
                                        await self.db.draft("review"))
        self.mx.upload.assert_awaited_once_with(b"jpeg")
        self.assertEqual((await self.db._one("SELECT mid FROM max_outbox"))[0], "mx1")
        self.assertEqual((await self.db.stats(42))[0]["xp"], 50)

    async def test_disabled(self):
        self.db.max_client = None
        self.assertEqual(Config("tg", -1001, "", 77).max_bot_token, "")
        sent, mid = await broadcast(self.tg, self.db, -1001, "post", "text", None, "bot")
        await self.db.publish("post", 42, "search", "text", -1001, sent.message_id, mid=mid)
        self.assertIsNone(await self.db._one("SELECT * FROM max_outbox"))
        self.mx.request.assert_not_awaited()

    async def test_failed_telegram_send(self):
        self.tg.send_message.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            await broadcast(self.tg, self.db, -1001, "post", "text", None, "bot")
        self.mx.request.assert_awaited_with("DELETE", "/messages", message_id="mx1")
