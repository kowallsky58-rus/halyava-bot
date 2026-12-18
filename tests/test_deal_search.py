import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import keyboards as kb
from compact_posts import compact
from database import Database
from pricing import Discount
from texts import caption
from deal_search import PROMPT
from max_bot import MaxBot
from config import Config
from handlers.deal_search import post_search

def body(title="Кофе <&>", shop="Коллаж", district="Центр"):
    return caption(dict(description=title, shop=shop, district=district, category="#еда",
        discount=Discount(10000,30000)), NS(first_name="Иван", username=None), 0)

class SearchTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = await self.enterAsyncContext(Database(":memory:"))
        await self.db.register(1, "Иван")

    async def test_search_filters_and_limit(self):
        for i in range(12):
            await self.db.publish(str(i), 1, "deal", body(), -1001, i+1, mid=f"mid.{i}")
        self.assertEqual(len(await self.db.find_deals("КОФЕ колЛАЖ")), 10)
        self.assertEqual((await self.db.find_deals("центр", category="#еда"))[0]["id"], "11")
        self.assertEqual(await self.db.find_deals("кофе", district="Арбеково"), [])
        for uid in (2,3,4):
            await self.db.vote("11", uid, "gone")
        self.assertNotIn("11", [r["id"] for r in await self.db.find_deals("кофе")])
        async with self.db.transaction():
            await self.db.conn.execute("UPDATE users SET xp=0 WHERE id=1")
        for uid in (5,6,7):
            await self.db.report("10", uid)
        self.assertNotIn("10", [r["id"] for r in await self.db.find_deals("кофе")])

    def test_compact_format(self):
        text = compact(body())
        self.assertEqual(text.splitlines(), [
            "🔥 -67% | Кофе &lt;&amp;&gt;",
            "💸 100 ₽ вместо <s>300 ₽</s> (выгода 200 ₽)",
            "📍 Коллаж (#центр)", "#еда · Нашёл: 🐣 Иван"])
        self.assertTrue(compact(body(), 2).startswith("⚡ ДВИЖ (2)"))
        self.assertTrue(compact(body(), 2, 3).startswith("❌ РАЗОБРАНО | <s>"))
        rows = kb.reactions("p", 2, 1, 0).inline_keyboard
        self.assertEqual([b.text for b in rows[0]], ["🔥 2","💨 1","⚠️ 0"])
        self.assertTrue(rows[1][0].url.endswith("?start=search"))

    async def test_max_deeplink_and_empty(self):
        mx = MaxBot(AsyncMock(), self.db, Config("t", -1001, "", 77), "bot")
        mx.say = AsyncMock()
        await mx.handle(dict(update_type="bot_started", payload="search", user={"user_id":42, "first_name":"Маша"}))
        self.assertEqual(mx.say.await_args.args[1], PROMPT)
        d = mx.states[42]
        await mx.step(NS(id=-42), 0, "", "несуществующий товар", [])
        self.assertIn("Ничего", mx.say.await_args.args[1])
        await mx.step(NS(id=-42), 0, d["pid"]+":ask", "", [])
        self.assertEqual(mx.states[42]["query"], "несуществующий товар")
        self.assertEqual(mx.states[42]["step"], "category")

    async def test_navigator_admin(self):
        bot = AsyncMock()
        msg = NS(from_user=NS(id=77), photo=[], bot=bot, answer=AsyncMock())
        config = Config("t",-1001,"",77)
        await post_search(msg, config, self.db, "testbot")
        self.assertEqual(bot.send_message.await_args.kwargs["reply_markup"].inline_keyboard[0][0].url,
                         "https://t.me/testbot?start=search")
        msg.from_user.id=5
        await post_search(msg, config, self.db, "testbot")
        bot.send_message.assert_awaited_once()
