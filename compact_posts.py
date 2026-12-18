"""Read immutable stored captions, including captions made before compact rendering."""
import re
from html import escape
from pricing import Discount, kopecks, rub
from texts import CHANNEL_FOOTER, RANKS, public_stored_body

PRICE = re.compile(r"\n(\d+(?:[.,]\d+)?)₽ вместо (\d+(?:[.,]\d+)?)₽[^\n]*\n\n📍 ")

def clean(body):
    return public_stored_body(body).removesuffix("\n\n" + CHANNEL_FOOTER).removesuffix(CHANNEL_FOOTER).rstrip()

def flat(value):
    return " ".join(value.split())

def fields(body):
    body = clean(body)
    _, sep, rest = body.partition("\n\n")
    if not sep or not (price := PRICE.search(rest)):
        return None
    tail = rest[price.end():]
    place, sep, author = tail.partition("\nНашёл: ")
    district, divider, location = place.partition(" · ")
    byline, _, tags = author.partition("\n\n")
    if not sep or not divider:
        return None
    category, _, tag = tags.partition(" ")
    for _, rank in RANKS:
        if byline.startswith(rank + " "):
            byline = rank.split()[0] + " " + byline[len(rank)+1:]
            break
    return dict(title=flat(rest[:price.start()]), location=flat(location), district=flat(district),
                category=category, tag=flat(tag), byline=flat(byline),
                discount=Discount(kopecks(price[1]), kopecks(price[2])))

def compact(body, caught=0, gone=0):
    from database import GONE_LIMIT
    d = fields(body)
    if not d:
        text = escape(clean(body))
        return f"❌ РАЗОБРАНО | <s>{text}</s>" if gone >= GONE_LIMIT else text
    disc = d["discount"]
    title = escape(d["title"])
    if gone >= GONE_LIMIT:
        line = f"❌ РАЗОБРАНО | <s>{title}</s>"
    elif caught >= 2:
        line = f"⚡ ДВИЖ ({caught}) · -{disc.percent}% | {title}"
    else:
        line = f"🔥 -{disc.percent}% | {title}"
    return "\n".join((line,
        f"💸 {rub(disc.new)} ₽ вместо <s>{rub(disc.old)} ₽</s> (выгода {rub(disc.diff)} ₽)",
        f"📍 {escape(d['location'])} ({escape(d['tag'] or d['district'])})",
        f"{escape(d['category'])} · Нашёл: {escape(d['byline'])}"))
