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


def profile(user, position, top, deals, catches):
    xp = user["xp"]
    progress = next((f"До ранга «{name}» ещё {limit - xp} XP"
                     for limit, name in RANKS if limit > xp), "Ты на вершине! 👑")
    leaders = "\n".join(f"{i}. {r['name']} · {r['xp']} XP"
                        for i, r in enumerate(top, 1))
    return (f"{rank(xp)} · {user['name']}\n⭐ {xp} XP · №{position} в городе\n"
            f"{progress}\n\n🔥 Твоих находок: {deals}\n"
            f"🛍 По твоим наводкам купили: {catches}\n\n🏆 Топ-5 города\n{leaders}")


def caption(data, name, xp):
    category = data["category"]
    if "query" in data:
        return (f"🙏 Ищу халяву\n\n{data['query']}\n\nИщет: {rank(xp)} {name}"
                f"\n\n#ищухаляву {category}")
    district = "".join(c for c in data["district"].lower() if c.isalnum())
    discount = data["discount"]
    return (f"{discount.heading}\n\n{data['description']}\n{discount.price_line}\n\n"
            f"📍 {data['district']} · {data['shop']}\n"
            f"Нашёл: {rank(xp)} {name}\n\n{category} #{district}")
