"""Calorie estimation with Claude."""
import base64
import json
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


class FridgeItem(BaseModel):
    name: str
    qty: float | None = Field(None, description="Количество, если известно")
    unit: str = Field("", description="г, мл или шт; пусто, если количество неизвестно")


class Estimate(BaseModel):
    is_food: bool
    title: str = Field(description="Короткое название приёма пищи целиком")
    meal_type: Literal["breakfast", "lunch", "dinner", "snack", "unknown"]
    items: list[Item]
    eaten_minutes_ago: int
    comment: str
    fridge_used: list[FridgeItem] = Field(
        default_factory=list,
        description="Что из списка холодильника пошло в эту еду (названия как в списке)",
    )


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
    fridge_used: list[FridgeItem] = []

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
            fridge_used=e.fridge_used,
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


async def _parse(system: str, content: list[dict], schema):
    resp = await client().beta.messages.parse(
        model=config.MODEL,
        max_tokens=16000,
        system=system,
        output_config={"effort": config.EFFORT},
        output_format=schema,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        messages=[{"role": "user", "content": content}],
    )
    if resp.stop_reason == "refusal" or resp.parsed_output is None:
        raise RuntimeError(f"Claude не ответил (stop_reason={resp.stop_reason})")
    return resp.parsed_output


async def estimate(parts: list[dict], now: datetime, previous: str | None = None,
                   fridge: list[dict] | None = None) -> Meal:
    """parts: image/text content blocks describing what was eaten.

    previous: JSON of an earlier estimate when the user sends a correction.
    """
    header = f"Сейчас {now.strftime('%Y-%m-%d %H:%M, %A')}."
    if previous:
        header += (
            "\nЭто уточнение к уже посчитанному приёму пищи. Предыдущая оценка:\n"
            f"{previous}\nПересчитай с учётом уточнения пользователя (оно в конце)."
        )
    if fridge and not previous:
        header += (
            "\nЧто сейчас лежит в холодильнике у пользователя (fridge_used заполняй, только если "
            "еда явно приготовлена из этого; иначе пустой список):\n"
            + json.dumps(fridge, ensure_ascii=False)
        )
    content = [{"type": "text", "text": header}, *parts]
    est = await _parse(SYSTEM, content, Estimate)
    if not est.is_food or not est.items:
        raise NotFood(est.comment)
    return Meal.from_estimate(est)


# --- fridge photo -------------------------------------------------------------

class FridgeList(BaseModel):
    items: list[FridgeItem]


FRIDGE_SYSTEM = """Пользователь показывает, что у него есть из еды: фото холодильника, полки, \
покупок или чека, либо пишет списком. Перечисли продукты коротко по-русски ("яйца", "куриное \
филе", "рис"). Количество ставь, только если его видно или оно названо; единицы: г, мл или шт. \
Не выдумывай то, чего не видно. Приправы, соусы и напитки без калорий не включай."""


async def read_fridge(parts: list[dict]) -> list[FridgeItem]:
    return (await _parse(FRIDGE_SYSTEM, parts, FridgeList)).items


# --- what to eat --------------------------------------------------------------

class Idea(BaseModel):
    title: str
    why: str = Field(description="Одна короткая фраза, чем это хорошо сейчас")
    kcal: float
    protein: float
    fat: float
    carbs: float
    uses_from_fridge: list[str]


class Ideas(BaseModel):
    ideas: list[Idea]


SUGGEST_SYSTEM = """Ты помогаешь решить, что съесть, чтобы попасть в дневную норму КБЖУ. \
Дай 2-3 конкретных варианта с порциями в граммах прямо в названии ("Омлет из 3 яиц с сыром 30 г"). \
Если передан холодильник, в первую очередь собирай из него; можно добавить 1-2 простых продукта, \
которых нет. Готовка не дольше 20 минут, если пользователь не просит иначе. Учитывай время суток \
и что уже съедено сегодня. Если норма уже закрыта, предложи что-то лёгкое или честно скажи, что \
лучше не есть. Пиши по-русски, без воды."""


async def suggest(context: dict, wish: str = "") -> list[Idea]:
    text = json.dumps(context, ensure_ascii=False)
    if wish:
        text += f"\nПожелание пользователя: {wish}"
    return (await _parse(SUGGEST_SYSTEM, [{"type": "text", "text": text}], Ideas)).ideas


# --- evening note -------------------------------------------------------------

class Note(BaseModel):
    text: str = Field(description="1-2 коротких предложения")


NOTE_SYSTEM = """По итогам дня в КБЖУ дай один короткий практичный совет на вечер (1-2 \
предложения, по-русски, без морали и смайлов). Например, чем добрать белок, если его мало, или \
что лучше уже не есть. Если всё ровно, просто коротко похвали."""


async def evening_note(context: dict) -> str:
    return (await _parse(NOTE_SYSTEM, [{"type": "text",
                                        "text": json.dumps(context, ensure_ascii=False)}], Note)).text
