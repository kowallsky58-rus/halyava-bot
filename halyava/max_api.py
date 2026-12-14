import asyncio
import logging

import aiohttp

API = "https://platform-api2.max.ru"


class MaxError(Exception):
    pass


class MaxAPI:
    def __init__(self, config, db):
        self.config = config
        self.db = db
        self.channel = None
        self.legacy = True

    async def request(self, method, path, body=None, **params):
        async with self.session.request(method, API + path, params=params, json=body,
                headers={"Authorization": self.config.max_bot_token},
                allow_redirects=False) as response:
            if path == "/chats" and response.status in (301, 302, 404, 405, 410):
                self.legacy = False
                return {}
            data = await response.json(content_type=None)
            if response.status >= 300 or data.get("success") is False:
                raise MaxError(data.get("code", str(response.status)))
            return data

    async def remember(self, cid, remove=False):
        if self.config.max_channel_id:
            return
        cid = int(cid)
        if not remove:
            info = await self.request("GET", f"/chats/{cid}")
            if info.get("type") != "channel" or info.get("status", "active") != "active":
                return
        async with self.db.transaction():
            await self.db.conn.execute(
                "DELETE FROM max_channels WHERE id=?" if remove else
                "INSERT OR IGNORE INTO max_channels VALUES(?)", (cid,))
        self.channel = None
        self.db.outbox_ready.set()

    async def resolve(self):
        if self.config.max_channel_id:
            return int(self.config.max_channel_id)
        if self.channel is not None:
            return self.channel
        async with self.db.lock:
            ids = {r[0] for r in await self.db.conn.execute_fetchall("SELECT id FROM max_channels")}
        if not ids and self.legacy:
            params = {}
            while True:
                page = await self.request("GET", "/chats", **params)
                ids.update(int(c["chat_id"]) for c in page.get("chats", [])
                           if c["type"] == "channel" and c.get("status", "active") == "active")
                if not page.get("marker"):
                    break
                params["marker"] = page["marker"]
            async with self.db.transaction():
                await self.db.conn.executemany("INSERT OR IGNORE INTO max_channels VALUES(?)",
                                               [(i,) for i in ids])
        if len(ids) != 1:
            raise MaxError("Укажите MAX_CHANNEL_ID или добавьте бота в один канал")
        cid = ids.pop()
        info = await self.request("GET", f"/chats/{cid}")
        if info.get("type") != "channel" or info.get("status", "active") != "active":
            raise MaxError("Канал MAX недоступен")
        self.channel = cid
        return cid

    async def download(self, url):
        if not url.startswith("https://"):
            raise MaxError("URL")
        async with self.session.get(url, allow_redirects=False) as response:
            response.raise_for_status()
            raw = bytearray()
            async for chunk in response.content.iter_chunked(65536):
                raw.extend(chunk)
                if len(raw) > 10_000_000:
                    raise ValueError("Фото больше 10 МБ")
            return bytes(raw)

    async def upload(self, raw):
        url = (await self.request("POST", "/uploads", type="image"))["url"]
        if not url.startswith("https://"):
            raise MaxError("URL")
        form = aiohttp.FormData()
        form.add_field("data", raw, filename="deal.jpg", content_type="image/jpeg")
        async with self.session.post(url, data=form, allow_redirects=False) as response:
            response.raise_for_status()
            data = await response.json(content_type=None)
        if data.get("token"):
            return {"token": data["token"]}
        return {"photos": data["photos"]}

    async def say(self, uid, text, buttons=(), image=None, *, channel=False):
        attachments = []
        if image:
            attachments.append({"type": "image", "payload": image})
        if buttons:
            rows = [[{"type": "callback", "text": label, "payload": value}]
                    for label, value in buttons]
            attachments.append({"type": "inline_keyboard", "payload": {"buttons": rows}})
        target = {"chat_id": uid} if channel else {"user_id": uid}
        for delay in (0, 1, 2, 4, 8):
            await asyncio.sleep(delay)
            try:
                return await self.request("POST", "/messages",
                    {"text": text, "attachments": attachments}, **target)
            except MaxError as exc:
                if str(exc) != "attachment.not.ready" or delay == 8:
                    raise

    async def run(self):
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=45)) as self.session:
            tasks = [asyncio.create_task(fn()) for fn in (self.poll, self.outbox)]
            try:
                await asyncio.gather(*tasks)
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

    async def poll(self):
        while True:
            try:
                async with self.db.lock:
                    row = await self.db._one("SELECT marker FROM max_cursor WHERE singleton=1")
                params = {"marker": row[0]} if row else {}
                result = await self.request("GET", "/updates", timeout=25, **params)
                for event in result["updates"]:
                    try:
                        await self.handle(event)
                    except Exception as exc:
                        logging.warning("MAX: ошибка события %s", type(exc).__name__)
                if result.get("marker") is not None:
                    async with self.db.transaction():
                        await self.db.conn.execute("INSERT OR REPLACE INTO max_cursor VALUES(1,?)",
                                                   (result["marker"],))
            except Exception as exc:
                logging.warning("MAX polling: %s", type(exc).__name__)
                await asyncio.sleep(5)

