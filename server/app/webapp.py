"""Telegram Web App: a small diary/admin page inside the bot."""
import hashlib
import hmac
import json
import time
from datetime import datetime, timedelta
from urllib.parse import parse_qsl

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field

from . import config, db, service

router = APIRouter(prefix="/webapp")

MAX_AGE = 7 * 24 * 3600


def tg_user(x_init_data: str = Header(default="")) -> int:
    """Validate Telegram WebApp initData and return the user id."""
    pairs = dict(parse_qsl(x_init_data, keep_blank_values=True))
    their_hash = pairs.pop("hash", "")
    check = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret = hmac.new(b"WebAppData", config.BOT_TOKEN.encode(), hashlib.sha256).digest()
    ours = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    if not their_hash or not hmac.compare_digest(ours, their_hash):
        raise HTTPException(401, "bad initData")
    if time.time() - int(pairs.get("auth_date", "0")) > MAX_AGE:
        raise HTTPException(401, "initData expired")
    uid = int(json.loads(pairs.get("user", "{}")).get("id", 0))
    if uid not in config.ALLOWED_USERS:
        raise HTTPException(403, "not allowed")
    db.user(uid)
    return uid


def _meal(r) -> dict:
    return {
        "id": r["id"], "eaten_at": r["eaten_at"], "title": r["title"],
        "meal_type": r["meal_type"], "kcal": r["kcal"], "protein": r["protein"],
        "fat": r["fat"], "carbs": r["carbs"], "items": json.loads(r["items"]),
    }


@router.get("/me")
def me(uid: int = Depends(tg_user)) -> dict:
    u = db.user(uid)
    return {
        "mode": u["mode"],
        "goal_kcal": u["goal_kcal"],
        "goal_protein": u["goal_protein"],
        "goal_fat": u["goal_fat"],
        "goal_carbs": u["goal_carbs"],
        "adaptive_goal": bool(u["adaptive_goal"]),
        "evening_time": u["evening_time"],
        "weekly_time": u["weekly_time"],
        "meal_remind_time": u["meal_remind_time"],
        "weight_remind_time": u["weight_remind_time"],
        "has_api_key": config.HAS_API_KEY,
        "mcp_url": f"{config.PUBLIC_URL}/u/{u['mcp_token']}/mcp" if config.PUBLIC_URL else "",
        "pending": len(db.pending_for(uid)),
        "server_url": config.PUBLIC_URL,
        "sync_token": u["sync_token"],
    }


@router.get("/day")
def day(date: str = "", uid: int = Depends(tg_user)) -> dict:
    tz = config.TZ
    d = datetime.fromisoformat(date).replace(tzinfo=tz) if date else db.now()
    start = d.replace(hour=0, minute=0, second=0, microsecond=0)
    rows = db.meals_between(uid, start, start + timedelta(days=1))
    day_s = start.date().isoformat()
    a = db.activity(uid, day_s)
    return {
        "date": day_s,
        "meals": [_meal(r) for r in rows],
        "goal_kcal": service.effective_goal(uid, day_s),
        "activity": {"steps": a["steps"], "active_kcal": a["active_kcal"],
                     "total_kcal": a["total_kcal"]} if a else None,
    }


@router.get("/stats")
def stats(days: int = 14, uid: int = Depends(tg_user)) -> dict:
    days = max(1, min(days, 90))
    end = db.now().replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    start = end - timedelta(days=days)
    totals = {(start + timedelta(days=i)).date().isoformat(): 0.0 for i in range(days)}
    for r in db.meals_between(uid, start, end):
        totals[r["eaten_at"][:10]] = totals.get(r["eaten_at"][:10], 0) + r["kcal"]
    return {"days": [{"date": k, "kcal": round(v)} for k, v in totals.items()]}


class MealEdit(BaseModel):
    title: str | None = None
    meal_type: str | None = None
    kcal: float | None = None
    protein: float | None = None
    fat: float | None = None
    carbs: float | None = None
    eaten_at: str | None = None  # ISO with offset


def _own(meal_id: int, uid: int):
    r = db.get_meal(meal_id)
    if not r or r["deleted"] or r["user_id"] != uid:
        raise HTTPException(404, "not found")
    return r


@router.patch("/meal/{meal_id}")
def edit_meal(meal_id: int, body: MealEdit, uid: int = Depends(tg_user)) -> dict:
    _own(meal_id, uid)
    fields = body.model_dump()
    if fields.get("eaten_at"):
        fields["eaten_at"] = datetime.fromisoformat(fields["eaten_at"]).astimezone(config.TZ).isoformat()
    db.edit_meal_fields(meal_id, **fields)
    return _meal(db.get_meal(meal_id))


@router.delete("/meal/{meal_id}")
def remove_meal(meal_id: int, uid: int = Depends(tg_user)) -> dict:
    _own(meal_id, uid)
    db.delete_meal(meal_id)
    return {"ok": True}


TIME_RE = r"^(|([01]\d|2[0-3]):[0-5]\d)$"
WEEKLY_RE = r"^(|[1-7] ([01]\d|2[0-3]):[0-5]\d)$"


class Settings(BaseModel):
    adaptive_goal: bool | None = None
    evening_time: str | None = Field(None, pattern=TIME_RE)
    weekly_time: str | None = Field(None, pattern=WEEKLY_RE)
    meal_remind_time: str | None = Field(None, pattern=TIME_RE)
    weight_remind_time: str | None = Field(None, pattern=TIME_RE)
    mode: str | None = None
    goal_kcal: int | None = None
    goal_protein: int | None = None
    goal_fat: int | None = None
    goal_carbs: int | None = None


@router.post("/settings")
def settings(body: Settings, uid: int = Depends(tg_user)) -> dict:
    if body.mode is not None:
        if body.mode not in ("api", "mcp"):
            raise HTTPException(400, "bad mode")
        if body.mode == "api" and not config.HAS_API_KEY:
            raise HTTPException(400, "no API key on server")
        db.set_user(uid, mode=body.mode)
    for k, cap in (("goal_kcal", 10000), ("goal_protein", 1000), ("goal_fat", 1000),
                   ("goal_carbs", 1500)):
        v = getattr(body, k)
        if v is not None:
            db.set_user(uid, **{k: max(0, min(v, cap))})
    if body.adaptive_goal is not None:
        db.set_user(uid, adaptive_goal=int(body.adaptive_goal))
    for k in ("evening_time", "weekly_time", "meal_remind_time", "weight_remind_time"):
        v = getattr(body, k)
        if v is not None:
            db.set_user(uid, **{k: v})
    return me(uid)


@router.get("/weights")
def weights(days: int = 90, uid: int = Depends(tg_user)) -> dict:
    days = max(7, min(days, 730))
    rows = db.weights(uid, db.now() - timedelta(days=days))
    return {"weights": [{"id": r["id"], "measured_at": r["measured_at"], "kg": r["kg"]}
                        for r in rows]}


class WeightIn(BaseModel):
    kg: float
    measured_at: str | None = None


@router.post("/weights")
def add_weight(body: WeightIn, uid: int = Depends(tg_user)) -> dict:
    if not 25 <= body.kg <= 350:
        raise HTTPException(400, "weight out of range")
    at = datetime.fromisoformat(body.measured_at).astimezone(config.TZ) if body.measured_at else None
    wid = db.add_weight(uid, round(body.kg, 2), at)
    return {"id": wid}


@router.delete("/weights/{wid}")
def remove_weight(wid: int, uid: int = Depends(tg_user)) -> dict:
    r = db.get_weight(wid)
    if not r or r["deleted"] or r["user_id"] != uid:
        raise HTTPException(404, "not found")
    db.delete_weight(wid)
    return {"ok": True}


@router.get("/frequent")
def frequent(uid: int = Depends(tg_user)) -> dict:
    return {"meals": [_meal(r) for r in service.repeat_options(uid)]}


@router.post("/meal/{meal_id}/repeat")
async def repeat(meal_id: int, uid: int = Depends(tg_user)) -> dict:
    _own(meal_id, uid)
    new_id = await service.repeat_meal(uid, uid, meal_id)
    return {"id": new_id}


class FridgeItemIn(BaseModel):
    name: str
    qty: float | None = None
    unit: str = ""


class FridgeIn(BaseModel):
    items: list[FridgeItemIn]


@router.get("/fridge")
def get_fridge(uid: int = Depends(tg_user)) -> dict:
    return {"items": db.fridge(uid)}


@router.put("/fridge")
def put_fridge(body: FridgeIn, uid: int = Depends(tg_user)) -> dict:
    items = [i.model_dump() for i in body.items if i.name.strip()][:200]
    db.set_fridge(uid, items)
    return {"items": items}


class SuggestIn(BaseModel):
    wish: str = ""


@router.post("/suggest")
async def suggest(body: SuggestIn, uid: int = Depends(tg_user)) -> dict:
    if not config.HAS_API_KEY or db.user(uid)["mode"] != "api":
        raise HTTPException(400, "В MCP-режиме спроси у Claude «что мне съесть?»")
    from . import analyzer

    ideas = await analyzer.suggest(service.day_context(uid), body.wish[:300])
    return {"ideas": [i.model_dump() for i in ideas]}


class AteIn(BaseModel):
    title: str
    kcal: float
    protein: float
    fat: float
    carbs: float


@router.post("/ate")
async def ate(body: AteIn, uid: int = Depends(tg_user)) -> dict:
    from . import analyzer

    h = db.now().hour
    mt = "breakfast" if h < 11 else "lunch" if h < 16 else "dinner" if h < 22 else "snack"
    est = analyzer.Estimate(
        is_food=True, title=body.title[:200], meal_type=mt, eaten_minutes_ago=0, comment="",
        items=[analyzer.Item(name=body.title[:200], grams=0, kcal=body.kcal, protein=body.protein,
                             fat=body.fat, carbs=body.carbs)],
    )
    mid = await service.save_meal(uid, uid, analyzer.Meal.from_estimate(est), "идея: " + body.title)
    return {"id": mid}
