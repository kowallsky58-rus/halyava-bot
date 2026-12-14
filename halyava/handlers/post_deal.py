import asyncio

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

import keyboards as kb
from media import join_photos, suggest
from publishing import ask_category, show_preview
from pricing import Discount, OFFER, SINGLE, PRICE_PROMPT, kopecks, parse_prices, rub
from states import Deal

entry = Router()
entry.message.filter(F.chat.type == "private")
router = Router()
router.message.filter(F.chat.type == "private")


@entry.message(F.text == kb.ADD)
async def start(message: Message, state: FSMContext, config):
    await state.clear()
    await state.set_state(Deal.photos)
    notice = ("\nСервис распознаёт товар по фото и проверяет снимок при публикации. Не снимай личные данные."
              if config.vision_key else "")
    await message.answer("📸 Пришли 1–2 фото: товар и ценник покрупнее. "
                         "Когда всё загрузится, жми «Дальше»." + notice, reply_markup=kb.cancel)


@router.message(Deal.photos)
async def photos(message: Message, state: FSMContext, config):
    ids = (await state.get_data()).get("ids", [])
    if message.photo and len(ids) < 2:
        ids.append(message.photo[-1].file_id)
        await state.update_data(ids=ids)
        return await message.answer("Фото на месте! Добавь второе или жми «Дальше»."
                                    if len(ids) == 1 else "Оба фото на месте! Жми «Дальше».",
                                    reply_markup=kb.reply([kb.NEXT], [kb.STOP]))
    if not ids or message.text != kb.NEXT:
        return await message.answer("Пришли фото как картинку 📷" if not ids else
                                    "Беру до двух фото. Жми «Дальше» или отмени и начни заново.")
    photo = ids[0]
    idea = None
    if len(ids) == 2 or config.vision_key:
        try:
            files = [(await message.bot.download(fid)).getvalue() for fid in ids]
            if len(ids) == 2:
                photo = await asyncio.to_thread(join_photos, files)
        except (TelegramAPIError, OSError, ValueError):
            if len(ids) == 2:
                return await message.answer("Фото не склеились 😅 Нажми «Дальше» ещё раз.")
        else:
            if config.vision_key:
                idea = await suggest(files, config)
    await state.update_data(photo=photo, idea=idea)
    await state.set_state(Deal.description)
    if idea:
        return await message.answer(f"🤖 ИИ распознал: {idea}. Всё верно?",
                                    reply_markup=kb.reply([kb.CONFIRM], [kb.CORRECT]))
    await manual(message)


async def manual(message):
    await message.answer("Напиши название и размер товара без цен. Например, Шорты мужские (M, L). "
                         "Цены спрошу следующим сообщением.", reply_markup=kb.cancel)


@router.message(Deal.description)
async def description(message: Message, state: FSMContext):
    text = (message.text or "").strip()
    if text == kb.CORRECT:
        await state.update_data(idea=None)
        return await manual(message)
    if text == kb.CONFIRM:
        text = (await state.get_data()).get("idea") or ""
    if not 1 <= len(text) <= 350:
        return await message.answer("Напиши описание товара от 1 до 350 символов ✍️")
    offer = OFFER.fullmatch(text)
    match = offer or SINGLE.fullmatch(text)
    if not offer and (text.count("₽") > 1 or "вместо" in text.lower()):
        return await manual(message)
    title = match[1].strip() if match else text
    if not title:
        return await manual(message)
    await state.update_data(description=title)
    await state.set_state(Deal.prices)
    if offer:
        try:
            discount = Discount(kopecks(offer[2]), kopecks(offer[3]))
        except ValueError as error:
            return await message.answer(str(error), reply_markup=kb.cancel)
        return await check_discount(message, state, discount)
    await message.answer(PRICE_PROMPT, reply_markup=kb.cancel)


@router.message(Deal.prices)
async def prices(message: Message, state: FSMContext):
    try:
        discount = parse_prices(message.text or "")
    except ValueError as error:
        return await message.answer(str(error), reply_markup=kb.cancel)
    await check_discount(message, state, discount)


async def check_discount(message, state, discount):
    if not discount.accepted:
        await state.clear()
        return await message.answer(
            f"😅 Скидка всего {discount.percent}% (выгода {rub(discount.diff)}₽) — "
            "для нашего канала слабовато! Пропускаем скидки от 30% или крупную выгоду от 3000₽",
            reply_markup=kb.menu)
    await state.update_data(discount=discount)
    await ask_category(message, state, Deal.category)


@router.message(Deal.district)
async def district(message: Message, state: FSMContext):
    if message.text not in kb.DISTRICTS:
        return await message.answer("Выбери район кнопкой 👇", reply_markup=kb.areas)
    await state.update_data(district=message.text)
    await state.set_state(Deal.shop)
    await message.answer("Где именно? Например: ТЦ Коллаж, Terranova. "
                         "Если района не было в списке, допиши его здесь.", reply_markup=kb.cancel)


@router.message(Deal.shop)
async def shop(message: Message, state: FSMContext, db):
    text = (message.text or "").strip()
    if not 1 <= len(text) <= 110:
        return await message.answer("Напиши магазин и адрес текстом, до 110 символов 📍")
    await state.update_data(shop=text)
    await show_preview(message, state, db, Deal.preview)

