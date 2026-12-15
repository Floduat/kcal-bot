"""Logic shared by the bot, the MCP server and the Web App."""
import html
import json
import logging
from datetime import timedelta

from aiogram import Bot
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo

from . import analyzer, config, db

BOT: Bot | None = None
log = logging.getLogger("service")

MEAL_NAMES = {
    "breakfast": "Завтрак",
    "lunch": "Обед",
    "dinner": "Ужин",
    "snack": "Перекус",
    "unknown": "Приём пищи",
}


def fmt(v: float) -> str:
    return f"{v:.0f}"


def day_bounds(day=None):
    now = db.now()
    start = (day or now).replace(hour=0, minute=0, second=0, microsecond=0)
    return start, start + timedelta(days=1)


def day_total(user_id: int) -> float:
    return sum(r["kcal"] for r in db.meals_between(user_id, *day_bounds()))


def total_line(user_id: int) -> str:
    rows = db.meals_between(user_id, *day_bounds())
    u = db.user(user_id)
    tot = {k: sum(r[k] for r in rows) for k in ("kcal", "protein", "fat", "carbs")}
    goal = u["goal_kcal"]
    if goal:
        line = f"За сегодня: <b>{fmt(tot['kcal'])} / {goal} ккал</b> (осталось {fmt(goal - tot['kcal'])})"
    else:
        line = f"За сегодня: <b>{fmt(tot['kcal'])} ккал</b>"
    macros = []
    for k, letter in (("protein", "Б"), ("fat", "Ж"), ("carbs", "У")):
        g = u[f"goal_{k}"]
        macros.append(f"{letter} {fmt(tot[k])}" + (f"/{g}" if g else ""))
    return line + "\n" + " · ".join(macros)


def render(meal: analyzer.Meal, user_id: int) -> str:
    lines = [
        f"🍽 <b>{html.escape(meal.title)}</b> — <b>{fmt(meal.kcal)} ккал</b>",
        f"Б {fmt(meal.protein)} · Ж {fmt(meal.fat)} · У {fmt(meal.carbs)}",
        "",
    ]
    for i in meal.items:
        lines.append(f"• {html.escape(i.name)}, {fmt(i.grams)} г — {fmt(i.kcal)} ккал")
    if meal.comment:
        lines += ["", f"💬 {html.escape(meal.comment)}"]
    lines += ["", total_line(user_id), "<i>Ответь на это сообщение, чтобы поправить.</i>"]
    return "\n".join(lines)


def meal_kb(meal_id: int) -> InlineKeyboardMarkup:
    row = [InlineKeyboardButton(text="🗑 Удалить", callback_data=f"del:{meal_id}")]
    if config.PUBLIC_URL:
        row.append(InlineKeyboardButton(
            text="📒 Дневник", web_app=WebAppInfo(url=f"{config.PUBLIC_URL}/app/")))
    return InlineKeyboardMarkup(inline_keyboard=[row])


def meal_from_row(r) -> analyzer.Meal:
    return analyzer.Meal(
        title=r["title"], meal_type=r["meal_type"],
        items=[analyzer.Item(**i) for i in json.loads(r["items"])],
        kcal=r["kcal"], protein=r["protein"], fat=r["fat"], carbs=r["carbs"],
        eaten_minutes_ago=0, comment="",
    )


async def save_meal(
    user_id: int,
    chat_id: int,
    meal: analyzer.Meal,
    source: str,
    *,
    meal_id: int | None = None,
    status_msg_id: int | None = None,
) -> int:
    """Create a meal (or update meal_id) and show the result in Telegram.

    status_msg_id: a bot message to turn into the result card (new meals only).
    """
    bot = BOT
    if meal_id:
        prev = db.get_meal(meal_id)
        db.update_meal(meal_id, meal, prev["source"] + " || правка: " + source)
        if bot and prev["bot_msg_id"]:
            try:
                await bot.edit_message_text(
                    render(meal, user_id), chat_id=prev["chat_id"],
                    message_id=prev["bot_msg_id"], reply_markup=meal_kb(meal_id),
                )
            except Exception:
                log.exception("could not edit meal %s in Telegram", meal_id)
        if bot and status_msg_id:
            try:
                await bot.edit_message_text("Поправил ✅", chat_id=chat_id,
                                            message_id=status_msg_id)
            except Exception:
                log.exception("could not edit status message")
        return meal_id

    eaten_at = db.now() - timedelta(minutes=meal.eaten_minutes_ago)
    new_id = db.add_meal(user_id, chat_id, eaten_at, meal, source)
    if bot:
        text, kb = render(meal, user_id), meal_kb(new_id)
        try:
            if status_msg_id:
                await bot.edit_message_text(text, chat_id=chat_id, message_id=status_msg_id,
                                            reply_markup=kb)
                db.set_bot_msg(new_id, status_msg_id)
            else:
                msg = await bot.send_message(chat_id, text, reply_markup=kb)
                db.set_bot_msg(new_id, msg.message_id)
        except Exception:
            log.exception("could not show meal %s in Telegram", new_id)
    return new_id


def weight_text(user_id: int, kg: float) -> str:
    rows = db.weights(user_id, db.now() - timedelta(days=8))
    week_ago = [r for r in rows if r["measured_at"] <= (db.now() - timedelta(days=6)).isoformat()]
    line = f"⚖️ <b>{kg:.1f} кг</b>"
    if week_ago:
        diff = kg - week_ago[-1]["kg"]
        line += f" ({'+' if diff >= 0 else '−'}{abs(diff):.1f} за неделю)"
    return line


def weight_kb(wid: int) -> InlineKeyboardMarkup:
    row = [InlineKeyboardButton(text="🗑 Удалить", callback_data=f"delw:{wid}")]
    if config.PUBLIC_URL:
        row.append(InlineKeyboardButton(
            text="📈 График", web_app=WebAppInfo(url=f"{config.PUBLIC_URL}/app/#weight")))
    return InlineKeyboardMarkup(inline_keyboard=[row])
