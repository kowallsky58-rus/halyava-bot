from delivery import DeliveryError, notify
from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

import keyboards as kb
from publishing import ask_category
from states import Search
from texts import display

entry = Router()
entry.message.filter(F.chat.type == "private")
router = Router()
router.message.filter(F.chat.type == "private")


links = Router()
links.message.filter(F.chat.type == "private")


@links.message(CommandStart(deep_link=True))
async def open_tip(message: Message, command: CommandObject, state: FSMContext, db):
    await state.clear()
    post = await db.lookup(command.args.removeprefix("tip_"))
    if not post or post["kind"] != "search" or post["author"] == message.from_user.id:
        return await message.answer("Тут подсказка не нужна. Поищем ещё? 👇", reply_markup=kb.menu)
    await state.update_data(pid=post["id"], author=post["author"], body=post["body"])
    await state.set_state(Search.tip)
    await message.answer(f"{post['body']}\n\n👀 Где видел и сколько стоит? Напиши одним "
                         "сообщением. Передам текст и твой @ник или имя автору.", reply_markup=kb.cancel)


@entry.message(F.text == kb.ASK)
async def ask(message: Message, state: FSMContext):
    await state.clear()
    await state.set_state(Search.query)
    await message.answer("Что ищешь и какой бюджет? Например: Ищу белые кеды 38 размера "
                         "до 2000₽ 👟", reply_markup=kb.cancel)


@router.message(Search.query)
async def query(message: Message, state: FSMContext):
    text = (message.text or "").strip()
    if not 1 <= len(text) <= 600:
        return await message.answer("Опиши свою хотелку текстом, до 600 символов 🙏")
    await state.update_data(query=text)
    await ask_category(message, state, Search.category)


@router.message(Search.tip)
async def tip(message: Message, state: FSMContext, db):
    text = (message.text or "").strip()
    if not 1 <= len(text) <= 900:
        return await message.answer("Пришли наводку текстом, до 900 символов 👀")
    data = await state.get_data()
    if not await db.lookup(data["pid"]):
        await state.clear()
        return await message.answer("Запрос уже удалён", reply_markup=kb.menu)
    try:
        await notify(message.bot, db,
            data["author"], f"👀 Наводка от {display(message.from_user)}\n\n{text}"
                            f"\n\nТвой запрос:\n{data['body']}")
        answer = "Передал! Спасибо за помощь 💛"
    except (TelegramAPIError, DeliveryError):
        answer = "Не получилось достучаться до автора 😔 Попробуй позже."
    await state.clear()
    await message.answer(answer, reply_markup=kb.menu)

