import re


CHANNEL_BOT = "halyava_pridi_pnz_bot"
CHANNEL_FOOTER = f"🤖 Нашёл дешевле? Закинь в @{CHANNEL_BOT}"

RANKS = (
    (0, "🐣 Новичок"), (150, "🏹 Охотник"), (500, "⚡ Профи"),
    (1500, "🔥 Легенда"), (4000, "🎓 Магистр"),
)


def rank(xp):
    return next(name for limit, name in reversed(RANKS) if max(0, xp) >= limit)


def promotion(before, after):
    if rank(before) == rank(after):
        return ""
    return f"\n🎉 Новый ранг! Теперь ты — {rank(after)}!"


def display(user):
    return "@" + user.username if user.username else " ".join(user.full_name.split())[:90]


def public_name(first_name):
    name = " ".join((first_name or "").split())
    # Telegram auto-links handles, addresses and phone numbers even in plain text.
    name = re.sub(r"(?<!\S)@[A-Za-z0-9_]+(?=\s|$)", "", name).strip()
    if not name or re.search(r"[@/:#$]|\w\.[^\W\d_]{2,}|\d[\d ()+-]{5,}\d", name):
        return "Охотник"
    return name


def without_author_handle(body, username, name):
    if not username:
        return body
    login = re.escape(username)
    pattern = rf"(?:@|(?:https?://)?(?:t\.me|telegram\.me)/){login}(?![a-z0-9_])"
    return re.sub(pattern, lambda _: name, body, flags=re.IGNORECASE | re.ASCII)


def public_stored_body(body, username=None):
    """Clean an old saved byline before reusing its text in the channel."""
    body = body.removesuffix("\n\n" + CHANNEL_FOOTER)
    # The generated author line is last, followed only by optional category tags.
    match = re.search(r"\n(?:Нашёл|Ищет): [^\n]*? (?P<handle>@[A-Za-z0-9_]+)"
                      r"(?=\s*(?:#[^\n]*)?\Z)", body)
    if match:
        body = without_author_handle(body, match["handle"][1:], "Охотник")
    return without_author_handle(body, username, "Охотник") + "\n\n" + CHANNEL_FOOTER


def profile(user, position, top, deals, catches):
    xp = user["xp"]
    progress = next((f"До ранга «{name}» ещё {limit - xp} XP"
                     for limit, name in RANKS if limit > xp), "Ты на вершине! 👑")
    leaders = "\n".join(f"{i}. {r['name']} · {r['xp']} XP"
                        for i, r in enumerate(top, 1))
    return (f"{rank(xp)} · {user['name']}\n⭐ {xp} XP · №{position} в городе\n"
            f"{progress}\n\n🔥 Твоих находок: {deals}\n"
            f"🛍 По твоим наводкам купили: {catches}\n\n🏆 Топ-5 города\n{leaders}")


def caption(data, user, xp):
    name = public_name(user.first_name)
    category = data["category"]
    if "query" in data:
        body = (f"🙏 Ищу халяву\n\n{data['query']}\n\nИщет: {rank(xp)} {name}"
                f"\n\n#ищухаляву {category}")
    else:
        district = "".join(c for c in data["district"].lower() if c.isalnum())
        discount = data["discount"]
        body = (f"{discount.heading}\n\n{data['description']}\n{discount.price_line}\n\n"
                f"📍 {data['district']} · {data['shop']}\n"
                f"Нашёл: {rank(xp)} {name}\n\n{category} #{district}")
    return without_author_handle(body, user.username, name) + "\n\n" + CHANNEL_FOOTER
