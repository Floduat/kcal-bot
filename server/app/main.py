"""One process: Telegram bot (long polling), sync API for the Android bridge,
MCP server for Claude and the Telegram Web App."""
import asyncio
import json
import logging
import os
from contextlib import asynccontextmanager
from datetime import timedelta

import uvicorn
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.responses import JSONResponse
from starlette.routing import Mount

from . import bot as tg
from . import config, db, mcp_server, scheduler, service, webapp

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
log = logging.getLogger("main")

mcp = mcp_server.build()
mcp_app = mcp_server.asgi_app(mcp)


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.conn()
    bot, dp = tg.build()
    try:
        await tg.setup_menu(bot)
    except Exception:
        log.exception("could not set bot menu")
    polling = asyncio.create_task(dp.start_polling(bot, handle_signals=False))
    sched = asyncio.create_task(scheduler.run())
    async with mcp.session_manager.run():
        try:
            yield
        finally:
            await dp.stop_polling()
            polling.cancel()
            sched.cancel()
            await bot.session.close()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.include_router(webapp.router)


def sync_user(authorization: str = Header(default="")) -> int:
    token = authorization.removeprefix("Bearer ").strip()
    u = db.user_by_token(token, "sync") if token else None
    if u is None or not db.is_allowed(u["user_id"]):
        raise HTTPException(401, "bad token")
    return u["user_id"]


@app.get("/health")
def health() -> dict:
    return {"ok": True}


@app.get("/api/changes")
def changes(since: int = 0, uid: int = Depends(sync_user)) -> dict:
    """Meals changed after `since`. The phone upserts each into Health Connect
    using clientRecordId=kcal-<id> / clientRecordVersion=version, or deletes it
    when deleted=true, then stores `cursor` for the next call."""
    rows = db.changes_since(uid, since)
    out = [
        {
            "id": r["id"],
            "client_record_id": f"kcal-{r['id']}",
            "version": r["version"],
            "deleted": bool(r["deleted"]),
            "eaten_at": r["eaten_at"],
            "title": r["title"],
            "meal_type": r["meal_type"],
            "kcal": r["kcal"],
            "protein": r["protein"],
            "fat": r["fat"],
            "carbs": r["carbs"],
            "items": json.loads(r["items"]),
        }
        for r in rows
    ]
    wrows = db.weight_changes_since(uid, since)
    # A truncated list means more changes exist after its last seq: cut both lists
    # there so the cursor never skips anything.
    cut = [lst[-1]["seq"] for lst in (rows, wrows) if len(lst) == 500]
    more = bool(cut)
    if cut:
        rows = [r for r in rows if r["seq"] <= min(cut)]
        wrows = [w for w in wrows if w["seq"] <= min(cut)]
        ids = {r["id"] for r in rows}
        out = [o for o in out if o["id"] in ids]
    weights = [
        {
            "id": w["id"],
            "client_record_id": f"kcal-w-{w['id']}",
            "version": w["version"],
            "deleted": bool(w["deleted"]),
            "measured_at": w["measured_at"],
            "kg": w["kg"],
        }
        for w in wrows
    ]
    seqs = [r["seq"] for r in rows] + [w["seq"] for w in wrows]
    cursor = max(seqs) if seqs else since
    return {"cursor": cursor, "meals": out, "weights": weights, "more": more}


@app.get("/api/summary")
def summary(uid: int = Depends(sync_user)) -> dict:
    """Everything the phone app and its widgets show: today, the last 7 days, weight."""
    u = db.user(uid)
    start, end = service.day_bounds()
    rows = db.meals_between(uid, start, end)
    tot = service.day_totals(uid)
    week_start = start - timedelta(days=6)
    week = {(week_start + timedelta(days=i)).date().isoformat(): 0.0 for i in range(7)}
    for r in db.meals_between(uid, week_start, end):
        week[r["eaten_at"][:10]] = week.get(r["eaten_at"][:10], 0) + r["kcal"]
    ws = db.weights(uid, start - timedelta(days=90))
    a = db.activity(uid, start.date().isoformat())
    return {
        "date": start.date().isoformat(),
        "updated_at": db.now().isoformat(),
        "totals": {k: round(v, 1) for k, v in tot.items()},
        "goals": {"kcal": service.effective_goal(uid), "protein": u["goal_protein"],
                  "fat": u["goal_fat"], "carbs": u["goal_carbs"]},
        "meals": [{"id": r["id"], "time": r["eaten_at"][11:16], "title": r["title"],
                   "meal_type": r["meal_type"], "kcal": r["kcal"], "protein": r["protein"],
                   "fat": r["fat"], "carbs": r["carbs"]} for r in rows],
        "week": [{"date": k, "kcal": round(v)} for k, v in week.items()],
        "weights": [{"date": w["measured_at"][:10], "kg": w["kg"]} for w in ws],
        "activity": {"steps": a["steps"], "active_kcal": round(a["active_kcal"])} if a else None,
    }


class ActivityDay(BaseModel):
    day: str
    steps: int = 0
    active_kcal: float = 0
    total_kcal: float = 0


class ActivityIn(BaseModel):
    days: list[ActivityDay]


@app.post("/api/activity")
def post_activity(body: ActivityIn, uid: int = Depends(sync_user)) -> dict:
    """Steps and burned calories per day, read from Health Connect by the phone."""
    for d in body.days[-31:]:
        db.set_activity(uid, d.day[:10], max(0, d.steps), max(0.0, d.active_kcal),
                        max(0.0, d.total_kcal))
    return {"ok": True}


app.mount("/app", StaticFiles(directory=os.path.join(os.path.dirname(__file__), "static"),
                              html=True), name="app")
async def mcp_guard(scope, receive, send):
    """Reject unknown connector tokens before they reach the MCP server."""
    if scope["type"] == "http":
        token = scope.get("path_params", {}).get("token", "")
        u = db.user_by_token(token, "mcp") if token else None
        if u is None or not db.is_allowed(u["user_id"]):
            await JSONResponse({"error": "unknown token"}, status_code=401)(scope, receive, send)
            return
    await mcp_app(scope, receive, send)


app.router.routes.append(Mount("/u/{token}", app=mcp_guard))


def run() -> None:
    uvicorn.run(app, host="0.0.0.0", port=config.PORT, log_level="info", proxy_headers=True,
                forwarded_allow_ips="*")


if __name__ == "__main__":
    run()
