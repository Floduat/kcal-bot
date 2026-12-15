"""SQLite storage for meals.

Every change bumps a global `seq`, so the phone can ask "what changed since N"
and upsert/delete records in Health Connect by clientRecordId.
"""
import json
import secrets
import os
import sqlite3
import threading
from datetime import datetime, timedelta, timezone

from . import config

_lock = threading.Lock()
_conn: sqlite3.Connection | None = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS meals (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL,
    chat_id     INTEGER NOT NULL,
    bot_msg_id  INTEGER,
    eaten_at    TEXT NOT NULL,           -- ISO8601 with offset
    title       TEXT NOT NULL,
    meal_type   TEXT NOT NULL,
    kcal        REAL NOT NULL,
    protein     REAL NOT NULL,
    fat         REAL NOT NULL,
    carbs       REAL NOT NULL,
    items       TEXT NOT NULL,           -- JSON list
    source      TEXT NOT NULL,           -- what the user sent, as text for re-analysis
    version     INTEGER NOT NULL DEFAULT 1,
    deleted     INTEGER NOT NULL DEFAULT 0,
    seq         INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS meals_seq ON meals(seq);
CREATE INDEX IF NOT EXISTS meals_msg ON meals(chat_id, bot_msg_id);
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS users (
    user_id     INTEGER PRIMARY KEY,
    mode        TEXT NOT NULL,           -- 'api' or 'mcp'
    goal_kcal   INTEGER NOT NULL DEFAULT 0,
    mcp_token   TEXT NOT NULL UNIQUE,
    sync_token  TEXT NOT NULL UNIQUE     -- for the Android bridge
);
CREATE TABLE IF NOT EXISTS weights (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL,
    measured_at TEXT NOT NULL,           -- ISO8601 with offset
    kg          REAL NOT NULL,
    bot_msg_id  INTEGER,
    version     INTEGER NOT NULL DEFAULT 1,
    deleted     INTEGER NOT NULL DEFAULT 0,
    seq         INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS weights_seq ON weights(seq);
-- Daily activity read from Health Connect by the phone
CREATE TABLE IF NOT EXISTS activity (
    user_id     INTEGER NOT NULL,
    day         TEXT NOT NULL,           -- YYYY-MM-DD
    steps       INTEGER NOT NULL DEFAULT 0,
    active_kcal REAL NOT NULL DEFAULT 0,
    total_kcal  REAL NOT NULL DEFAULT 0,
    updated_at  TEXT NOT NULL,
    PRIMARY KEY (user_id, day)
);
CREATE TABLE IF NOT EXISTS fridge (
    user_id     INTEGER PRIMARY KEY,
    items       TEXT NOT NULL,           -- JSON list of {"name", "amount"}
    updated_at  TEXT NOT NULL
);
-- One row per sent notification so the scheduler doesn't repeat itself
-- Users let in from the bot with /allow (on top of ALLOWED_USERS from env)
CREATE TABLE IF NOT EXISTS allowed (
    user_id     INTEGER PRIMARY KEY,
    added_at    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS notified (
    user_id     INTEGER NOT NULL,
    kind        TEXT NOT NULL,
    day         TEXT NOT NULL,
    PRIMARY KEY (user_id, kind, day)
);
-- Food waiting for Claude in MCP mode
CREATE TABLE IF NOT EXISTS pending (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL,
    chat_id     INTEGER NOT NULL,
    bot_msg_id  INTEGER,
    received_at TEXT NOT NULL,
    text        TEXT NOT NULL,
    n_images    INTEGER NOT NULL,
    meal_id     INTEGER                  -- set when this is a correction of a meal
);
"""


# Columns added after the first release; created by migration on start.
USER_EXTRA = {
    "goal_protein": "INTEGER NOT NULL DEFAULT 0",
    "goal_fat": "INTEGER NOT NULL DEFAULT 0",
    "goal_carbs": "INTEGER NOT NULL DEFAULT 0",
    "adaptive_goal": "INTEGER NOT NULL DEFAULT 0",   # add active kcal to the goal
    "evening_time": "TEXT NOT NULL DEFAULT ''",       # HH:MM, '' = off
    "weekly_time": "TEXT NOT NULL DEFAULT ''",        # 'D HH:MM', D: 1=Mon..7=Sun
    "meal_remind_time": "TEXT NOT NULL DEFAULT ''",   # nag if nothing eaten by then
    "weight_remind_time": "TEXT NOT NULL DEFAULT ''", # ask for weight if none today
}


def conn() -> sqlite3.Connection:
    global _conn
    if _conn is None:
        os.makedirs(config.DATA_DIR, exist_ok=True)
        _conn = sqlite3.connect(
            os.path.join(config.DATA_DIR, "kcal.db"), check_same_thread=False
        )
        _conn.row_factory = sqlite3.Row
        _conn.executescript(SCHEMA)
        cols = {r["name"] for r in _conn.execute("PRAGMA table_info(users)")}
        for col, decl in USER_EXTRA.items():
            if col not in cols:
                _conn.execute(f"ALTER TABLE users ADD COLUMN {col} {decl}")
    return _conn


def _next_seq(c: sqlite3.Connection) -> int:
    row = c.execute("SELECT v FROM meta WHERE k='seq'").fetchone()
    seq = (int(row["v"]) if row else 0) + 1
    c.execute("INSERT OR REPLACE INTO meta(k, v) VALUES('seq', ?)", (str(seq),))
    return seq


def add_meal(user_id: int, chat_id: int, eaten_at: datetime, meal, source: str) -> int:
    with _lock, conn() as c:
        cur = c.execute(
            """INSERT INTO meals(user_id, chat_id, eaten_at, title, meal_type, kcal,
               protein, fat, carbs, items, source, seq)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                user_id, chat_id, eaten_at.isoformat(), meal.title, meal.meal_type,
                meal.kcal, meal.protein, meal.fat, meal.carbs,
                json.dumps([i.model_dump() for i in meal.items], ensure_ascii=False),
                source, _next_seq(c),
            ),
        )
        return cur.lastrowid


def set_bot_msg(meal_id: int, msg_id: int) -> None:
    with _lock, conn() as c:
        c.execute("UPDATE meals SET bot_msg_id=? WHERE id=?", (msg_id, meal_id))


def update_meal(meal_id: int, meal, source: str) -> None:
    with _lock, conn() as c:
        c.execute(
            """UPDATE meals SET title=?, meal_type=?, kcal=?, protein=?, fat=?, carbs=?,
               items=?, source=?, version=version+1, seq=? WHERE id=?""",
            (
                meal.title, meal.meal_type, meal.kcal, meal.protein, meal.fat, meal.carbs,
                json.dumps([i.model_dump() for i in meal.items], ensure_ascii=False),
                source, _next_seq(c), meal_id,
            ),
        )


def delete_meal(meal_id: int) -> None:
    with _lock, conn() as c:
        c.execute(
            "UPDATE meals SET deleted=1, version=version+1, seq=? WHERE id=?",
            (_next_seq(c), meal_id),
        )


def get_meal(meal_id: int) -> sqlite3.Row | None:
    return conn().execute("SELECT * FROM meals WHERE id=?", (meal_id,)).fetchone()


def meal_by_bot_msg(chat_id: int, msg_id: int) -> sqlite3.Row | None:
    return conn().execute(
        "SELECT * FROM meals WHERE chat_id=? AND bot_msg_id=? AND deleted=0",
        (chat_id, msg_id),
    ).fetchone()


def meals_between(user_id: int, start: datetime, end: datetime) -> list[sqlite3.Row]:
    # eaten_at is stored in the bot's TZ, so string compare works within one TZ
    return conn().execute(
        """SELECT * FROM meals WHERE user_id=? AND deleted=0
           AND eaten_at >= ? AND eaten_at < ? ORDER BY eaten_at""",
        (user_id, start.isoformat(), end.isoformat()),
    ).fetchall()


def changes_since(user_id: int, seq: int, limit: int = 500) -> list[sqlite3.Row]:
    return conn().execute(
        "SELECT * FROM meals WHERE user_id=? AND seq > ? ORDER BY seq LIMIT ?",
        (user_id, seq, limit),
    ).fetchall()


def now() -> datetime:
    return datetime.now(timezone.utc).astimezone(config.TZ)


# --- users -----------------------------------------------------------------

def user(user_id: int) -> sqlite3.Row:
    row = conn().execute("SELECT * FROM users WHERE user_id=?", (user_id,)).fetchone()
    if row:
        return row
    mode = "api" if config.HAS_API_KEY else "mcp"
    with _lock, conn() as c:
        c.execute(
            "INSERT OR IGNORE INTO users(user_id, mode, mcp_token, sync_token) VALUES(?,?,?,?)",
            (user_id, mode, secrets.token_urlsafe(24), secrets.token_urlsafe(24)),
        )
    return conn().execute("SELECT * FROM users WHERE user_id=?", (user_id,)).fetchone()


def user_by_token(token: str, kind: str = "mcp") -> sqlite3.Row | None:
    col = "mcp_token" if kind == "mcp" else "sync_token"
    return conn().execute(f"SELECT * FROM users WHERE {col}=?", (token,)).fetchone()


def set_user(user_id: int, **fields) -> None:
    allowed = {"mode", "goal_kcal", "mcp_token", "sync_token", *USER_EXTRA}
    sets = {k: v for k, v in fields.items() if k in allowed}
    if not sets:
        return
    with _lock, conn() as c:
        c.execute(
            f"UPDATE users SET {', '.join(f'{k}=?' for k in sets)} WHERE user_id=?",
            (*sets.values(), user_id),
        )


# --- pending (MCP mode) -------------------------------------------------------

def media_dir(pending_id: int) -> str:
    return os.path.join(config.DATA_DIR, "media", str(pending_id))


def add_pending(user_id: int, chat_id: int, text: str, images: list[tuple[bytes, str]],
                meal_id: int | None) -> int:
    with _lock, conn() as c:
        cur = c.execute(
            """INSERT INTO pending(user_id, chat_id, received_at, text, n_images, meal_id)
               VALUES(?,?,?,?,?,?)""",
            (user_id, chat_id, now().isoformat(), text, len(images), meal_id),
        )
        pid = cur.lastrowid
    d = media_dir(pid)
    os.makedirs(d, exist_ok=True)
    for n, (data, mt) in enumerate(images):
        ext = mt.split("/")[-1].replace("jpeg", "jpg")
        with open(os.path.join(d, f"{n:02d}.{ext}"), "wb") as f:
            f.write(data)
    return pid


def set_pending_msg(pid: int, msg_id: int) -> None:
    with _lock, conn() as c:
        c.execute("UPDATE pending SET bot_msg_id=? WHERE id=?", (msg_id, pid))


def pending_for(user_id: int) -> list[sqlite3.Row]:
    return conn().execute(
        "SELECT * FROM pending WHERE user_id=? ORDER BY id", (user_id,)
    ).fetchall()


def get_pending(pid: int) -> sqlite3.Row | None:
    return conn().execute("SELECT * FROM pending WHERE id=?", (pid,)).fetchone()


def drop_pending(pid: int) -> None:
    import shutil

    with _lock, conn() as c:
        c.execute("DELETE FROM pending WHERE id=?", (pid,))
    shutil.rmtree(media_dir(pid), ignore_errors=True)


def edit_meal_fields(meal_id: int, **fields) -> None:
    allowed = {"title", "meal_type", "kcal", "protein", "fat", "carbs", "eaten_at"}
    sets = {k: v for k, v in fields.items() if k in allowed and v is not None}
    if not sets:
        return
    with _lock, conn() as c:
        c.execute(
            f"UPDATE meals SET {', '.join(f'{k}=?' for k in sets)}, version=version+1, seq=? "
            "WHERE id=?",
            (*sets.values(), _next_seq(c), meal_id),
        )


# --- weight -------------------------------------------------------------------

def add_weight(user_id: int, kg: float, at: datetime | None = None) -> int:
    with _lock, conn() as c:
        cur = c.execute(
            "INSERT INTO weights(user_id, measured_at, kg, seq) VALUES(?,?,?,?)",
            (user_id, (at or now()).isoformat(), kg, _next_seq(c)),
        )
        return cur.lastrowid


def set_weight_msg(wid: int, msg_id: int) -> None:
    with _lock, conn() as c:
        c.execute("UPDATE weights SET bot_msg_id=? WHERE id=?", (msg_id, wid))


def get_weight(wid: int) -> sqlite3.Row | None:
    return conn().execute("SELECT * FROM weights WHERE id=?", (wid,)).fetchone()


def delete_weight(wid: int) -> None:
    with _lock, conn() as c:
        c.execute(
            "UPDATE weights SET deleted=1, version=version+1, seq=? WHERE id=?",
            (_next_seq(c), wid),
        )


def weights(user_id: int, since: datetime | None = None) -> list[sqlite3.Row]:
    q = "SELECT * FROM weights WHERE user_id=? AND deleted=0"
    args: list = [user_id]
    if since:
        q += " AND measured_at >= ?"
        args.append(since.isoformat())
    return conn().execute(q + " ORDER BY measured_at", args).fetchall()


def weight_changes_since(user_id: int, seq: int, limit: int = 500) -> list[sqlite3.Row]:
    return conn().execute(
        "SELECT * FROM weights WHERE user_id=? AND seq > ? ORDER BY seq LIMIT ?",
        (user_id, seq, limit),
    ).fetchall()


def is_allowed(user_id: int) -> bool:
    from . import config
    if user_id in config.ALLOWED_USERS:
        return True
    return conn().execute("SELECT 1 FROM allowed WHERE user_id=?", (user_id,)).fetchone() is not None


def allow(user_id: int) -> None:
    with _lock, conn() as c:
        c.execute("INSERT OR IGNORE INTO allowed(user_id, added_at) VALUES(?,?)",
                  (user_id, now().isoformat()))


def deny(user_id: int) -> bool:
    with _lock, conn() as c:
        return c.execute("DELETE FROM allowed WHERE user_id=?", (user_id,)).rowcount > 0


def allowed_extra() -> list[int]:
    return [r["user_id"] for r in conn().execute("SELECT user_id FROM allowed ORDER BY added_at")]


def all_users() -> list[sqlite3.Row]:
    return conn().execute("SELECT * FROM users").fetchall()


# --- activity -----------------------------------------------------------------

def set_activity(user_id: int, day: str, steps: int, active_kcal: float, total_kcal: float) -> None:
    with _lock, conn() as c:
        c.execute(
            """INSERT INTO activity(user_id, day, steps, active_kcal, total_kcal, updated_at)
               VALUES(?,?,?,?,?,?)
               ON CONFLICT(user_id, day) DO UPDATE SET steps=excluded.steps,
               active_kcal=excluded.active_kcal, total_kcal=excluded.total_kcal,
               updated_at=excluded.updated_at""",
            (user_id, day, steps, active_kcal, total_kcal, now().isoformat()),
        )


def activity(user_id: int, day: str) -> sqlite3.Row | None:
    return conn().execute(
        "SELECT * FROM activity WHERE user_id=? AND day=?", (user_id, day)
    ).fetchone()


def activity_range(user_id: int, start: str, end: str) -> list[sqlite3.Row]:
    return conn().execute(
        "SELECT * FROM activity WHERE user_id=? AND day>=? AND day<? ORDER BY day",
        (user_id, start, end),
    ).fetchall()


# --- fridge -------------------------------------------------------------------

def fridge(user_id: int) -> list[dict]:
    row = conn().execute("SELECT items FROM fridge WHERE user_id=?", (user_id,)).fetchone()
    return json.loads(row["items"]) if row else []


def set_fridge(user_id: int, items: list[dict]) -> None:
    with _lock, conn() as c:
        c.execute(
            "INSERT OR REPLACE INTO fridge(user_id, items, updated_at) VALUES(?,?,?)",
            (user_id, json.dumps(items, ensure_ascii=False), now().isoformat()),
        )


# --- notifications ------------------------------------------------------------

def mark_notified(user_id: int, kind: str, day: str) -> bool:
    """Returns True if this is the first time (and records it)."""
    with _lock, conn() as c:
        cur = c.execute(
            "INSERT OR IGNORE INTO notified(user_id, kind, day) VALUES(?,?,?)",
            (user_id, kind, day),
        )
        return cur.rowcount == 1


# --- frequent meals -----------------------------------------------------------

def frequent_meals(user_id: int, days: int = 30, limit: int = 8) -> list[sqlite3.Row]:
    """Most often eaten titles, newest row of each."""
    since = (now() - timedelta(days=days)).isoformat()
    return conn().execute(
        """SELECT m.* FROM meals m JOIN (
               SELECT title, COUNT(*) n, MAX(id) last_id FROM meals
               WHERE user_id=? AND deleted=0 AND eaten_at>=? GROUP BY lower(title)
               HAVING n >= 2 ORDER BY n DESC, last_id DESC LIMIT ?
           ) f ON m.id = f.last_id ORDER BY f.n DESC""",
        (user_id, since, limit),
    ).fetchall()
