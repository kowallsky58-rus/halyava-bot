from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

import keyboards as kb
from texts import display, profile

router = Router()
router.message.filter(F.chat.type == "private")


@router.message(CommandStart())
@router.message(Command("cancel"))
@router.message(F.text.in_({kb.STOP, kb.ME}))
async def home(message: Message, state: FSMContext, db):
    await state.clear()
    user = message.from_user
    await db.register(user.id, display(user))
    if message.text == kb.ME:
        text = profile(*await db.stats(user.id))
    elif message.text == kb.STOP or message.text == "/cancel":
        text = "Окей, отменили. Что дальше? 👇"
    else:
        text = ("🔥 Халява, приди!\nЖивые скидки твоего города. Здесь и сейчас.\n\n"
                "За находку получишь 50 XP, а за скидку от 80% — 80 XP. За каждую покупку по твоей наводке "
                "получишь ещё 100 XP! А если ищешь что-то сам — зови халяву 🙏")
    await message.answer(text, reply_markup=kb.menu)
