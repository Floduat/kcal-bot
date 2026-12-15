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


def today_str() -> str:
    return db.now().date().isoformat()


def day_totals(user_id: int, day=None) -> dict:
    rows = db.meals_between(user_id, *day_bounds(day))
    return {k: sum(r[k] for r in rows) for k in ("kcal", "protein", "fat", "carbs")}


def effective_goal(user_id: int, day: str | None = None) -> int:
    """Calorie goal, plus today's active calories when the adaptive goal is on."""
    u = db.user(user_id)
    goal = u["goal_kcal"]
    if goal and u["adaptive_goal"]:
        a = db.activity(user_id, day or today_str())
        if a:
            goal += round(a["active_kcal"])
    return goal


def total_line(user_id: int) -> str:
    u = db.user(user_id)
    tot = day_totals(user_id)
    goal = effective_goal(user_id)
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
        grams = f", {fmt(i.grams)} г" if i.grams else ""
        lines.append(f"• {html.escape(i.name)}{grams} — {fmt(i.kcal)} ккал")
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
    fridge_changes = fridge_use(user_id, meal.fridge_used) if meal.fridge_used else []
    if bot:
        text, kb = render(meal, user_id), meal_kb(new_id)
        if fridge_changes:
            text += "\n\n🧊 " + html.escape("; ".join(fridge_changes))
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


# --- fridge -------------------------------------------------------------------

def _norm(s: str) -> str:
    return s.lower().replace("ё", "е").strip()


def fridge_add(user_id: int, items: list[dict]) -> list[dict]:
    cur = db.fridge(user_id)
    for it in items:
        for c in cur:
            if _norm(c["name"]) == _norm(it["name"]) and (c.get("unit") or "") == (it.get("unit") or ""):
                if c.get("qty") is not None and it.get("qty") is not None:
                    c["qty"] = round(c["qty"] + it["qty"], 1)
                elif it.get("qty") is not None:
                    c["qty"] = it["qty"]
                break
        else:
            cur.append({"name": it["name"], "qty": it.get("qty"), "unit": it.get("unit") or ""})
    db.set_fridge(user_id, cur)
    return cur


def fridge_use(user_id: int, used: list) -> list[str]:
    """Subtract what went into a meal. Returns human lines of what changed."""
    cur = db.fridge(user_id)
    changed = []
    for u in used:
        name = u.name if hasattr(u, "name") else u["name"]
        qty = u.qty if hasattr(u, "qty") else u.get("qty")
        for c in cur:
            if _norm(c["name"]) != _norm(name):
                continue
            if c.get("qty") is not None and qty:
                c["qty"] = round(c["qty"] - qty, 1)
                changed.append(f"{c['name']}: осталось {fmt(max(c['qty'], 0))} {c.get('unit', '')}".strip())
            break
    cur = [c for c in cur if c.get("qty") is None or c["qty"] > 0]
    db.set_fridge(user_id, cur)
    return changed


def fridge_text(items: list[dict]) -> str:
    if not items:
        return "Холодильник пуст. Пришли фото холодильника или чека с подписью /fridge, " \
               "или напиши: <code>/fridge яйца 10 шт, курица 500 г, рис</code>"
    lines = []
    for it in items:
        q = f" — {fmt(it['qty'])} {it.get('unit', '')}".rstrip() if it.get("qty") is not None else ""
        lines.append(f"• {html.escape(it['name'])}{q}")
    return "🧊 <b>В холодильнике</b>\n" + "\n".join(lines)


# --- repeat -------------------------------------------------------------------

async def repeat_meal(user_id: int, chat_id: int, meal_id: int) -> int | None:
    r = db.get_meal(meal_id)
    if not r or r["user_id"] != user_id:
        return None
    meal = meal_from_row(r)
    return await save_meal(user_id, chat_id, meal, f"повтор #{meal_id}")


def repeat_options(user_id: int) -> list:
    """Yesterday's meals plus frequent ones, without duplicates by title."""
    start, _ = day_bounds()
    yesterday = db.meals_between(user_id, start - timedelta(days=1), start)
    seen, out = set(), []
    for r in list(yesterday) + list(db.frequent_meals(user_id)):
        key = _norm(r["title"])
        if key in seen:
            continue
        seen.add(key)
        out.append(r)
    return out[:10]


# --- context for Claude -------------------------------------------------------

def day_context(user_id: int) -> dict:
    u = db.user(user_id)
    tot = day_totals(user_id)
    goal = effective_goal(user_id)
    goals = {"kcal": goal, "protein": u["goal_protein"], "fat": u["goal_fat"],
             "carbs": u["goal_carbs"]}
    left = {k: round(goals[k] - tot[k]) for k in goals if goals[k]}
    rows = db.meals_between(user_id, *day_bounds())
    a = db.activity(user_id, today_str())
    return {
        "now": db.now().strftime("%Y-%m-%d %H:%M"),
        "eaten_today": [{"time": r["eaten_at"][11:16], "title": r["title"], "kcal": r["kcal"]}
                        for r in rows],
        "totals": {k: round(v) for k, v in tot.items()},
        "goals": goals,
        "left": left,
        "activity": {"steps": a["steps"], "active_kcal": round(a["active_kcal"])} if a else None,
        "fridge": db.fridge(user_id),
    }


# --- summaries ----------------------------------------------------------------

def _bar(v: float, goal: float, width: int = 10) -> str:
    if not goal:
        return ""
    filled = min(width, round(v / goal * width))
    return "▰" * filled + "▱" * (width - filled)


async def evening_summary(user_id: int) -> str:
    u = db.user(user_id)
    tot = day_totals(user_id)
    goal = effective_goal(user_id)
    lines = ["🌙 <b>Итоги дня</b>", ""]
    if goal:
        left = goal - tot["kcal"]
        lines.append(f"{_bar(tot['kcal'], goal)} {fmt(tot['kcal'])} / {goal} ккал")
        lines.append(f"Осталось {fmt(left)} ккал" if left >= 0 else f"Перебор {fmt(-left)} ккал")
    else:
        lines.append(f"Съедено {fmt(tot['kcal'])} ккал")
    for k, letter in (("protein", "Б"), ("fat", "Ж"), ("carbs", "У")):
        g = u[f"goal_{k}"]
        lines.append(f"{letter} {fmt(tot[k])}" + (f" / {g} г" if g else " г"))
    a = db.activity(user_id, today_str())
    if a:
        lines.append(f"\n👟 {a['steps']:,} шагов · 🔥 {fmt(a['active_kcal'])} ккал активности"
                     .replace(",", " "))
        if a["total_kcal"]:
            bal = tot["kcal"] - a["total_kcal"]
            lines.append(f"Баланс за день: {'+' if bal >= 0 else '−'}{fmt(abs(bal))} ккал")
    if config.HAS_API_KEY and u["mode"] == "api" and tot["kcal"]:
        try:
            lines += ["", "💬 " + html.escape(await analyzer.evening_note(day_context(user_id)))]
        except Exception:
            log.exception("evening note failed")
    return "\n".join(lines)


def weekly_summary(user_id: int) -> str:
    u = db.user(user_id)
    end = day_bounds()[1]
    start = end - timedelta(days=7)
    rows = db.meals_between(user_id, start, end)
    per_day: dict[str, dict] = {}
    for r in rows:
        d = per_day.setdefault(r["eaten_at"][:10], {"kcal": 0, "protein": 0, "fat": 0, "carbs": 0})
        for k in d:
            d[k] += r[k]
    lines = ["📊 <b>Неделя</b>", ""]
    if not per_day:
        return "📊 За неделю ни одной записи."
    n = len(per_day)
    avg = {k: sum(d[k] for d in per_day.values()) / n for k in ("kcal", "protein", "fat", "carbs")}
    lines.append(f"В среднем {fmt(avg['kcal'])} ккал в день (дней с записями: {n} из 7)")
    lines.append(f"Б {fmt(avg['protein'])} · Ж {fmt(avg['fat'])} · У {fmt(avg['carbs'])}")
    if u["goal_kcal"]:
        ok = sum(1 for d in per_day if per_day[d]["kcal"] <= effective_goal(user_id, d) * 1.05)
        lines.append(f"В цель уложился {ok} из {n} дней")
    w = db.weights(user_id, start - timedelta(days=7))
    before = [x for x in w if x["measured_at"] < start.isoformat()]
    if w:
        last = w[-1]["kg"]
        line = f"\n⚖️ {last:.1f} кг"
        if before:
            diff = last - before[-1]["kg"]
            line += f" ({'+' if diff >= 0 else '−'}{abs(diff):.1f} за неделю)"
        lines.append(line)
    act = db.activity_range(user_id, start.date().isoformat(), end.date().isoformat())
    if act:
        steps = sum(a["steps"] for a in act) / len(act)
        lines.append(f"👟 В среднем {fmt(steps)} шагов в день")
    top = sorted(rows, key=lambda r: -r["kcal"])[:3]
    if top:
        lines += ["", "Самое калорийное:"] + [
            f"• {html.escape(r['title'])} — {fmt(r['kcal'])} ккал" for r in top]
    return "\n".join(lines)
