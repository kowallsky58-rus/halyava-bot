import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.types import Message
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

import keyboards as kb
from database import Database
from handlers import moderation, post_deal, request_deal
from publishing import publish, select_category
from states import Deal, Search
from texts import CHANNEL_FOOTER, caption
from pricing import parse_prices


class CategoryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = await self.enterAsyncContext(Database(":memory:"))
        self.state = FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=9, chat_id=1, user_id=1))
        self.user = NS(id=1, username="anna", first_name="Алина")
        self.bot = AsyncMock()
        self.msg = MagicMock(spec=Message)
        self.msg.from_user = NS(id=9, username="bot")
        self.msg.chat = NS(id=1)
        self.msg.message_id = 12
        self.msg.answer = AsyncMock(return_value=self.msg)
        self.msg.answer_photo = AsyncMock(return_value=NS(photo=[NS(file_id="image")]))
        self.msg.edit_text = AsyncMock()
        self.msg.edit_reply_markup = AsyncMock()
        self.cb = NS(message=self.msg, from_user=self.user, data="category:clothes",
                     answer=AsyncMock(), bot=self.bot)

    def test_grid_and_tags(self):
        rows = kb.categories().inline_keyboard
        self.assertEqual([len(row) for row in rows], [2, 2, 2])
        keys = [button.callback_data.split(":")[1] for row in rows for button in row]
        self.assertEqual([kb.CATEGORIES[key][1] for key in keys],
                         ["#еда", "#одежда", "#бытхим", "#дом", "#услуги", "#разное"])
        for key in keys:
            tag = kb.CATEGORIES[key][1]
            body = caption(dict(category=tag, discount=parse_prices("590 2590"), description="Товар", district="Северо-Западный район",
                                shop="ТЦ"), self.user, 0)
            self.assertEqual(body.splitlines()[-3], tag + " #северозападныйрайон")

    def test_channel_button(self):
        for markup in (kb.search("a", "bot", 3), kb.reactions("a", 1, 2, 3)):
            button, = markup.inline_keyboard[-1]
            self.assertEqual(button.text, "🔍 Поиск / ➕ Закинуть")
            self.assertTrue(button.url.endswith("?start=search"))
            self.assertIsNone(button.callback_data)

    async def send_preview(self, expected):
        pid = (await self.state.get_data())["pid"]
        self.cb.data = "publish:" + pid
        sent = NS(chat=NS(id=-1001), message_id=5)
        self.bot.send_photo.return_value = self.bot.send_message.return_value = sent
        await publish(self.cb, self.state, self.db, NS(channel=-1001, admin_id=1), "bot")
        post = await self.db.lookup(pid)
        self.assertEqual(post["author"], 1)
        from compact_posts import compact, clean
        self.assertEqual(compact(post["body"]) if post["kind"] == "deal" else clean(post["body"]), expected)
        self.assertIsNone(await self.state.get_state())

    async def submit_deal(self, pid, config, price=500):
        await self.state.set_data(dict(pid=pid, photo="image", description="Кеды", shop="ТЦ",
                                       district="Центр", category="#одежда", discount=parse_prices(f"{price} 2500")))
        await self.state.set_state(Deal.preview)
        self.cb.data = "publish:" + pid
        await publish(self.cb, self.state, self.db, config, "bot")

    @patch("publishing.screen_photo", side_effect=[None, None, "ALLOW"])
    async def test_reserve_queue_and_duplicate_decisions(self, screen):
        config = NS(channel=-1001, admin_id=99, vision_key="key")
        self.bot.send_photo.side_effect = [
            NS(chat=NS(id=cid), message_id=i)
            for i, cid in enumerate([99, -1001, 99, -1001, -1001], 1)]
        admin_msg = MagicMock(spec=Message)
        admin_msg.text = "Автор: @anna"
        admin_msg.chat = NS(id=99)
        admin_msg.edit_text = AsyncMock()
        admin = NS(message=admin_msg, from_user=NS(id=99), bot=self.bot, answer=AsyncMock())
        for i in range(2):
            pid = str(i)
            await self.submit_deal(pid, config, price=500 - i * 200)
            draft = await self.db.draft(pid)
            self.assertEqual(self.bot.send_photo.await_args.args[0], 99)
            self.assertIn("@anna", self.bot.send_message.await_args.args[1])
            self.assertIsNone(await self.db.lookup(pid))
            self.assertEqual((await self.db.stats(1))[0]["xp"], i * 80)
            self.cb.data = admin.data = "approve:" + pid
            await moderation.decide_review(self.cb, self.db, config)
            self.assertIsNotNone(await self.db.draft(pid))
            await moderation.decide_review(admin, self.db, config)
            await moderation.decide_review(admin, self.db, config)
            self.assertEqual((await self.db.lookup(pid))["body"], draft["body"])
            self.assertEqual(self.bot.send_photo.await_args.kwargs["reply_markup"], kb.reactions(pid))
            self.assertEqual(self.bot.send_message.await_args.args, (1, "🎉 Твой пост одобрен и уже в канале!"))
        await self.submit_deal("third", config, price=100)
        self.assertIsNone(await self.db.draft("third"))
        self.assertEqual(self.bot.send_photo.await_count, 5)
        self.assertEqual((await self.db.stats(1))[0]["xp"], 240)

    async def test_publish_legacy_draft_with_private_handle(self):
        await self.db.register(1, "@anna")
        await self.db.queue_review("old", 1, "anna", "image",
                                   "Кеды\nНашёл: 🐣 Новичок @anna\n\n#одежда #центр", None)
        self.bot.send_photo.return_value = NS(chat=NS(id=-1001), message_id=42)
        await moderation.apply_decision(self.bot, self.db, NS(channel=-1001, admin_id=99),
                                        "approve", await self.db.draft("old"))
        published = self.bot.send_photo.await_args.kwargs["caption"]
        self.assertIn("Нашёл: 🐣 Новичок Охотник", published)
        self.assertNotIn("@anna", published)
        from compact_posts import compact
        self.assertEqual(compact((await self.db.lookup("old"))["body"]), published)

    @patch("publishing.screen_photo", return_value=None)
    async def test_rejection_blocks_other_pending_drafts(self, screen):
        config = NS(channel=-1001, admin_id=99, vision_key="key")
        self.bot.send_photo.return_value = NS(message_id=5)
        await self.submit_deal("a", config)
        await self.submit_deal("b", config)
        self.cb.from_user = NS(id=99)
        self.cb.message.chat = NS(id=99)
        self.cb.message.text = "Автор: @anna"
        self.cb.data = "reject:a"
        await moderation.decide_review(self.cb, self.db, config)
        self.cb.data = "approve:b"
        await moderation.decide_review(self.cb, self.db, config)
        self.assertIsNone(await self.db.draft("a"))
        self.assertIsNone(await self.db.draft("b"))
        self.assertTrue(await self.db.banned(1))
        self.assertTrue(await self.db.unban(1))
        self.assertFalse(await self.db.banned(1))
        self.assertEqual((await self.db.stats(1))[0]["xp"], 0)
        self.assertEqual(self.bot.send_photo.await_count, 2)

    @patch("publishing.screen_photo", side_effect=["ALLOW", "ALLOW", "BLOCK"])
    async def test_shield_blocks_experienced_author(self, screen):
        config = NS(channel=-1001, admin_id=99, vision_key="key")
        self.bot.send_photo.side_effect = [NS(chat=NS(id=-1001), message_id=i) for i in [3, 4]]
        self.bot.send_message.return_value = NS(message_id=12)
        for pid, price in (("one", 500), ("two", 300), ("three", 100)):
            await self.submit_deal(pid, config, price)
        self.assertEqual(screen.await_count, 3)
        screen.assert_awaited_with(self.bot, "image", config)
        self.assertEqual(self.bot.send_photo.await_count, 2)
        self.assertTrue(await self.db.banned(1))
        self.assertEqual((await self.db.stats(1))[0]["xp"], 160)
        self.assertIsNone(await self.db.lookup("three"))
        self.assertIsNone(await self.state.get_state())
        self.assertEqual(self.msg.answer.await_args.args[0],
                         "🚫 Публикация отклонена фильтром безопасности. Аккаунт заблокирован")
        self.bot.send_message.assert_awaited_once()
        chat, notice = self.bot.send_message.await_args.args
        self.assertEqual(chat, 99)
        self.assertEqual(notice, "🛡 ИИ-щит заблокировал публикацию\n"
                                 "Автор: Алина (@anna, ID: 1)\nТовар: Кеды")
        options = self.bot.send_message.await_args.kwargs
        self.assertTrue(options["link_preview_options"].is_disabled)
        button = options["reply_markup"].inline_keyboard[0][0]
        self.assertEqual((button.text, button.callback_data), ("🔓 Разбанить пользователя", "unban:1"))
        self.cb.data = button.callback_data
        self.cb.message.chat = NS(id=99)
        await moderation.unban_button(self.cb, self.db, config)
        self.assertTrue(await self.db.banned(1))
        self.cb.from_user = NS(id=99)
        await moderation.unban_button(self.cb, self.db, config)
        self.assertFalse(await self.db.banned(1))
        self.bot.send_message.assert_awaited_with(1, moderation.UNBAN_TEXT)
        status = self.cb.message.edit_reply_markup.await_args.kwargs["reply_markup"].inline_keyboard[0][0]
        self.assertEqual(status.text, "✅ Пользователь 1 разблокирован")
        await moderation.unban_button(self.cb, self.db, config)
        self.assertEqual(self.bot.send_message.await_count, 2)
        await self.db.block_photo("four", 1, None, "Алина", "Сапоги")
        await moderation.unban_button(self.cb, self.db, config)
        self.assertTrue(await self.db.banned(1))
        self.msg.from_user = NS(id=99)
        self.msg.bot = self.bot
        await moderation.unban(self.msg, NS(args="1"), self.db, config)
        self.assertFalse(await self.db.banned(1))
        self.msg.answer.assert_awaited_with("✅ Пользователь 1 успешно разблокирован")
        self.assertEqual(self.bot.send_message.await_count, 3)

    @patch("publishing.screen_photo")
    async def test_bypass(self, screen):
        self.bot.send_photo.side_effect = [NS(chat=NS(id=-1001), message_id=i) for i in [3, 4]]
        for admin, key in [(99, ""), (1, "key")]:
            await self.submit_deal(str(admin), NS(channel=-1001, admin_id=admin, vision_key=key),
                                   price=300 if key else 500)
        screen.assert_not_awaited()
        self.assertEqual((await self.db.stats(1))[0]["xp"], 160)

    async def test_search(self):
        self.msg.text = "Ищу кеды"
        await request_deal.query(self.msg, self.state)
        self.assertEqual(await self.state.get_state(), Search.category.state)
        await select_category(self.cb, self.state, self.db)
        self.assertEqual(await self.state.get_state(), Search.preview.state)
        preview = self.msg.answer.await_args.args[0]
        self.assertIn("Ищет: 🐣 Новичок Алина", preview)
        self.assertNotIn("@anna", preview)
        self.assertEqual(preview.count("#ищухаляву"), 1)
        self.assertEqual(preview.splitlines()[-1], "#ищухаляву #одежда")
        self.assertNotIn(CHANNEL_FOOTER, preview)
        await self.send_preview(preview)
        self.assertEqual(self.bot.send_message.await_args.args[1], preview)

    async def test_deal_and_stale_buttons(self):
        await self.state.update_data(photo="image")
        self.msg.text = "Кеды 500₽"
        await post_deal.description(self.msg, self.state)
        self.assertEqual(await self.state.get_state(), Deal.prices.state)
        self.msg.text = "500 2500"
        await post_deal.prices(self.msg, self.state)
        self.assertEqual(await self.state.get_state(), Deal.category.state)
        self.msg.message_id = 11
        await select_category(self.cb, self.state, self.db)
        self.assertNotIn("category", await self.state.get_data())
        self.msg.message_id = 12
        await select_category(self.cb, self.state, self.db)
        self.assertEqual(await self.state.get_state(), Deal.district.state)
        self.cb.data = "category:food"
        await select_category(self.cb, self.state, self.db)
        self.msg.text = "Арбеково"
        await post_deal.district(self.msg, self.state)
        self.msg.text = "ТЦ"
        self.msg.from_user = self.user
        await post_deal.shop(self.msg, self.state, self.db)
        preview = self.msg.answer_photo.await_args.kwargs["caption"]
        self.assertIn("#арбеково", preview.splitlines()[2])
        self.assertNotIn(CHANNEL_FOOTER, preview)
        await self.send_preview(preview)
        self.assertEqual(self.bot.send_photo.await_args.kwargs["caption"], preview)
        self.assertIn("Нашёл: 🐣 Алина", preview)
        self.assertNotIn("@anna", preview)
        self.assertTrue(preview.startswith("🔥 -80% |"))
        self.assertIn("500 ₽ вместо <s>2500 ₽</s> (выгода 2000 ₽)", preview)
        self.assertEqual((await self.db.stats(1))[0]["xp"], 80)
        self.assertIn("+80 XP", self.msg.answer.await_args.args[0])
