"""Evening/weekly summaries and reminders at times each user picks."""
import asyncio
import logging
from datetime import datetime, timedelta

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from . import config, db, service

log = logging.getLogger("scheduler")

# Don't fire a missed notification more than this late (e.g. after a restart)
GRACE = timedelta(hours=2)


def _due(now: datetime, hhmm: str) -> bool:
    try:
        h, m = (int(x) for x in hhmm.split(":"))
    except ValueError:
        return False
    at = now.replace(hour=h, minute=m, second=0, microsecond=0)
    return at <= now < at + GRACE


async def _send(user_id: int, text: str, kb: InlineKeyboardMarkup | None = None) -> None:
    if service.BOT:
        await service.BOT.send_message(user_id, text, reply_markup=kb)


async def tick() -> None:
    now = db.now()
    day = now.date().isoformat()
    for u in db.all_users():
        uid = u["user_id"]
        if uid not in config.ALLOWED_USERS:
            continue
        try:
            if u["evening_time"] and _due(now, u["evening_time"]) \
                    and db.mark_notified(uid, "evening", day):
                kb = InlineKeyboardMarkup(inline_keyboard=[[
                    InlineKeyboardButton(text="🍳 Что съесть?", callback_data="eat")]])
                await _send(uid, await service.evening_summary(uid), kb)

            wt = u["weekly_time"]
            if wt and " " in wt:
                wd, hhmm = wt.split(" ", 1)
                if wd.isdigit() and now.isoweekday() == int(wd) and _due(now, hhmm) \
                        and db.mark_notified(uid, "weekly", day):
                    await _send(uid, service.weekly_summary(uid))

            if u["meal_remind_time"] and _due(now, u["meal_remind_time"]) \
                    and not db.meals_between(uid, *service.day_bounds()) \
                    and db.mark_notified(uid, "meal", day):
                kb = InlineKeyboardMarkup(inline_keyboard=[[
                    InlineKeyboardButton(text="↻ Повторить", callback_data="repeat")]])
                await _send(uid, "🍽 Сегодня ещё ни одной записи. Что ел? Кинь фото или текст.", kb)

            if u["weight_remind_time"] and _due(now, u["weight_remind_time"]) \
                    and not db.weights(uid, service.day_bounds()[0]) \
                    and db.mark_notified(uid, "weight", day):
                await _send(uid, "⚖️ Встань на весы и пришли число, например <code>82.4</code>.")
        except Exception:
            log.exception("scheduler failed for %s", uid)


async def run() -> None:
    while True:
        try:
            await tick()
        except Exception:
            log.exception("scheduler tick failed")
        await asyncio.sleep(30)
