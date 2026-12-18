import asyncio
import duplicates
import logging
import re
import secrets
from contextlib import suppress
from time import monotonic
from types import SimpleNamespace

from aiogram.exceptions import TelegramAPIError
from PIL import Image

import keyboards as kb
import media
from delivery import broadcast, max_text, notify, DeliveryError
from database import GONE_LIMIT
from reactions import refresh, reward_notice
from handlers.moderation import locks, DENIED, author_locks, deliver_review
from max_api import MaxAPI, MaxError
from pricing import AMOUNT, Discount, kopecks
from texts import caption, profile, promotion, public_name
from compact_posts import compact, clean
from deal_search import PROMPT, NAV_TEXT, NAV_LABEL, EMPTY, MAX_BOT, filters, select, request_text, tg_link, result_label
from handlers.moderation import deliver, request_review

def cb_button(label, value):
    return {"type": "callback", "text": label, "payload": value}

def url_button(label, url):
    return {"type": "link", "text": label, "url": url}


MENU = [(kb.FIND, "find"), (kb.ADD, "deal"), (kb.ASK, "search"), (kb.ME, "profile"),
        ("ℹ️ Как это работает", "help")]
HELP = ("Пришли товар и ценник на одном или двух фото. ИИ проверит снимки. "
        "Принимаем скидки от 30% или с экономией от 3000 ₽. "
        "За находку — 50 XP, от 80% — 80 XP. "
        "Ищешь товар? Выбери «Позвать халяву» и укажи бюджет. "
        "Посты выходят в Telegram и MAX. /cancel — отменить.")


class MaxBot(MaxAPI):
    def __init__(self, bot, db, config, bot_name):
        super().__init__(config, db)
        self.bot = bot
        self.bot_name = bot_name
        self.states = {}
        self.edit_lock = asyncio.Lock()
        self.next_edit = 0

    def search_url(self):
        return f"https://max.ru/{getattr(self.config, 'max_bot_name', MAX_BOT)}?start=search"

    def deal_rows(self, pid, counts=(0, 0, 0), closed=False):
        caught, gone, reports = counts
        rows = [] if closed else [[cb_button(f"🔥 {caught}", "caught:"+pid),
            cb_button(f"💨 {gone}", "gone:"+pid), cb_button(f"⚠️ {reports}", "report:"+pid)]]
        return rows + [[url_button("🔍 Поиск / ➕ Закинуть", self.search_url())]]

    async def edit_deal(self, mid, text, closed, *, pid=None, counts=(0,0,0)):
        payload = {"text": text, "format": "html"}
        if pid is not None or closed:
            message = await self.request("GET", f"/messages/{mid}")
            images = []
            for item in message["body"].get("attachments") or []:
                if item["type"] == "image":
                    src = item["payload"]
                    key = "token" if src.get("token") else "url"
                    images.append({"type": "image", "payload": {key: src[key]}})
            if not images:
                raise MaxError("Нет фото для обновления")
            payload["attachments"] = images + ([self.keyboard(self.deal_rows(pid, counts, closed))] if pid else [])
        async with self.edit_lock:
            await asyncio.sleep(max(0, self.next_edit - monotonic()))
            self.next_edit = monotonic() + 0.55
            await self.request("PUT", "/messages", payload, message_id=mid)

    async def post_navigator(self, photo=None):
        image = await self.upload((await self.bot.download(photo)).getvalue()) if photo else None
        return await self.say(await self.resolve(), NAV_TEXT, image=image, channel=True,
            rows=[[url_button(NAV_LABEL, self.search_url())]])

    async def find_results(self, uid, d, *, initial=False):
        rows = []
        text = PROMPT
        if not initial:
            posts = await self.db.find_deals(d.get("query", ""), category=d.get("category"), district=d.get("district"))
            async def link(post):
                try:
                    if not post["max_message_id"]:
                        return tg_link(self.config.channel, post)
                    msg = await self.request("GET", f"/messages/{post['max_message_id']}")
                    url = msg.get("url")
                    if url and url.startswith("https://"):
                        return url
                except Exception:
                    pass
                return tg_link(self.config.channel, post)
            links = await asyncio.gather(*(link(post) for post in posts))
            rows = [[url_button((result_label(post) + (" (TG)" if "t.me/" in url else ""))[:120], url)] for post, url in zip(posts, links) if url]
            text = f"Найдено: {len(rows)} (до 10 свежих скидок)" if rows else EMPTY
            if request_text(d):
                text += "\n" + request_text(d)
            if not rows:
                rows.append([cb_button(kb.ASK, d["pid"]+":ask")])
        options = [cb_button(label, d["pid"]+":filter:"+action) for label, action in filters()]
        rows.extend(options[i:i+2] for i in range(0, len(options), 2))
        return await self.say(uid, text, rows=rows)
    
    async def reaction(self, cb, uid, mid):
        action, pid = cb["payload"].split(":", 1)
        async def answer(text):
            with suppress(Exception):
                await self.request("POST", "/answers", {"notification": text},
                                   callback_id=cb["callback_id"])
        award = None
        async with locks[hash(pid) % len(locks)]:
            post = await self.db.lookup(pid)
            if not post or not mid or mid != post["max_message_id"] or post["kind"] != "deal":
                return await answer("Открой оригинал поста")
            if await self.db.banned(-uid):
                return await answer(DENIED)
            if (await self.db.counts(pid))[1] >= GONE_LIMIT:
                return await answer("Акция уже закрыта")
            try:
                if action == "report":
                    count = await self.db.report(pid, -uid)
                    added = True
                    if count == 3:
                        case = await self.db.case(pid)
                        if case:
                            await answer("Жалоба принята")
                            self.db.outbox_ready.set()
                            return await deliver(self.bot, self.db, self.config.admin_id, case)
                        await request_review(self.bot, self.db, self.config, pid)
                else:
                    added, _, _, award = await self.db.vote(pid, -uid, action)
            except ValueError as exc:
                return await answer(str(exc))
            await answer("Голос принят" if added else "Твой голос уже учтён")
            await refresh(self.bot, self.db, pid)
        await reward_notice(self.bot, self.db, post, award)

    async def send_post(self, pid, body, photo):
        cid = await self.resolve()
        image = None
        if photo:
            raw = photo.data if hasattr(photo, "data") else (await self.bot.download(photo)).getvalue()
            image = await self.upload(raw)
        rows = self.deal_rows(pid) if photo else [[cb_button("👀 Я видел это!", "tip:"+pid)],
            [url_button("🔍 Поиск / ➕ Закинуть", self.search_url())]]
        result = await self.say(cid, compact(body) if photo else clean(body), image=image,
                                channel=True, rows=rows, html=bool(photo))
        return result["message"]["body"]["mid"]

    async def forward(self, row):
        async with locks[hash(row["post"]) % len(locks)]:
            await self._forward(row)

    async def _forward(self, row):
        if row["removed"]:
            if row["mid"]:
                await self.request("DELETE", "/messages", message_id=row["mid"])
            async with self.db.transaction():
                await self.db.conn.execute("DELETE FROM max_outbox WHERE post=?", (row["post"],))
            return
        post = await self.db.lookup(row["post"])
        if not post:
            return
        mid = await self.send_post(row["post"], row["body"], row["photo"])
        async with self.db.transaction():
            await self.db.conn.execute("UPDATE max_outbox SET mid=?,photo=NULL,retry_at=0 WHERE post=?",
                                       (mid, row["post"]))
            await self.db.conn.execute("UPDATE posts SET max_message_id=? WHERE id=?", (mid, row["post"]))
        if post["kind"] == "deal" and post["max_dirty"]:
            await refresh(self.bot, self.db, row["post"])

    async def outbox(self):
        logging.info("MAX API: %s", self.config.max_api_base_url)
        try:
            logging.info("Канал MAX: %s", await self.resolve())
        except Exception:
            logging.warning("Не удалось определить канал MAX. Проверьте MAX_CHANNEL_ID "
                            "или добавьте бота в канал во время работы polling.")
        while True:
            self.db.outbox_ready.clear()
            try:
                async with self.db.lock:
                    row = await self.db._one("""
                        SELECT o.*, p.body, p.kind, q.post IS NOT NULL AS removed
                        FROM max_outbox o JOIN posts p ON p.id=o.post
                        LEFT JOIN penalties q ON q.post=o.post
                        WHERE (o.mid IS NULL OR q.post IS NOT NULL) AND o.retry_at<=unixepoch()
                        ORDER BY o.rowid LIMIT 1""")
                if row:
                    try:
                        await self.forward(row)
                    except Exception as exc:
                        reason = str(exc) if isinstance(exc, MaxError) else type(exc).__name__
                        logging.warning("MAX: повтор доставки %s (%s)", row["post"], reason)
                        delay = min(900, 10 * 2 ** min(7, row["attempts"]))
                        async with self.db.transaction():
                            await self.db.conn.execute("""UPDATE max_outbox SET attempts=attempts+1,
                                retry_at=unixepoch()+? WHERE post=?""", (delay, row["post"]))
                    continue
            except Exception:
                logging.exception("Ошибка очереди MAX")
            with suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self.db.outbox_ready.wait(), timeout=10)

    async def handle(self, event):
        kind = event["update_type"]
        if kind in ("bot_added", "bot_removed"):
            return await self.remember(event["chat_id"], kind == "bot_removed")
        if kind not in ("bot_started", "message_created", "message_callback"):
            return
        msg = event.get("message") or {}
        cb = event.get("callback") or {}
        user = cb.get("user") or msg.get("sender") or event.get("user")
        if not user or user.get("is_bot"):
            return
        uid = int(user["user_id"])
        if not 0 < uid < 2**63:
            return
        action = cb.get("payload") or ""
        recipient = msg.get("recipient") or {}
        if action.startswith(("caught:", "gone:", "report:")) and recipient.get("chat_type") == "channel":
            return await self.reaction(cb, uid, (msg.get("body") or {}).get("mid"))
        if cb:
            with suppress(Exception):
                await self.request("POST", "/answers", {"notification": "Принято"},
                                   callback_id=cb["callback_id"])
        if msg and recipient.get("chat_type") != "dialog":
            if recipient.get("chat_type") != "channel" or not action.startswith("tip:"):
                return
        body = msg.get("body") or {}
        text = (body.get("text") or "").strip() if not cb else ""
        name = public_name(user.get("first_name") or user.get("name"))[:60]
        person = SimpleNamespace(id=-uid, first_name=name, username=user.get("username"))
        async with author_locks[-uid % len(author_locks)]:
            if await self.db.banned(-uid):
                return await self.say(uid, DENIED)
            xp = await self.db.register(-uid, name + " · MAX")
            if (kind == "bot_started" and event.get("payload") == "search") or text == "/start search":
                action = "find"
            elif kind == "bot_started" or text in ("/start", "/cancel"):
                action = "home"
            elif text == kb.FIND:
                action = "find"
            try:
                await self.step(person, xp, action, text, body.get("attachments") or [])
            except Exception as exc:
                logging.warning("MAX: %s", type(exc).__name__)
                await self.say(uid, "Не удалось завершить действие. Проверь канал перед повтором. /start")

    async def step(self, user, xp, action, text, attachments):
        uid = -user.id
        now = monotonic()
        for key in list(self.states):
            if self.states[key]["expires"] < now:
                self.states.pop(key)
        if action in ("home", "profile", "help", "deal", "search", "find") or action.startswith("tip:"):
            self.states.pop(uid, None)
            if action == "profile":
                return await self.say(uid, profile(*await self.db.stats(-uid)), MENU)
            if action in ("home", "help"):
                return await self.say(uid, HELP if action == "help" else "🔥 Халява, приди! | Пенза", MENU)
            if len(self.states) >= 500:
                return await self.say(uid, "Бот занят. Попробуй позже.", MENU)
            self.states[uid] = {"pid": secrets.token_hex(10), "expires": now + 1800}
        d = self.states.get(uid)
        if not d:
            return await self.say(uid, "Выбери действие 👇", MENU)
        d["expires"] = now + 1800
        pid = d["pid"]

        async def ask(step, prompt, buttons=(), image=None, html=False):
            options = [(label, pid + ":" + code) for label, code in buttons] + [(kb.STOP, pid + ":cancel")]
            await self.say(uid, prompt, options, image, **({"html": True} if html else {}))
            d["step"] = step

        async def categories():
            await ask("category", "Выбери категорию 👇",
                      [(label, key) for key, (label, _) in kb.CATEGORIES.items()])

        async def preview():
            body = caption(d, user, xp)
            image = await self.upload(d["photo"].data) if "photo" in d else None
            d["body"] = body
            await ask("preview", compact(body) if image else clean(body), [("✅ Опубликовать", "publish")], image, html=bool(image))

        if action == "find":
            d["step"] = "find"
            return await self.find_results(uid, d, initial=True)
        if d.get("step") == "find":
            if action and not action.startswith(pid + ":"):
                return await self.say(uid, "Кнопка устарела. Открой поиск заново.", MENU)
            choice = action.partition(":")[2]
            if choice == "filter:add":
                d.clear()
                d.update(pid=pid, expires=now+1800)
                return await categories()
            if choice == "ask":
                query = request_text(d)
                d.clear()
                d.update(pid=pid, expires=now+1800)
                if query:
                    d["query"] = query
                    return await categories()
                return await ask("query", "Что ищешь и какой бюджет?")
            if choice.startswith("filter:"):
                select(d, choice[7:])
            elif not choice and 1 <= len(text) <= 350:
                d["query"] = text
            else:
                return await self.say(uid, "Введите запрос до 350 символов.")
            return await self.find_results(uid, d)
        if action == "deal":
            return await categories()
        if action == "search":
            return await ask("query", "Что ищешь и какой бюджет? До 600 символов.")
        if action.startswith("tip:"):
            post = await self.db.lookup(action[4:])
            if not post or post["author"] == -uid or post["kind"] != "search":
                return await self.say(uid, "Наводка не нужна.", MENU)
            d["target"] = post["id"]
            return await ask("tip", "Где видел и сколько стоит? Передам текст и имя автору.")
        if action and not action.startswith(pid + ":"):
            return await self.say(uid, "Кнопка устарела. Для нового черновика — /start")
        choice = action.partition(":")[2]
        step = d.get("step")
        if choice == "cancel":
            self.states.pop(uid)
            return await self.say(uid, "Отменено", MENU)
        if step == "category" and choice in kb.CATEGORIES:
            d["category"] = kb.CATEGORIES[choice][1]
            if "query" in d:
                return await preview()
            return await ask("district", "В каком районе?",
                             [(area, str(i)) for i, area in enumerate(kb.DISTRICTS)])
        if step == "district" and choice in map(str, range(len(kb.DISTRICTS))):
            d["district"] = kb.DISTRICTS[int(choice)]
            d["urls"] = []
            return await ask("photos", "Пришли товар и ценник на 1–2 фото. Снимки проверит ИИ. "
                             "Не снимай личные данные.")
        if step == "photos":
            if choice == "next" and d["urls"]:
                try:
                    files = [await self.download(url) for url in d["urls"]]
                    photo = await asyncio.to_thread(media.join_photos, files)
                    if photo.data and len(photo.data) > 5_000_000:
                        raise ValueError()
                except (OSError, ValueError, Image.DecompressionBombError):
                    d["urls"].clear()
                    return await ask("photos", "Не удалось прочитать фото. Пришли снимки поменьше.")
                used = sum(len(item["photo"].data) for item in self.states.values() if "photo" in item)
                if used + len(photo.data) > 100_000_000:
                    return await ask("photos", "Слишком много загрузок. Попробуй позже.", [(kb.NEXT, "next")])
                d["photo"] = photo
                return await ask("description", "Название и размер товара без цены (до 350 символов)")
            urls = [a["payload"]["url"] for a in attachments if a["type"] == "image"]
            if urls and len(d["urls"]) + len(urls) <= 2:
                d["urls"].extend(urls)
            return await ask("photos", f"Фото: {len(d['urls'])} из 2. Добавь снимок или продолжи.",
                             [(kb.NEXT, "next")] if d["urls"] else [])
        if step == "preview" and choice == "publish":
            return await self.publish(user, d)
        if choice or step in ("category", "district", "preview"):
            return await self.say(uid, "Используй кнопки последнего шага или /cancel")
        if step == "tip" and 1 <= len(text) <= 900:
            post = await self.db.lookup(d["target"])
            result = "Запрос удалён."
            if post:
                try:
                    await notify(self.bot, self.db, post["author"],
                                 f"👀 Наводка от {user.first_name} (MAX)\n{text}\n\n{post['body']}")
                    result = "Передал! Спасибо 💛"
                except (TelegramAPIError, DeliveryError):
                    result = "Не удалось связаться с автором."
            self.states.pop(uid)
            return await self.say(uid, result, MENU)
        if step == "query" and 1 <= len(text) <= 600:
            d["query"] = text
            return await categories()
        if step == "description" and 1 <= len(text) <= 350:
            d["description"] = text
            return await ask("old", "Старая цена в рублях?")
        if step in ("old", "new"):
            value = text.removesuffix("₽").strip()
            if not re.fullmatch(AMOUNT, value):
                return await ask(step, "Укажи цену числом, например 199,90")
            price = kopecks(value)
            if step == "old":
                if price <= 0:
                    return await ask(step, "Старая цена должна быть положительной.")
                d["old"] = price
                return await ask("new", "Новая цена в рублях?")
            if price >= d["old"]:
                return await ask(step, "Новая цена должна быть меньше старой.")
            d["discount"] = Discount(price, d["old"])
            if not d["discount"].accepted:
                return await ask(step, "Нужна скидка от 30% или выгода от 3000 ₽. Проверь цену.")
            return await ask("shop", "Укажи магазин и адрес (до 110 символов).")
        if step == "shop" and 1 <= len(text) <= 110:
            d["shop"] = text
            return await preview()
        await self.say(uid, "Пришли текст в пределах указанной длины или /cancel")

    async def publish(self, user, d):
        if not d.get("photo"):
            return await self._publish(user, d)
        async with self.db.reservations.hold(d["body"]):
            duplicate = await duplicates.check(self.bot, self.db, self.config.channel, user.id, d["body"])
            if duplicate:
                self.states.pop(-user.id, None)
                return await self.say(-user.id, duplicate, MENU)
            return await self._publish(user, d)

    async def _publish(self, user, d):
        uid, pid, body = -user.id, d["pid"], d["body"]
        photo = d.get("photo")
        if photo:
            verdict = await media.screen_bytes(photo.data, self.config)
            if verdict == "BLOCK":
                await self.db.block_photo(pid, -uid, user.username, user.first_name, d["description"])
                self.states.pop(uid, None)
                await deliver_review(self.bot, self.db, self.config, pid)
                return await self.say(uid, DENIED)
            if verdict != "ALLOW":
                return await self.say(uid, "Проверка фото недоступна. Пост не отправлен. Попробуй позже.",
                                      [("Повторить", pid + ":publish"), (kb.STOP, pid + ":cancel")])
        sent, mid = await broadcast(self.bot, self.db, self.config.channel, pid, body,
                                    photo, self.bot_name)
        self.states.pop(uid, None)
        before, after = await self.db.publish(pid, -uid, "deal" if photo else "search", body,
            sent.chat.id, sent.message_id, discount=d.get("discount"),
            photo=sent.photo[-1].file_id if photo else None, mid=mid)
        reward = f" +{after-before} XP" + promotion(before, after) if photo else ""
        status = "Опубликовано в обоих каналах!" if mid else "Уже в Telegram. MAX в очереди."
        await self.say(uid, status + reward, MENU)

