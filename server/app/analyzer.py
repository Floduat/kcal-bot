"""Calorie estimation with Claude."""
import base64
from datetime import datetime
from typing import Literal

import anthropic
from pydantic import BaseModel, Field

from . import config

_client: anthropic.AsyncAnthropic | None = None


def client() -> anthropic.AsyncAnthropic:
    global _client
    if _client is None:
        _client = anthropic.AsyncAnthropic()
    return _client

SYSTEM = """Ты нутрициолог-калькулятор в Telegram-боте. Пользователь присылает, что он съел: \
фото еды, текст, расшифровку голосового или кадры из видео. Иногда это этикетка или чек.

Твоя задача: определить блюда и продукты, оценить вес каждой позиции в граммах и посчитать \
калории и БЖУ.

Правила:
- Оценивай вес по визуальным подсказкам: размер тарелки, приборов, руки, упаковки. Если на \
этикетке есть вес или КБЖУ на 100 г, используй их.
- Если пользователь назвал вес или количество, это важнее твоей оценки.
- Учитывай скрытые калории: масло при жарке, соусы, сахар в напитках. Не завышай и не \
занижай нарочно, давай самую вероятную оценку.
- Названия пиши по-русски, коротко и по-человечески ("гречка с курицей", а не \
"крупа гречневая отварная").
- Если на входе нет еды или напитков с калориями (вода, чай без сахара — это 0 ккал, но \
это всё ещё еда), поставь is_food=false.
- eaten_minutes_ago: если пользователь явно говорит, что ел раньше ("на обед", "вчера вечером", \
"час назад"), посчитай, сколько минут назад это было относительно текущего времени. Иначе 0.
- meal_type выбирай по смыслу и по времени суток.
- comment: одна короткая фраза, если есть что уточнить (например, "не видно, сколько масла"). \
Иначе пустая строка.
"""


class Item(BaseModel):
    name: str
    grams: float
    kcal: float
    protein: float
    fat: float
    carbs: float


class Estimate(BaseModel):
    is_food: bool
    title: str = Field(description="Короткое название приёма пищи целиком")
    meal_type: Literal["breakfast", "lunch", "dinner", "snack", "unknown"]
    items: list[Item]
    eaten_minutes_ago: int
    comment: str


class Meal(BaseModel):
    """Estimate with totals computed in code."""

    title: str
    meal_type: str
    items: list[Item]
    kcal: float
    protein: float
    fat: float
    carbs: float
    eaten_minutes_ago: int
    comment: str

    @classmethod
    def from_estimate(cls, e: Estimate) -> "Meal":
        return cls(
            title=e.title,
            meal_type=e.meal_type,
            items=e.items,
            kcal=round(sum(i.kcal for i in e.items)),
            protein=round(sum(i.protein for i in e.items), 1),
            fat=round(sum(i.fat for i in e.items), 1),
            carbs=round(sum(i.carbs for i in e.items), 1),
            eaten_minutes_ago=max(0, e.eaten_minutes_ago),
            comment=e.comment,
        )


class NotFood(Exception):
    pass


def image_part(jpeg: bytes, media_type: str = "image/jpeg") -> dict:
    return {
        "type": "image",
        "source": {
            "type": "base64",
            "media_type": media_type,
            "data": base64.standard_b64encode(jpeg).decode(),
        },
    }


async def estimate(parts: list[dict], now: datetime, previous: str | None = None) -> Meal:
    """parts: image/text content blocks describing what was eaten.

    previous: JSON of an earlier estimate when the user sends a correction.
    """
    header = f"Сейчас {now.strftime('%Y-%m-%d %H:%M, %A')}."
    if previous:
        header += (
            "\nЭто уточнение к уже посчитанному приёму пищи. Предыдущая оценка:\n"
            f"{previous}\nПересчитай с учётом уточнения пользователя (оно в конце)."
        )
    content = [{"type": "text", "text": header}, *parts]

    resp = await client().beta.messages.parse(
        model=config.MODEL,
        max_tokens=16000,
        system=SYSTEM,
        output_config={"effort": config.EFFORT},
        output_format=Estimate,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        messages=[{"role": "user", "content": content}],
    )
    if resp.stop_reason == "refusal" or resp.parsed_output is None:
        raise RuntimeError(f"Claude не ответил (stop_reason={resp.stop_reason})")
    est = resp.parsed_output
    if not est.is_food or not est.items:
        raise NotFood(est.comment)
    return Meal.from_estimate(est)
