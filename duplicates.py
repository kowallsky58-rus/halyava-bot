"""48-hour matching uses original immutable captions, never photos or edited badges."""
import asyncio
import re
import unicodedata
from contextlib import asynccontextmanager
from dataclasses import dataclass
from difflib import SequenceMatcher
from functools import lru_cache

from pricing import kopecks
from reactions import refresh

STOP = set("и в во на для из по от до за с со без к у а или для цена скидка акция супер выгодно товар халява вместо всего только поштучно".split())
PLACE = set("магазин супермаркет гипермаркет тц трц ул улица дом д проспект пр пенза г".split())
LINE = re.compile(r"\n(\d{1,12}(?:[.,]\d{1,2})?)₽ вместо \d+(?:[.,]\d+)?₽[^\n]*\n\n📍 ")


def words(text):
    text = unicodedata.normalize("NFKC", text).casefold().replace("ё", "е")
    text = re.sub(r"(?<=\d),(?=\d)", ".", text)
    return re.findall(r"[^\W\d_]+|\d+(?:\.\d+)?", text)


@dataclass(frozen=True)
class DealKey:
    title: frozenset
    district: str
    shop: tuple
    price: int


@lru_cache(maxsize=2048)
def parse(body):
    _, _, content = body.partition("\n\n")
    offer, _, _ = content.rpartition("\nНашёл:")
    price = next(reversed(list(LINE.finditer(offer))), None)
    if not price:
        return None
    district, sep, shop = offer[price.end():].partition(" · ")
    if not sep:
        return None
    tokens = words(offer[:price.start()])
    return DealKey(frozenset(tokens) - STOP or frozenset(tokens),
                   " ".join(words(district)), tuple(w for w in words(shop) if w not in PLACE),
                   kopecks(price[1]))


def same_place(a, b):
    if a.district and a.district != "другой район" and a.district == b.district:
        return True
    if not a.shop or not b.shop:
        return False
    if a.shop == b.shop:
        return True
    # Match the store name even with different address suffixes, or a full street + number.
    def parts(shop):
        n = next((i for i, t in enumerate(shop) if t.isdigit()), len(shop))
        return shop[:n], shop[n-1:n+1] if 0 < n < len(shop) else ()
    x, ax = parts(a.shop)
    y, ay = parts(b.shop)
    if ax and ay and len(x) == len(y) == 1:
        return ax == ay
    return bool((ax and ax == ay) or (x and y and x[0] == y[0] and len(x[0]) >= 4))


def similar(a, b):
    if not a or not b or abs(a.price - b.price) * 10 > a.price or not same_place(a, b):
        return False
    x, y = a.title, b.title
    if not x or not y:
        return False
    # Do not let a shared weight alone identify a product.
    shared = x & y
    if any(w.isalpha() for w in shared) and 5 * len(shared) >= 3 * max(len(x), len(y)):
        return True
    # An omitted package size should not change an otherwise identical product name.
    def name(tokens):
        return {t for t in tokens if t.isalpha() and t not in {"кг", "г", "гр", "л", "мл", "шт"}}
    if name(x) == name(y) and len(name(x)) >= 2 and (
            not any(w[0].isdigit() for w in x) or not any(w[0].isdigit() for w in y)):
        return True
    left, right = " ".join(sorted(x)), " ".join(sorted(y))
    return left == right or (min(len(left), len(right)) >= 5 and
        SequenceMatcher(None, left, right, autojunk=False).ratio() >= .88)


class Reservations:
    """Serialize competing drafts only, without holding the SQLite lock during I/O."""
    def __init__(self):
        self.pending = {}
        self.changed = asyncio.Condition()

    @asynccontextmanager
    async def hold(self, body):
        key = parse(body)
        if not key:
            yield
            return
        token = object()
        async with self.changed:
            await self.changed.wait_for(lambda: not any(similar(old, key) for old in self.pending.values()))
            self.pending[token] = key
        try:
            yield
        finally:
            async with self.changed:
                del self.pending[token]
                self.changed.notify_all()


def link(post, channel):
    mid = post["tg_message_id"]
    if not mid:
        return ""
    target = str(channel)
    path = target[1:] if target.startswith("@") else "c/" + str(post["channel"]).removeprefix("-100")
    return f"\n\nОригинал: https://t.me/{path}/{mid}"


async def check(bot, db, channel, uid, body, draft=None):
    from handlers.moderation import locks
    key = parse(body)
    if not key:
        return None
    for post in await db.active_deals():
        if not similar(parse(post["body"]), key):
            continue
        pid = post["id"]
        async with locks[hash(pid) % len(locks)]:
            status = await db.confirm_duplicate(pid, uid, draft)
            if status is None:
                continue
            if status == "own":
                text = "⚡ Ты уже выкладывал эту скидку! Повторно XP не начисляются."
            elif status == "repeat":
                text = "⚡ Твоё подтверждение уже учтено! Спасибо за помощь."
            else:
                text = ("⚡ Эту скидку уже успел выложить другой охотник! Твоё фото засчитано "
                        "как подтверждение актуальности наличия в магазине (+3 XP)")
                if status == "added":
                    await refresh(bot, db, pid)
            return text + link(post, channel)
    return None
