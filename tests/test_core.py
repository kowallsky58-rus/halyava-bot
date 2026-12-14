import asyncio
import sqlite3
import unittest
from types import SimpleNamespace

from database import Database
from texts import CHANNEL_FOOTER, public_stored_body, caption, display, profile, promotion, rank


class TextTests(unittest.TestCase):
    def test_ranks(self):
        for index, name in enumerate(("🐣 Новичок", "🏹 Охотник", "⚡ Профи",
                                      "🔥 Легенда", "🎓 Магистр")):
            low, high = (0, 150, 500, 1500, 4000, 1000000)[index:index+2]
            self.assertEqual(rank(low), name)
            self.assertEqual(rank(high-1), name)
            if low:
                self.assertIn(name, promotion(low-1, low))
            self.assertEqual(promotion(low, low+50), "")

    def test_name(self):
        person = SimpleNamespace(first_name="Анна", username="anna", full_name="Анна К.")
        data = {"query": "Кеды @AnNa в @shop_name", "category": "#одежда"}
        body = caption(data, person, 150)
        self.assertIn("Ищет: 🏹 Охотник Анна\n", body)
        self.assertIn("Кеды Анна в @shop_name", body)
        for first in (None, " ", "@anna", "t.me/anna"):
            person.first_name = first
            self.assertIn("Ищет: 🏹 Охотник Охотник\n", caption(data, person, 150))
        self.assertEqual(display(person), "@anna")

    def test_legacy_public_caption(self):
        old = "Кеды @anna\nНашёл: 🐣 Новичок @anna\n\n#одежда #центр"
        clean = "Кеды Охотник\nНашёл: 🐣 Новичок Охотник\n\n#одежда #центр"
        clean += "\n\n" + CHANNEL_FOOTER
        self.assertEqual(public_stored_body(old), clean)
        self.assertEqual(public_stored_body(clean), clean)


class StorageTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = await self.enterAsyncContext(Database(":memory:"))
        await self.db.register(1, "Маша")
        self.assertEqual(await self.db.publish("a", 1, "deal", "Товар", -1001, 7), (0, 50))

    async def test_votes(self):
        with self.assertRaises(ValueError):
            await self.db.vote("a", 1, "caught")
        self.assertEqual(await self.db.vote("a", 2, "caught"), (True, 1, 0, (50, 150)))
        self.assertEqual(await self.db.vote("a", 2, "gone"), (True, 1, 1, None))
        for uid in (3, 4, 5):
            self.assertEqual((await self.db.vote("a", uid, "gone"))[2], min(3, uid-1))
        self.assertEqual((await self.db.vote("a", 5, "gone"))[2], 3)
        stats = await self.db.stats(1)
        self.assertEqual(stats[3:], (1, 1))
        self.assertIn("350 XP", profile(*stats))

    async def test_race(self):
        results = await asyncio.gather(*(self.db.vote("a", 8, "caught") for _ in range(25)))
        self.assertEqual(sum(r[0] for r in results), 1)
        self.assertEqual(await self.db.register(1, "Новое имя"), 150)

    async def test_search_and_rollback(self):
        with self.assertRaises(sqlite3.IntegrityError):
            await self.db.publish("a", 1, "deal", "Повтор", -1001, 8)
        self.assertEqual(await self.db.publish("b", 1, "search", "Хочу", -1001, 8), (50, 50))
        self.assertEqual((await self.db.lookup("b"))["author"], 1)
        with self.assertRaises(ValueError):
            await self.db.vote("b", 7, "caught")

    async def test_leaders(self):
        for i in range(2, 9):
            await self.db.register(i, str(i))
        await self.db.publish("b", 8, "deal", "Кеды", -1001, 8)
        await self.db.vote("b", 2, "caught")
        _, pos, top, _, _ = await self.db.stats(1)
        self.assertEqual(pos, 2)
        self.assertEqual([row["id"] for row in top], [8, 1, 2, 3, 4])
