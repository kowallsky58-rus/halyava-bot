from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message, CallbackQuery
from aiogram.exceptions import TelegramAPIError
from contextlib import suppress

import keyboards as kb
from deal_search import PROMPT, NAV_TEXT, EMPTY, filters, select, request_text, tg_link, result_label
from states import Find, Search
from publishing import ask_category
from texts import display

router = Router()
router.message.filter(F.chat.type == "private")

def markup(rows=(), empty=False):
    buttons = [[InlineKeyboardButton(text=result_label(row)[:120], url=url)] for row, url in rows]
    if empty:
        buttons.append([InlineKeyboardButton(text=kb.ASK, callback_data="find:ask")])
    options = [InlineKeyboardButton(text=label, callback_data="find:" + action) for label, action in filters()]
    buttons.extend(options[i:i+2] for i in range(0, len(options), 2))
    return InlineKeyboardMarkup(inline_keyboard=buttons)

@router.message(CommandStart(deep_link=True, magic=F.args == "search"))
@router.message(F.text == kb.FIND)
async def begin(message: Message, state: FSMContext, db):
    await state.clear()
    await db.register(message.from_user.id, display(message.from_user))
    await state.set_state(Find.query)
    await message.answer(PROMPT, reply_markup=markup())

async def show(message, state, db, config):
    data = await state.get_data()
    rows = await db.find_deals(data.get("query", ""), category=data.get("category"), district=data.get("district"))
    text = ("Найдено: " + str(len(rows)) + " (до 10 свежих скидок)" if rows else EMPTY)
    if request_text(data):
        text += "\n" + request_text(data)
    await message.answer(text, reply_markup=markup([(r, tg_link(config.channel, r)) for r in rows], not rows))

@router.message(Find.query, F.text & ~F.text.startswith("/") & ~F.text.in_({kb.STOP, kb.ADD, kb.ASK, kb.ME}))
async def search_text(message: Message, state: FSMContext, db, config):
    query = message.text.strip()
    if not 1 <= len(query) <= 350:
        return await message.answer("Введите запрос до 350 символов.")
    await state.update_data(query=query)
    await show(message, state, db, config)

@router.callback_query(F.data.startswith("find:"))
async def choose(callback: CallbackQuery, state: FSMContext, db, config):
    message = callback.message
    if not isinstance(message, Message) or message.chat.id != callback.from_user.id or await state.get_state() != Find.query.state:
        return await callback.answer("Открой поиск заново.")
    choice = callback.data[5:]
    data = await state.get_data()
    await callback.answer()
    if choice == "ask":
        query = request_text(data)
        await state.clear()
        if query:
            await state.update_data(query=query)
            await ask_category(message, state, Search.category)
        else:
            await state.set_state(Search.query)
            await message.answer("Что ищешь и какой бюджет?", reply_markup=kb.cancel)
        return
    if choice == "add":
        from handlers.post_deal import start
        return await start(message, state, config)
    if select(data, choice):
        await state.set_data(data)
        await show(message, state, db, config)

@router.message(Command("post_search"))
async def post_search(message: Message, config, db, bot_name):
    if message.from_user.id != config.admin_id:
        return await message.answer("Команда доступна только администратору.")
    photo = message.photo[-1].file_id if message.photo else None
    if photo:
        await message.bot.send_photo(config.channel, photo, caption=NAV_TEXT, reply_markup=kb.navigator(bot_name))
    else:
        await message.bot.send_message(config.channel, NAV_TEXT, reply_markup=kb.navigator(bot_name))
    status = "✅ Навигатор опубликован в Telegram."
    if db.max_client:
        try:
            await db.max_client.post_navigator(photo)
            status += " И в MAX."
        except Exception:
            status += " MAX: не удалось опубликовать."
    await message.answer(status)
