from aiogram.types import (InlineKeyboardButton, InlineKeyboardMarkup,
                           KeyboardButton, ReplyKeyboardMarkup)

from texts import CHANNEL_BOT

FIND = "🔍 Найти скидку"
ADD = "🔥 Закинуть халяву"
ASK = "🙏 Позвать халяву"
ME = "🏆 Мой профиль"
STOP = "❌ Отмена"
NEXT = "Дальше ➡️"
CONFIRM = "✅ Да, всё четко"
CORRECT = "✏️ Исправить вручную"
DISTRICTS = ("Центр", "Арбеково", "Спутник", "Терновка", "Другой район")


def reply(*rows):
    return ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text=t) for t in row]
                                         for row in rows], resize_keyboard=True)


menu = reply([FIND], [ADD, ASK], [ME])
cancel = reply([STOP])
areas = reply(DISTRICTS[:2], DISTRICTS[2:4], DISTRICTS[4:], [STOP])


def inline(pid, *choices):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=label, callback_data=f"{action}:{pid}")]
        for label, action in choices])


CATEGORIES = {
    "food": ("🍔 Еда и продукты", "#еда"),
    "clothes": ("👕 Одежда и обувь", "#одежда"),
    "cleaning": ("🧴 Бытовая химия", "#бытхим"),
    "home": ("🏠 Для дома и кухни", "#дом"),
    "services": ("💅 Услуги и красота", "#услуги"),
    "other": ("📦 Разное", "#разное"),
}


def categories():
    buttons = [InlineKeyboardButton(text=label, callback_data=f"category:{key}")
               for key, (label, _) in CATEGORIES.items()]
    return InlineKeyboardMarkup(inline_keyboard=[buttons[i:i+2] for i in range(0, len(buttons), 2)])


def preview(pid):
    return inline(pid, ("✅ Опубликовать", "publish"), (STOP, "cancel"))


def report_button(count):
    return f"⚠️ Фейк / Спам ({count})", "report"


def with_bot_link(markup, bot_name=CHANNEL_BOT):
    markup.inline_keyboard.append([InlineKeyboardButton(
        text="🔍 Поиск / ➕ Закинуть", url=f"https://t.me/{bot_name}?start=search")])
    return markup


def search(pid, bot_name, reports=0):
    markup = inline(pid, report_button(reports))
    markup.inline_keyboard.insert(0, [InlineKeyboardButton(
        text="👀 Я видел это!", url=f"https://t.me/{bot_name}?start=tip_{pid}")])
    return with_bot_link(markup, bot_name or CHANNEL_BOT)


def reactions(pid, caught=0, gone=0, reports=0, bot_name=CHANNEL_BOT):
    from database import GONE_LIMIT
    markup = InlineKeyboardMarkup(inline_keyboard=[])
    if gone < GONE_LIMIT:
        markup.inline_keyboard.append([InlineKeyboardButton(text=label, callback_data=f"{action}:{pid}")
            for label, action in ((f"🔥 {caught}", "caught"), (f"💨 {gone}", "gone"), (f"⚠️ {reports}", "report"))])
    return with_bot_link(markup, bot_name)


def navigator(bot_name):
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
        text="🔍 Найти нужную скидку / Фильтр по районам", url=f"https://t.me/{bot_name}?start=search")]])
