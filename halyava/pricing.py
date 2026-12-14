"""All amounts are integer kopecks, including the eligibility threshold."""
import re
from dataclasses import dataclass
from fractions import Fraction

AMOUNT = r"[0-9]{1,12}(?:[.,][0-9]{1,2})?"
PAIR = re.compile(rf"({AMOUNT})(?:\s*₽)?\s+(?:вместо\s+)?({AMOUNT})(?:\s*₽)?", re.I)
# Require a delimiter and currency signs so sizes and model numbers stay in the title.
DISPLAY_AMOUNT = rf"(?:[0-9]{{1,3}}(?:[ \u00a0\u202f][0-9]{{3}}){{1,3}}(?:[.,][0-9]{{1,2}})?|{AMOUNT})"
OFFER = re.compile(
    rf"(.+?)(?:,\s+|\n\s*|(?<![0-9]),)({DISPLAY_AMOUNT})\s*₽\s+вместо\s+({DISPLAY_AMOUNT})\s*₽[.!]?", re.I | re.S)
SINGLE = re.compile(rf"(.+?)(?:,\s*|\s+){DISPLAY_AMOUNT}\s*₽[.!]?", re.S)
PRICE_PROMPT = ("Пришли две цены в рублях через пробел. Сначала новую, затем старую. "
                "Например, 590 2590. Пиши тысячи без пробелов.")


def kopecks(value):
    whole, _, fraction = "".join(value.split()).replace(",", ".").partition(".")
    return int(whole) * 100 + int(fraction.ljust(2, "0"))


def rub(amount):
    whole, cents = divmod(amount, 100)
    return f"{whole},{cents:02d}" if cents else str(whole)


@dataclass(frozen=True)
class Discount:
    new: int
    old: int

    def __post_init__(self):
        if not 0 <= self.new < self.old:
            raise ValueError("Новая цена должна быть меньше старой. " + PRICE_PROMPT)

    @property
    def diff(self):
        return self.old - self.new

    @property
    def percent(self):
        return round(Fraction(100 * self.diff, self.old))

    @property
    def accepted(self):
        return self.percent >= 30 or self.diff >= 300_000

    @property
    def reward(self):
        return 80 if self.percent >= 80 else 50

    @property
    def heading(self):
        pct = self.percent
        if pct >= 80:
            return f"🤯 ПРОСТО АНРИЛ ЦЕНА! · Скидка {pct}%"
        if pct >= 50:
            return f"💣 ХАЛЯВА! · Скидка {pct}%"
        if pct >= 30:
            return f"🔥 ИНТЕРЕСНО · Скидка {pct}%"
        prefix = "💎 КРУПНЫЙ УЛОВ · " if pct >= 15 else ""
        return f"{prefix}Выгода {rub(self.diff)}₽ (-{pct}%)"

    @property
    def price_line(self):
        line = f"{rub(self.new)}₽ вместо {rub(self.old)}₽"
        if self.percent >= 30:
            line += f" · Экономия {rub(self.diff)}₽"
        return line


def parse_prices(text):
    match = PAIR.fullmatch(text.strip())
    if not match:
        raise ValueError(PRICE_PROMPT)
    return Discount(*(kopecks(value) for value in match.groups()))
