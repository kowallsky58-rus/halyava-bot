from aiogram.types import (InlineKeyboardButton, InlineKeyboardMarkup,
                           KeyboardButton, ReplyKeyboardMarkup)

from texts import CHANNEL_BOT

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


menu = reply([ADD, ASK], [ME])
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


def with_bot_link(markup):
    markup.inline_keyboard.append([InlineKeyboardButton(
        text="➕ Закинуть скидку / Позвать халяву", url=f"https://t.me/{CHANNEL_BOT}")])
    return markup


def search(pid, bot_name, reports=0):
    markup = inline(pid, report_button(reports))
    markup.inline_keyboard.insert(0, [InlineKeyboardButton(
        text="👀 Я видел это!", url=f"https://t.me/{bot_name}?start=tip_{pid}")])
    return with_bot_link(markup)


def reactions(pid, caught=0, gone=0, reports=0):
    from database import GONE_LIMIT
    if gone >= GONE_LIMIT:
        return with_bot_link(inline(pid))
    markup = inline(pid, (f"🔥 Поймал халяву! ({caught})", "caught"),
                   (f"💨 Уже разобрали ({gone})", "gone"), report_button(reports))
    return with_bot_link(markup)
