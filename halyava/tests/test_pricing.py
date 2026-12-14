import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

import keyboards as kb
from handlers import post_deal
from pricing import parse_prices, rub
from states import Deal


class Prices(unittest.IsolatedAsyncioTestCase):
    def test_thresholds(self):
        for pair, pct, prefix, xp in [
            ("590 2590", 77, "💣 ХАЛЯВА!", 50),
            ("27000 30000", 10, "Выгода 3000₽ (-10%)", 50),
            ("17000 20000", 15, "💎 КРУПНЫЙ УЛОВ · Выгода 3000₽ (-15%)", 50),
            ("71000 100000", 29, "💎", 50),
            ("70 100", 30, "🔥 ИНТЕРЕСНО", 50),
            ("51 100", 49, "🔥", 50),
            ("50 100", 50, "💣", 50),
            ("21 100", 79, "💣", 50),
            ("20.5 100", 80, "🤯", 80),
            ("0 100", 100, "🤯", 80),
        ]:
            with self.subTest(pair=pair):
                d = parse_prices(pair)
                self.assertEqual((d.accepted, d.percent, d.reward), (True, pct, xp))
                self.assertTrue(d.heading.startswith(prefix))
        self.assertFalse(parse_prices("17000,01 20000").accepted)
        self.assertEqual(rub(parse_prices("59,90₽ вместо 100₽").diff), "40,10")

    async def asyncSetUp(self):
        self.state = FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=2, user_id=2))
        await self.state.set_state(Deal.description)
        await self.state.update_data(photo="abc")
        self.msg = NS(text="Кеды 42", answer=AsyncMock())

    async def test_retry_and_reject(self):
        await post_deal.description(self.msg, self.state)
        for pair in ("", "100", "100 0", "0 0", "100 100", "120 100", "-1 100", "1 2 3", "1.005 100"):
            self.msg.text = pair
            await post_deal.prices(self.msg, self.state)
            self.assertEqual(await self.state.get_state(), Deal.prices.state)
            self.assertEqual((await self.state.get_data())["photo"], "abc")
        self.msg.text = "710 1000"
        await post_deal.prices(self.msg, self.state)
        self.assertIsNone(await self.state.get_state())
        self.assertEqual(await self.state.get_data(), {})
        self.msg.answer.assert_awaited_with(
            "😅 Скидка всего 29% (выгода 290₽) — для нашего канала слабовато! "
            "Пропускаем скидки от 30% или крупную выгоду от 3000₽", reply_markup=kb.menu)

    async def test_vision(self):
        await self.state.update_data(idea="Кеды (42), 590₽ вместо 2 590₽")
        self.msg.text = kb.CONFIRM
        await post_deal.description(self.msg, self.state)
        data = await self.state.get_data()
        self.assertEqual(await self.state.get_state(), Deal.category.state)
        self.assertEqual(data["description"], "Кеды (42)")
        self.assertEqual(data["discount"], parse_prices("590 2590"))

    async def test_decimal_comma(self):
        self.msg.text = "Кеды 590,50₽ вместо 1000₽"
        await post_deal.description(self.msg, self.state)
        self.assertNotIn("discount", await self.state.get_data())
        self.msg.text = "Кеды 42, 590,50₽ вместо 1000₽"
        await post_deal.description(self.msg, self.state)
        data = await self.state.get_data()
        self.assertEqual(data["discount"].percent, 41)
        self.assertEqual(data["description"], "Кеды 42")

    async def test_manual_offer(self):
        self.msg.text = "Телевизор, 27000₽ вместо 30000₽"
        await post_deal.description(self.msg, self.state)
        self.assertEqual(await self.state.get_state(), Deal.category.state)
        self.assertEqual((await self.state.get_data())["discount"].diff, 300000)
