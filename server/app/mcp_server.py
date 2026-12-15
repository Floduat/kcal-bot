"""MCP server: lets Claude pick up food from the bot, save the estimate and read the diary.

Each user has their own URL: {PUBLIC_URL}/u/<mcp_token>/mcp
"""
import glob
import html
import json
import os
from datetime import datetime, timedelta

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.mcpserver.utilities.types import Image
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import Field

from . import analyzer, db, service

INSTRUCTIONS = """Дневник питания из Telegram-бота. Пользователь кидает боту еду (фото, текст, \
голосовые, видео), а ты считаешь калории.

Как считать еду из бота:
1. list_pending — что ждёт подсчёта.
2. get_pending(entry_id) — фото и текст по каждой записи.
3. Определи продукты, оцени вес каждого в граммах, посчитай ккал и БЖУ. Учитывай масло, соусы, \
сахар в напитках. Если пользователь назвал вес, он важнее твоей оценки.
4. save_meal(entry_id=..., ...) — бот покажет результат пользователю, а запись уйдёт в Health Connect.
Если в записи нет еды, вызови dismiss_pending.

Если пользователь прямо в чате пишет, что съел, тоже вызывай save_meal, без entry_id.\nВес: log_weight и get_weights. Дневник: get_diary.\n«Что съесть?»: get_today (там остаток КБЖУ и холодильник), предложи 2-3 варианта с граммами; съеденное сохраняй через save_meal. Если еда приготовлена из холодильника, обнови его через update_fridge(use=[...]).
Правка записи: update_meal (пересчитай items целиком, если меняется состав). Цели КБЖУ: set_goals.
Холодильник: update_fridge — add (докупил), use (потратил), remove (выкинул/кончилось), set (точное количество). set_fridge(replace=true) только если пользователь прислал полный новый список.
Названия по-русски, коротко."""


def _user(ctx: Context):
    req = ctx.request_context.request
    token = req.path_params.get("token") if req is not None else None
    u = db.user_by_token(token) if token else None
    if u is None:
        raise ToolError("unknown MCP link")
    return u


def build() -> MCPServer:
    mcp = MCPServer(name="kcal-bot", instructions=INSTRUCTIONS)

    @mcp.tool()
    def list_pending(ctx: Context) -> list[dict]:
        """Записи из Telegram, которые ждут подсчёта калорий."""
        u = _user(ctx)
        out = []
        for p in db.pending_for(u["user_id"]):
            item = {
                "entry_id": p["id"],
                "received_at": p["received_at"],
                "text": p["text"],
                "images": p["n_images"],
            }
            if p["meal_id"]:
                item["correction_of_meal_id"] = p["meal_id"]
            out.append(item)
        return out

    @mcp.tool()
    def get_pending(entry_id: int, ctx: Context) -> list:
        """Фото и текст одной записи. Если это правка, там же предыдущая оценка."""
        u = _user(ctx)
        p = db.get_pending(entry_id)
        if not p or p["user_id"] != u["user_id"]:
            raise ToolError("нет такой записи")
        info = {
            "entry_id": p["id"],
            "received_at": p["received_at"],
            "now": db.now().isoformat(),
            "text": p["text"] or "(без текста)",
        }
        if p["meal_id"]:
            m = db.get_meal(p["meal_id"])
            info["correction_of"] = {
                "title": m["title"], "meal_type": m["meal_type"],
                "items": json.loads(m["items"]),
                "note": "Пользователь поправляет эту оценку. Пересчитай всё блюдо целиком.",
            }
        out: list = [json.dumps(info, ensure_ascii=False)]
        for f in sorted(glob.glob(os.path.join(db.media_dir(p["id"]), "*"))):
            out.append(Image(path=f))
        return out

    @mcp.tool()
    async def save_meal(
        ctx: Context,
        title: str = Field(description="Короткое название приёма пищи"),
        meal_type: str = Field(description="breakfast | lunch | dinner | snack | unknown"),
        items: list[analyzer.Item] = Field(description="Продукты с весом, ккал и БЖУ"),
        entry_id: int | None = Field(None, description="id из list_pending, если есть"),
        eaten_minutes_ago: int = Field(0, description="Сколько минут назад ели, если не сейчас"),
        comment: str = Field("", description="Короткое уточнение для пользователя или пусто"),
    ) -> dict:
        """Сохранить посчитанный приём пищи. Тоталы считаются из items."""
        u = _user(ctx)
        if meal_type not in service.MEAL_NAMES:
            meal_type = "unknown"
        est = analyzer.Estimate(
            is_food=True, title=title, meal_type=meal_type, items=items,
            eaten_minutes_ago=eaten_minutes_ago, comment=comment,
        )
        meal = analyzer.Meal.from_estimate(est)
        chat_id, status_msg, meal_id, source = u["user_id"], None, None, "claude"
        if entry_id is not None:
            p = db.get_pending(entry_id)
            if not p or p["user_id"] != u["user_id"]:
                raise ToolError("нет такой записи")
            chat_id, status_msg, meal_id = p["chat_id"], p["bot_msg_id"], p["meal_id"]
            source = "mcp: " + (p["text"] or f"{p['n_images']} фото")
            if not meal_id and p["received_at"]:
                # count "minutes ago" from when the food was sent, not from now
                sent = datetime.fromisoformat(p["received_at"])
                meal.eaten_minutes_ago += int((db.now() - sent).total_seconds() // 60)
        new_id = await service.save_meal(
            u["user_id"], chat_id, meal, source, meal_id=meal_id, status_msg_id=status_msg,
        )
        if entry_id is not None:
            db.drop_pending(entry_id)
        return {"meal_id": new_id, "kcal": meal.kcal, "protein": meal.protein,
                "fat": meal.fat, "carbs": meal.carbs, "day_total": service.day_total(u["user_id"])}

    @mcp.tool()
    async def dismiss_pending(entry_id: int, reason: str, ctx: Context) -> str:
        """Убрать запись без еды. reason увидит пользователь."""
        u = _user(ctx)
        p = db.get_pending(entry_id)
        if not p or p["user_id"] != u["user_id"]:
            raise ToolError("нет такой записи")
        if service.BOT and p["bot_msg_id"]:
            try:
                await service.BOT.edit_message_text(
                    f"Не вижу тут еды. {html.escape(reason)}",
                    chat_id=p["chat_id"], message_id=p["bot_msg_id"])
            except Exception:
                pass
        db.drop_pending(entry_id)
        return "ok"

    @mcp.tool()
    def get_diary(
        ctx: Context,
        date_from: str = Field(description="YYYY-MM-DD"),
        date_to: str = Field(description="YYYY-MM-DD, включительно"),
    ) -> dict:
        """Дневник питания за период: приёмы пищи и итоги по дням."""
        u = _user(ctx)
        tz = db.now().tzinfo
        start = datetime.fromisoformat(date_from).replace(tzinfo=tz)
        end = datetime.fromisoformat(date_to).replace(tzinfo=tz) + timedelta(days=1)
        rows = db.meals_between(u["user_id"], start, end)
        days: dict[str, dict] = {}
        for r in rows:
            d = days.setdefault(r["eaten_at"][:10], {"kcal": 0, "protein": 0, "fat": 0,
                                                     "carbs": 0, "meals": []})
            for k in ("kcal", "protein", "fat", "carbs"):
                d[k] = round(d[k] + r[k], 1)
            d["meals"].append({
                "meal_id": r["id"], "time": r["eaten_at"][11:16], "title": r["title"],
                "meal_type": r["meal_type"], "kcal": r["kcal"], "protein": r["protein"],
                "fat": r["fat"], "carbs": r["carbs"], "items": json.loads(r["items"]),
            })
        goals = {k: u[f"goal_{k}"] for k in ("kcal", "protein", "fat", "carbs")}
        return {"goals": goals, "days": days}

    @mcp.tool()
    def delete_meal(meal_id: int, ctx: Context) -> str:
        """Удалить приём пищи (уйдёт и из Health Connect)."""
        u = _user(ctx)
        r = db.get_meal(meal_id)
        if not r or r["user_id"] != u["user_id"]:
            raise ToolError("нет такой записи")
        db.delete_meal(meal_id)
        return "ok"

    @mcp.tool()
    def get_today(ctx: Context) -> dict:
        """Сегодня: что съедено, цели, сколько осталось по КБЖУ, активность и холодильник.
        Используй, когда спрашивают «что мне съесть»."""
        return service.day_context(_user(ctx)["user_id"])

    @mcp.tool()
    def get_fridge(ctx: Context) -> list[dict]:
        """Что лежит в холодильнике."""
        return db.fridge(_user(ctx)["user_id"])

    @mcp.tool()
    def set_fridge(ctx: Context, items: list[analyzer.FridgeItem], replace: bool = False) -> list[dict]:
        """Добавить продукты в холодильник (или заменить весь список при replace=true).
        Единицы: г, мл или шт."""
        uid = _user(ctx)["user_id"]
        data = [i.model_dump() for i in items]
        if replace:
            db.set_fridge(uid, data)
            return data
        return service.fridge_add(uid, data)

    @mcp.tool()
    def update_fridge(
        ctx: Context,
        add: list[analyzer.FridgeItem] = Field(default_factory=list, description="Докупил: прибавить к тому, что есть"),
        use: list[analyzer.FridgeItem] = Field(default_factory=list, description="Потратил: вычесть количество"),
        remove: list[str] = Field(default_factory=list, description="Названия продуктов, которых больше нет"),
        set: list[analyzer.FridgeItem] = Field(default_factory=list, description="Точное количество: перезаписать или добавить"),
    ) -> dict:
        """Точечно поправить холодильник, не трогая остальное. Возвращает новый список и что изменилось."""
        uid = _user(ctx)["user_id"]
        changes: list[str] = []
        if add:
            service.fridge_add(uid, [i.model_dump() for i in add])
            changes += [f"+ {i.name}" for i in add]
        if use:
            changes += service.fridge_use(uid, use)
        if remove or set:
            cur = db.fridge(uid)
            gone = {service._norm(n) for n in remove}
            missing = gone - {service._norm(c["name"]) for c in cur}
            cur = [c for c in cur if service._norm(c["name"]) not in gone]
            changes += [f"- {n}" for n in remove if service._norm(n) not in missing]
            if missing:
                changes.append("не нашёл: " + ", ".join(sorted(missing)))
            for it in set:
                for c in cur:
                    if service._norm(c["name"]) == service._norm(it.name):
                        c["qty"], c["unit"] = it.qty, it.unit or c.get("unit", "")
                        break
                else:
                    cur.append(it.model_dump())
                changes.append(f"= {it.name}")
            db.set_fridge(uid, cur)
        return {"fridge": db.fridge(uid), "changes": changes}

    @mcp.tool()
    async def update_meal(
        ctx: Context,
        meal_id: int,
        items: list[analyzer.Item] | None = Field(None, description="Новый полный состав; тоталы пересчитаются"),
        title: str | None = None,
        meal_type: str | None = Field(None, description="breakfast | lunch | dinner | snack | unknown"),
        eaten_at: str | None = Field(None, description="Когда ели: ISO-время или HH:MM (тот же день)"),
    ) -> dict:
        """Поправить уже сохранённый приём пищи: состав, название, тип или время.
        Карточка в Telegram и запись в Health Connect обновятся."""
        u = _user(ctx)
        r = db.get_meal(meal_id)
        if not r or r["user_id"] != u["user_id"] or r["deleted"]:
            raise ToolError("нет такой записи")
        if meal_type is not None and meal_type not in service.MEAL_NAMES:
            raise ToolError("meal_type: breakfast | lunch | dinner | snack | unknown")
        if items is not None or title or meal_type:
            meal = service.meal_from_row(r)
            if items is not None:
                if not items:
                    raise ToolError("пустой состав; чтобы удалить, есть delete_meal")
                meal = analyzer.Meal.from_estimate(analyzer.Estimate(
                    is_food=True, title=meal.title, meal_type=meal.meal_type, items=items,
                    eaten_minutes_ago=0, comment=""))
            meal.title = title or meal.title
            meal.meal_type = meal_type or meal.meal_type
            await service.save_meal(u["user_id"], r["chat_id"], meal, "mcp: update_meal", meal_id=meal_id)
        if eaten_at:
            old = datetime.fromisoformat(r["eaten_at"])
            if len(eaten_at) <= 5 and ":" in eaten_at:
                h, m = (int(x) for x in eaten_at.split(":"))
                new = old.replace(hour=h, minute=m, second=0, microsecond=0)
            else:
                new = datetime.fromisoformat(eaten_at)
                if new.tzinfo is None:
                    new = new.replace(tzinfo=old.tzinfo)
            db.edit_meal_fields(meal_id, eaten_at=new.isoformat())
        r = db.get_meal(meal_id)
        return {"meal_id": meal_id, "title": r["title"], "meal_type": r["meal_type"],
                "eaten_at": r["eaten_at"], "kcal": r["kcal"], "protein": r["protein"],
                "fat": r["fat"], "carbs": r["carbs"], "day_total": service.day_total(u["user_id"])}

    @mcp.tool()
    def set_goals(
        ctx: Context,
        kcal: int | None = Field(None, description="Ккал в день; 0 убирает цель"),
        protein: int | None = Field(None, description="Белки, г"),
        fat: int | None = Field(None, description="Жиры, г"),
        carbs: int | None = Field(None, description="Углеводы, г"),
        adaptive: bool | None = Field(None, description="Прибавлять к цели активные ккал с телефона"),
    ) -> dict:
        """Поставить цели по КБЖУ. Не переданные поля не меняются.
        Если задан только калораж, можно разложить его на БЖУ сам и передать всё сразу."""
        u = _user(ctx)
        fields = {}
        for k, v in (("goal_kcal", kcal), ("goal_protein", protein), ("goal_fat", fat), ("goal_carbs", carbs)):
            if v is not None:
                if not 0 <= v <= (20000 if k == "goal_kcal" else 2000):
                    raise ToolError(f"{k}: странное значение")
                fields[k] = int(v)
        if adaptive is not None:
            fields["adaptive_goal"] = int(adaptive)
        if fields:
            db.set_user(u["user_id"], **fields)
        u = db.user(u["user_id"])
        return {"kcal": u["goal_kcal"], "protein": u["goal_protein"], "fat": u["goal_fat"],
                "carbs": u["goal_carbs"], "adaptive": bool(u["adaptive_goal"]),
                "effective_today": service.effective_goal(u["user_id"])}

    @mcp.tool()
    def log_weight(ctx: Context, kg: float, days_ago: int = 0) -> dict:
        """Записать вес в кг (уйдёт и в Health Connect)."""
        u = _user(ctx)
        if not 25 <= kg <= 350:
            raise ToolError("странный вес")
        wid = db.add_weight(u["user_id"], round(kg, 2), db.now() - timedelta(days=max(0, days_ago)))
        return {"weight_id": wid}

    @mcp.tool()
    def get_weights(ctx: Context, days: int = 90) -> list[dict]:
        """История веса за последние N дней."""
        u = _user(ctx)
        return [{"weight_id": r["id"], "measured_at": r["measured_at"], "kg": r["kg"]}
                for r in db.weights(u["user_id"], db.now() - timedelta(days=days))]

    return mcp


def asgi_app(mcp: MCPServer):
    # Host header is checked by Cloudflare/the reverse proxy; the secret is in the URL
    return mcp.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,
        json_response=True,
        host="0.0.0.0",
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
