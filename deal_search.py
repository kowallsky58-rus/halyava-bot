"""Shared search labels, filters and link helpers."""
import keyboards as kb

PROMPT = "🔍 Введите название товара, магазина или района (например: кофе, куртка, Коллаж) — или выберите фильтр ниже:"
NAV_TEXT = "🔍 Ищешь конкретную скидку? Найди товар, магазин или выбери район и категорию в боте."
NAV_LABEL = "🔍 Найти нужную скидку / Фильтр по районам"
EMPTY = "Ничего не нашли. Позвать халяву по этому запросу?"
MAX_BOT = "se14899999_bot"

def filters():
    return ([(label, "cat:" + key) for key, (label, _) in kb.CATEGORIES.items()] +
            [(label, "area:" + str(i)) for i, label in enumerate(kb.DISTRICTS)] +
            [("Сбросить фильтры", "reset"), (kb.ADD, "add")])

def select(data, choice):
    key, _, value = choice.partition(":")
    if key == "cat" and value in kb.CATEGORIES:
        data["category"] = kb.CATEGORIES[value][1]
    elif key == "area" and value in map(str, range(len(kb.DISTRICTS))):
        data["district"] = kb.DISTRICTS[int(value)]
    elif key == "reset":
        for key in ("query", "category", "district"):
            data.pop(key, None)
    else:
        return False
    return True

def request_text(data):
    return " ".join(filter(None, (data.get("query"), data.get("category"), data.get("district"))))

def tg_link(channel, row):
    target = str(channel)
    path = target[1:] if target.startswith("@") else "c/" + str(row["channel"]).removeprefix("-100")
    return f"https://t.me/{path}/{row['tg_message_id']}"

def result_label(row):
    return f"{row['title'][:75]} · {row['location'][:42]}"
