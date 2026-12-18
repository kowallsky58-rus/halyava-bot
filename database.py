import asyncio
import sqlite3
from contextlib import asynccontextmanager

import aiosqlite
from time import time

from texts import RANKS
from compact_posts import fields


class ReportDenied(ValueError):
    """A restriction on reporting, shown as a Telegram alert."""


REPORT_LIMIT = "Лимит жалоб на сегодня исчерпан (максимум 3 в сутки)"
REPORT_DISABLED = "Доступ к жалобам отключен за ложные срабатывания"
GONE_LIMIT = 3
PRO_XP = RANKS[2][0]


USERS = """
CREATE TABLE IF NOT EXISTS users(
    id INTEGER PRIMARY KEY, name TEXT NOT NULL,
    xp INTEGER NOT NULL DEFAULT 0,
    false_reports INTEGER NOT NULL DEFAULT 0 CHECK(false_reports >= 0),
    strikes INTEGER NOT NULL DEFAULT 0 CHECK(strikes >= 0),
    is_banned INTEGER NOT NULL DEFAULT 0 CHECK(is_banned IN (0,1))
)
"""

SCHEMA = """

PRAGMA journal_mode = WAL;
CREATE TABLE IF NOT EXISTS posts(
    id TEXT PRIMARY KEY, author INTEGER NOT NULL REFERENCES users(id),
    kind TEXT NOT NULL CHECK(kind IN ('deal','search')), body TEXT NOT NULL,
    channel INTEGER NOT NULL, message INTEGER NOT NULL,
    buttons_ready INTEGER NOT NULL DEFAULT 1,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP, UNIQUE(channel,message)
);
CREATE TABLE IF NOT EXISTS duplicate_confirmations(
    post TEXT NOT NULL REFERENCES posts(id), hunter INTEGER NOT NULL REFERENCES users(id),
    PRIMARY KEY(post,hunter)
);
CREATE TABLE IF NOT EXISTS max_outbox(
    post TEXT PRIMARY KEY REFERENCES posts(id), photo TEXT, mid TEXT,
    retry_at INTEGER DEFAULT 0, attempts INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS max_channels(id INTEGER PRIMARY KEY);
CREATE TABLE IF NOT EXISTS max_cursor(singleton INTEGER PRIMARY KEY, marker INTEGER);
CREATE TABLE IF NOT EXISTS quarantine(
    id TEXT PRIMARY KEY, author INTEGER NOT NULL REFERENCES users(id),
    username TEXT, photo TEXT NOT NULL, body TEXT NOT NULL, reward INTEGER NOT NULL,
    review_sent INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS posts_author_kind ON posts(author,kind);
CREATE TABLE IF NOT EXISTS quarantine_bans(author INTEGER PRIMARY KEY REFERENCES users(id));
CREATE TABLE IF NOT EXISTS shield_notices(
    id TEXT PRIMARY KEY, author INTEGER NOT NULL REFERENCES users(id), username TEXT,
    first_name TEXT, title TEXT, admin_message INTEGER, active INTEGER DEFAULT 1
);
CREATE TABLE IF NOT EXISTS unban_notices(author INTEGER PRIMARY KEY REFERENCES users(id));
CREATE TABLE IF NOT EXISTS approval_notices(post TEXT PRIMARY KEY REFERENCES posts(id));
CREATE TABLE IF NOT EXISTS votes(
    post TEXT NOT NULL REFERENCES posts(id), voter INTEGER NOT NULL,
    action TEXT NOT NULL CHECK(action IN ('caught','gone')),
    PRIMARY KEY(post,voter,action)
);
CREATE TABLE IF NOT EXISTS reports(
    post TEXT NOT NULL REFERENCES posts(id), reporter INTEGER NOT NULL,
    reported_at REAL,
    PRIMARY KEY(post, reporter)
);
CREATE TABLE IF NOT EXISTS manual_reviews(
    post TEXT PRIMARY KEY REFERENCES posts(id),
    sent INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS penalties(
    post TEXT PRIMARY KEY REFERENCES posts(id), strike_no INTEGER NOT NULL,
    active INTEGER NOT NULL DEFAULT 1, photo TEXT,
    deleted INTEGER DEFAULT 0, notified INTEGER DEFAULT 0, reviewed_msg INTEGER DEFAULT 0
);
"""


class Database:
    def __init__(self, path):
        from duplicates import Reservations
        self.reservations = Reservations()
        self.path = path
        self.max_client = None
        self.outbox_ready = asyncio.Event()
        self.lock = asyncio.Lock()

    async def __aenter__(self):
        self.conn = await aiosqlite.connect(self.path)
        self.conn.row_factory = sqlite3.Row
        await self.conn.create_function("fold", 1, lambda s: (s or "").casefold().replace("ё", "е"))
        from keyboards import CATEGORIES
        labels = {tag: label for label, tag in CATEGORIES.values()}
        await self.conn.create_function("category_text", 1, lambda s: (s or "") + " " + labels.get(s, ""))
        try:
            await self.conn.executescript(SCHEMA)
            # Rebuild the old users table to remove CHECK(xp >= 0).
            await self.conn.execute("PRAGMA foreign_keys=OFF")
            async with self.transaction():
                await self.conn.execute(USERS)
                cols = await self.conn.execute_fetchall("PRAGMA table_info(users)")
                if "strikes" not in {c["name"] for c in cols}:
                    await self.conn.execute(USERS.replace("users(", "users_new("))
                    await self.conn.execute(
                        "INSERT INTO users_new(id,name,xp) SELECT id,name,xp FROM users")
                    await self.conn.execute("DROP TABLE users")
                    await self.conn.execute("ALTER TABLE users_new RENAME TO users")
                elif "false_reports" not in {c["name"] for c in cols}:
                    await self.conn.execute(
                        "ALTER TABLE users ADD COLUMN false_reports INTEGER NOT NULL DEFAULT 0")
                shield_cols = {row["name"] for row in await self.conn.execute_fetchall(
                    "PRAGMA table_info(shield_notices)")}
                for name, definition in (("first_name", "TEXT"), ("title", "TEXT"),
                                         ("admin_message", "INTEGER"), ("active", "INTEGER DEFAULT 1")):
                    if name not in shield_cols:
                        await self.conn.execute(f"ALTER TABLE shield_notices ADD COLUMN {name} {definition}")
                cols = await self.conn.execute_fetchall("PRAGMA table_info(reports)")
                if "reported_at" not in {c["name"] for c in cols}:
                    # Legacy reports retain their IDs but have no known submission time.
                    await self.conn.execute("ALTER TABLE reports ADD COLUMN reported_at REAL")
                await self.conn.execute(
                    "CREATE INDEX IF NOT EXISTS report_window ON reports(reporter,reported_at)")
                await self.conn.execute("CREATE INDEX IF NOT EXISTS leaderboard ON users(xp DESC,id)")
                cols = await self.conn.execute_fetchall("PRAGMA table_info(posts)")
                if "buttons_ready" not in {c["name"] for c in cols}:
                    await self.conn.execute(
                        "ALTER TABLE posts ADD COLUMN buttons_ready INTEGER NOT NULL DEFAULT 0")
                names = {c["name"] for c in cols}
                if "created_at" not in names:
                    await self.conn.execute("ALTER TABLE posts ADD COLUMN created_at TEXT")
                await self.conn.execute("CREATE INDEX IF NOT EXISTS recent_deals ON posts(kind,created_at)")
                if "tg_message_id" not in names:
                    await self.conn.execute("ALTER TABLE posts ADD COLUMN tg_message_id INTEGER")
                    await self.conn.execute("UPDATE posts SET tg_message_id=message")
                if "max_message_id" not in names:
                    await self.conn.execute("ALTER TABLE posts ADD COLUMN max_message_id TEXT")
                    await self.conn.execute("""UPDATE posts SET max_message_id=(
                        SELECT mid FROM max_outbox WHERE post=posts.id)""")
                if "max_dirty" not in names:
                    await self.conn.execute("ALTER TABLE posts ADD COLUMN max_dirty INTEGER DEFAULT 0")
                    await self.conn.execute("""UPDATE posts SET buttons_ready=0,max_dirty=1
                        WHERE id IN (SELECT post FROM votes GROUP BY post
                        HAVING SUM(action='caught')>=2 OR SUM(action='gone')>=?)""", (GONE_LIMIT,))
                if "title" not in names:
                    await self.conn.execute("UPDATE posts SET buttons_ready=0,max_dirty=1 WHERE kind='deal'")
                for name in ("title", "location", "district", "category"):
                    if name not in names:
                        await self.conn.execute(f"ALTER TABLE posts ADD COLUMN {name} TEXT")
                for row in await self.conn.execute_fetchall("SELECT id,body FROM posts WHERE kind='deal' AND title IS NULL"):
                    await self._index_deal(row["id"], row["body"])
                vote_cols = await self.conn.execute_fetchall("PRAGMA table_info(votes)")
                if not any(c["name"] == "action" and c["pk"] for c in vote_cols):
                    await self.conn.execute("ALTER TABLE votes RENAME TO votes_old")
                    await self.conn.execute("""CREATE TABLE votes(
                        post TEXT NOT NULL REFERENCES posts(id), voter INTEGER NOT NULL,
                        action TEXT NOT NULL CHECK(action IN ('caught','gone')),
                        PRIMARY KEY(post,voter,action))""")
                    await self.conn.execute("INSERT INTO votes SELECT post,voter,action FROM votes_old")
                    await self.conn.execute("DROP TABLE votes_old")
                await self.conn.execute("""CREATE VIEW IF NOT EXISTS platform_users AS
                    SELECT CASE WHEN id<0 THEN 'max' ELSE 'tg' END AS platform,
                    abs(id) AS external_id, users.* FROM users""")
                if await self._one("PRAGMA foreign_key_check"):
                    raise sqlite3.IntegrityError("Нарушены связи в базе")
            await self.conn.execute("PRAGMA foreign_keys=ON")
        except BaseException:
            await self.conn.close()
            raise
        return self

    async def __aexit__(self, *args):
        await self.conn.close()

    @asynccontextmanager
    async def transaction(self):
        async with self.lock:
            try:
                await self.conn.execute("BEGIN IMMEDIATE")
                yield
                await self.conn.commit()
            except BaseException:
                await self.conn.rollback()
                raise

    async def _one(self, sql, *args):
        rows = await self.conn.execute_fetchall(sql, args)
        return rows[0] if rows else None

    async def register(self, uid, name):
        async with self.transaction():
            await self.conn.execute(
                """INSERT INTO users(id,name) VALUES(?,?)
                   ON CONFLICT(id) DO UPDATE SET name=excluded.name""", (uid, name))
            return (await self._one("SELECT xp FROM users WHERE id=?", uid))[0]

    async def stats(self, uid):
        async with self.lock:
            user = await self._one("SELECT * FROM users WHERE id=?", uid)
            pos = await self._one(
                "SELECT 1+COUNT(*) FROM users WHERE xp>? OR (xp=? AND id<?)",
                user["xp"], user["xp"], uid)
            top = await self.conn.execute_fetchall(
                "SELECT * FROM users ORDER BY xp DESC,id LIMIT 5")
            deals = await self._one(
                "SELECT COUNT(*) FROM posts WHERE author=? AND kind='deal'", uid)
            catches = await self._one(
                """SELECT COUNT(*) FROM votes JOIN posts ON post=posts.id
                   WHERE author=? AND action='caught'""", uid)
            return user, pos[0], top, deals[0], catches[0]

    async def _award(self, uid, amount):
        before = (await self._one("SELECT xp FROM users WHERE id=?", uid))[0]
        await self.conn.execute("UPDATE users SET xp=xp+? WHERE id=?", (amount, uid))
        return before, before + amount

    async def publish(self, pid, uid, kind, body, channel, message, *, discount=None, photo=None, mid=None):
        reward = discount.reward if discount is not None else 50
        async with self.transaction():
            return await self._record_post(pid, uid, kind, body, channel, message, reward, photo, mid)

    async def _record_post(self, pid, uid, kind, body, channel, message, reward, photo, mid):
        await self.conn.execute(
            "INSERT INTO posts(id,author,kind,body,channel,message,buttons_ready,tg_message_id,max_message_id,created_at) "
            "VALUES(?,?,?,?,?,?,1,?,?,CURRENT_TIMESTAMP)", (pid, uid, kind, body, channel, message, message, mid))
        if kind == "deal":
            await self._index_deal(pid, body)
        if self.max_client is not None:
            await self.conn.execute("INSERT INTO max_outbox(post,photo,mid) VALUES(?,?,?)",
                                    (pid, None if mid else photo, mid))
            self.outbox_ready.set()
        return await self._award(uid, reward if kind == "deal" else 0)

    async def queue_review(self, pid, uid, username, photo, body, discount):
        async with self.transaction():
            await self.conn.execute("""
                INSERT INTO quarantine(id,author,username,photo,body,reward)
                VALUES(?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING""",
                (pid, uid, username, photo, body, discount.reward if discount else 50))

    async def draft(self, pid):
        async with self.lock:
            return await self._one("SELECT * FROM quarantine WHERE id=?", pid)

    async def reject_drafts(self, pid):
        async with self.transaction():
            draft = await self._one("SELECT author FROM quarantine WHERE id=?", pid)
            if not draft:
                return False
            await self._ban_author(draft["author"])
            return True

    async def _ban_author(self, uid):
        await self._close_shield_actions(uid)
        await self.conn.execute("DELETE FROM unban_notices WHERE author=?", (uid,))
        await self.conn.execute("INSERT OR IGNORE INTO quarantine_bans VALUES(?)", (uid,))
        await self.conn.execute("UPDATE users SET is_banned=1 WHERE id=?", (uid,))
        await self.conn.execute("DELETE FROM quarantine WHERE author=?", (uid,))

    async def block_photo(self, pid, uid, username, first_name, title):
        async with self.transaction():
            await self._ban_author(uid)
            await self.conn.execute("""
                INSERT INTO shield_notices(id,author,username,first_name,title) VALUES(?,?,?,?,?)
                """, (pid, uid, username, first_name, title))

    async def shield_notice(self, pid):
        async with self.lock:
            return await self._one("SELECT * FROM shield_notices WHERE id=? AND admin_message IS NULL", pid)

    async def record_approval(self, draft, sent, body, mid=None):
        async with self.transaction():
            await self._record_post(draft["id"], draft["author"], "deal", body,
                                    sent.chat.id, sent.message_id, draft["reward"], draft["photo"], mid)
            await self.conn.execute("DELETE FROM quarantine WHERE id=?", (draft["id"],))
            await self.conn.execute("INSERT INTO approval_notices VALUES(?)", (draft["id"],))

    async def review_backlog(self):
        async with self.lock:
            return await self.conn.execute_fetchall("""
                SELECT id FROM quarantine WHERE review_sent=0
                UNION SELECT id FROM shield_notices WHERE admin_message IS NULL
                UNION SELECT post FROM approval_notices""")

    async def notice_author(self, pid):
        async with self.lock:
            return await self._one("""
                SELECT author FROM approval_notices JOIN posts ON posts.id=post WHERE post=?""", pid)

    async def lookup(self, pid):
        async with self.lock:
            return await self._one("SELECT * FROM posts WHERE id=? AND id NOT IN (SELECT post FROM penalties)", pid)

    _active = """SELECT id,author,body,channel,tg_message_id FROM posts
        WHERE kind='deal' AND created_at BETWEEN datetime('now','-48 hours') AND CURRENT_TIMESTAMP
        AND NOT EXISTS (SELECT 1 FROM penalties WHERE post=posts.id)
        AND (SELECT COUNT(*) FROM votes WHERE post=posts.id AND action='gone') < ?"""

    async def _index_deal(self, pid, body):
        data = fields(body)
        if data:
            await self.conn.execute("UPDATE posts SET title=?, location=?, district=?, category=? WHERE id=?",
                (*(data[key] for key in ("title", "location", "district", "category")), pid))

    async def find_deals(self, query="", *, category=None, district=None, maximum=False):
        sql = """SELECT * FROM posts WHERE kind='deal'
            AND NOT EXISTS (SELECT 1 FROM penalties WHERE post=posts.id)
            AND (SELECT COUNT(*) FROM votes WHERE post=posts.id AND action='gone') < ?
            AND title IS NOT NULL"""
        params = [GONE_LIMIT]
        if maximum:
            sql += " AND max_message_id IS NOT NULL"
        for word in query.split():
            sql += " AND (" + " OR ".join(f"instr(fold({key}), fold(?))>0" for key in ("title","location","district","category_text(category)")) + ")"
            params.extend([word]*4)
        for key, value in (("category", category), ("district", district)):
            if value:
                sql += f" AND fold({key})=fold(?)"
                params.append(value)
        async with self.lock:
            return await self.conn.execute_fetchall(sql+" ORDER BY created_at DESC, rowid DESC LIMIT 10", params)

    async def active_deals(self):
        async with self.lock:
            return await self.conn.execute_fetchall(
                self._active + " ORDER BY created_at DESC, rowid DESC", (GONE_LIMIT,))

    async def confirm_duplicate(self, pid, uid, draft=None):
        async with self.transaction():
            post = await self._one(self._active + " AND id=?", GONE_LIMIT, pid)
            if not post:
                return None
            if draft:
                await self.conn.execute("DELETE FROM quarantine WHERE id=? AND author=?", (draft, uid))
            if post["author"] == uid:
                return "own"
            bonus = await self.conn.execute(
                "INSERT OR IGNORE INTO duplicate_confirmations(post,hunter) VALUES(?,?)", (pid, uid))
            if not bonus.rowcount:
                return "repeat"
            await self._award(uid, 3)
            # A duplicate photo is not a second paid purchase for the original author.
            vote = await self.conn.execute(
                "INSERT OR IGNORE INTO votes(post,voter,action) VALUES(?,?,'caught')", (pid, uid))
            if not vote.rowcount:
                return "voted"
            await self.conn.execute("UPDATE posts SET buttons_ready=0,max_dirty=1 WHERE id=?", (pid,))
            return "added"

    async def vote(self, pid, voter, action):
        async with self.transaction():
            post = await self._one("SELECT * FROM posts WHERE id=? AND kind='deal' AND id NOT IN (SELECT post FROM penalties)", pid)
            if not post or post["author"] == voter:
                raise ValueError("За свою находку голосовать нельзя 🙃")
            if await self._closed(pid):
                counts = await self._one("SELECT SUM(action='caught'), SUM(action='gone') FROM votes WHERE post=?", pid)
                return False, *counts, None
            cursor = await self.conn.execute(
                "INSERT INTO votes VALUES(?,?,?) ON CONFLICT(post,voter,action) DO NOTHING",
                (pid, voter, action))
            awarded = None
            if cursor.rowcount and action == "caught":
                awarded = await self._award(post["author"], 100)
            counts = await self._one(
                "SELECT SUM(action='caught'), SUM(action='gone') FROM votes WHERE post=?", pid)
            if cursor.rowcount:
                changed = True
                await self.conn.execute("""UPDATE posts SET buttons_ready=0,
                    max_dirty=max_dirty OR ? WHERE id=?""", (changed, pid))
            return bool(cursor.rowcount), counts[0], counts[1], awarded

    async def _closed(self, pid):
        return (await self._one("SELECT COUNT(*) FROM votes WHERE post=? AND action='gone'", pid))[0] >= GONE_LIMIT

    async def banned(self, uid):
        async with self.lock:
            row = await self._one("SELECT is_banned FROM users WHERE id=?", uid)
            return bool(row and row[0])

    async def counts(self, pid):
        async with self.lock:
            return tuple(await self._one("""
                SELECT COUNT(*) FILTER (WHERE action='caught'),
                       COUNT(*) FILTER (WHERE action='gone'),
                       (SELECT COUNT(*) FROM reports WHERE post=?)
                FROM votes WHERE post=?""", pid, pid))

    async def report(self, pid, uid, photo=None):
        async with self.transaction():
            if await self._closed(pid):
                raise ValueError("Акция уже закрыта")
            reporter = await self._one("SELECT false_reports FROM users WHERE id=?", uid)
            if reporter and reporter["false_reports"] >= 2:
                raise ReportDenied(REPORT_DISABLED)
            now = time()
            recent = await self._one(
                "SELECT COUNT(*) FROM reports WHERE reporter=? AND reported_at>?", uid, now-86400)
            if recent[0] >= 3:
                raise ReportDenied(REPORT_LIMIT)
            post = await self._one(
                "SELECT author,xp FROM posts JOIN users ON users.id=posts.author WHERE posts.id=?", pid)
            if not post or await self._one("SELECT 1 FROM penalties WHERE post=?", pid):
                raise ValueError("Пост уже удалён")
            author = post["author"]
            if author == uid:
                raise ValueError("Нельзя пожаловаться на свой пост")
            added = await self.conn.execute(
                "INSERT INTO reports(post,reporter,reported_at) VALUES(?,?,?) ON CONFLICT DO NOTHING",
                (pid, uid, now))
            if not added.rowcount:
                raise ValueError("Твоя жалоба уже учтена")
            count = (await self._one("SELECT COUNT(*) FROM reports WHERE post=?", pid))[0]
            if count == 3 and post["xp"] >= PRO_XP:
                await self.conn.execute("INSERT INTO manual_reviews(post) VALUES(?)", (pid,))
            elif count == 3:
                await self.conn.execute("""
                    UPDATE users SET xp=xp-100, strikes=strikes+1,
                        is_banned=(strikes+1>=3 OR id IN (SELECT author FROM quarantine_bans)) WHERE id=?""", (author,))
                await self.conn.execute("""
                    INSERT INTO penalties(post,strike_no,photo)
                    SELECT ?,strikes,? FROM users WHERE id=?""", (pid, photo, author))
            await self.conn.execute("UPDATE posts SET buttons_ready=0,max_dirty=CASE WHEN kind='deal' THEN 1 ELSE 0 END WHERE id=?", (pid,))
            return count

    async def forgive(self, pid):
        async with self.transaction():
            changed = await self.conn.execute(
                "UPDATE penalties SET active=0 WHERE post=? AND active=1", (pid,))
            if not changed.rowcount:
                return False
            await self.conn.execute("""
                UPDATE users SET xp=xp+100, strikes=strikes-1, is_banned=(strikes-1>=3 OR id IN (SELECT author FROM quarantine_bans))
                WHERE id=(SELECT author FROM posts WHERE id=?)""", (pid,))
            # Channel subscribers may never have opened a private chat with the bot.
            await self.conn.execute("""
                INSERT INTO users(id,name,xp,false_reports)
                SELECT reporter,'Участник',-50,1 FROM reports WHERE post=?
                ON CONFLICT(id) DO UPDATE SET xp=users.xp-50,
                    false_reports=users.false_reports+1""", (pid,))
            return True

    async def _close_shield_actions(self, uid):
        # Undelivered alerts are still owed to the admin, even after a manual unban.
        await self.conn.execute("DELETE FROM shield_notices WHERE author=? AND admin_message IS NOT NULL", (uid,))
        await self.conn.execute("UPDATE shield_notices SET active=0 WHERE author=?", (uid,))

    async def shield_delivered(self, pid, message_id):
        async with self.transaction():
            await self.conn.execute("UPDATE shield_notices SET admin_message=? WHERE id=?", (message_id, pid))
            await self.conn.execute("DELETE FROM shield_notices WHERE id=? AND active=0", (pid,))

    async def unban(self, uid, admin_message=None):
        async with self.transaction():
            if admin_message is not None and not await self._one("""
                    SELECT 1 FROM shield_notices WHERE author=? AND admin_message=? AND active=1
                    """, uid, admin_message):
                return False
            user = await self._one("SELECT is_banned,strikes FROM users WHERE id=?", uid)
            if not user:
                return None
            if not user["is_banned"] and not user["strikes"]:
                return False
            await self._close_shield_actions(uid)
            await self.conn.execute("DELETE FROM quarantine_bans WHERE author=?", (uid,))
            await self.conn.execute("""
                UPDATE penalties SET active=0 WHERE post IN
                (SELECT id FROM posts WHERE author=?)""", (uid,))
            await self.conn.execute("UPDATE users SET strikes=0,is_banned=0 WHERE id=?", (uid,))
            if user["is_banned"]:
                await self.conn.execute("INSERT OR IGNORE INTO unban_notices VALUES(?)", (uid,))
            return True

    async def pending_unbans(self):
        async with self.lock:
            return [r[0] for r in await self.conn.execute_fetchall("SELECT author FROM unban_notices")]

    async def needs_unban_notice(self, uid):
        async with self.lock:
            return await self._one("SELECT 1 FROM unban_notices WHERE author=?", uid)

    async def finish_unban_notice(self, uid):
        async with self.transaction():
            await self.conn.execute("DELETE FROM unban_notices WHERE author=?", (uid,))

    async def backlog(self):
        async with self.lock:
            return await self.conn.execute_fetchall("""
                SELECT id FROM posts WHERE (buttons_ready=0 OR (max_dirty=1 AND max_message_id IS NOT NULL)) AND id NOT IN (SELECT post FROM penalties)
                UNION SELECT post FROM manual_reviews WHERE sent=0
                UNION SELECT post FROM penalties WHERE deleted=0 OR
                    (active=1 AND (notified=0 OR reviewed_msg=0))""")

    async def pending_review(self, pid):
        async with self.lock:
            return await self._one("""
                SELECT channel,message FROM posts JOIN manual_reviews ON posts.id=post
                WHERE post=? AND sent=0""", pid)

    async def case(self, pid):
        async with self.lock:
            return await self._one("""
                SELECT p.*,s.*,u.name FROM posts p JOIN penalties s ON s.post=p.id
                JOIN users u ON u.id=p.author WHERE p.id=?""", pid)

    async def mark(self, pid, field):
        async with self.transaction():
            if field == "quarantine_sent":
                await self.conn.execute("UPDATE quarantine SET review_sent=1 WHERE id=?", (pid,))
            elif field == "approval_notified":
                await self.conn.execute("DELETE FROM approval_notices WHERE post=?", (pid,))
            elif field == "review_sent":
                await self.conn.execute("UPDATE manual_reviews SET sent=1 WHERE post=?", (pid,))
            elif field == "max_ready":
                await self.conn.execute("UPDATE posts SET max_dirty=0 WHERE id=?", (pid,))
            elif field == "buttons_ready":
                await self.conn.execute("UPDATE posts SET buttons_ready=1 WHERE id=?", (pid,))
            elif field in ("deleted", "notified", "reviewed_msg"):
                await self.conn.execute(f"UPDATE penalties SET {field}=1 WHERE post=?", (pid,))
