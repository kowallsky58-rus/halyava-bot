from aiogram.fsm.state import State, StatesGroup


class Find(StatesGroup):
    query = State()


class Deal(StatesGroup):
    photos = State()
    description = State()
    prices = State()
    category = State()
    district = State()
    shop = State()
    preview = State()


class Search(StatesGroup):
    query = State()
    category = State()
    preview = State()
    tip = State()
