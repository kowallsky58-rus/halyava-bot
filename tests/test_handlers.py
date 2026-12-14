import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiogram.types import Chat, Message

from texts import CHANNEL_FOOTER
from database import Database
from handlers.channel_callbacks import vote


class ChannelTests(unittest.IsolatedAsyncioTestCase):
    async def test_badge_and_notifications(self):
        db = await self.enterAsyncContext(Database(":memory:"))
        await db.register(1, "Лена")
        await db.publish("a", 1, "deal", "Пальто", -1001, 7)
        bot = AsyncMock()
        message = Message(chat=Chat(id=-1001, type="channel"), message_id=7, date=1700000000)
        for uid, action in [(1, "caught"), (2, "caught"), (2, "caught"),
                            (3, "gone"), (4, "gone"), (5, "gone")]:
            callback = SimpleNamespace(message=message, data=action+":a", bot=bot,
                                       from_user=SimpleNamespace(id=uid), answer=AsyncMock())
            await vote(callback, db)
        bot.send_message.assert_awaited_once()
        self.assertIn("Охотник", bot.send_message.await_args.args[1])
        edits = bot.edit_message_caption.await_args_list
        self.assertEqual(edits[-2].kwargs["caption"], "Пальто\n\n" + CHANNEL_FOOTER)
        self.assertEqual(edits[-1].kwargs["caption"], "❌ УЖЕ РАЗОБРАЛИ · Полка пуста\n\n<s>Пальто</s>\n\n" + CHANNEL_FOOTER)
