import asyncio
import html
import json
import logging
import os
import re
import tempfile

from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    MenuButtonWebApp,
    Message,
    WebAppInfo,
)

from . import analyzer, barcode, config, db, media, service
from .service import fmt

log = logging.getLogger("bot")
router = Router()
router.message.filter(F.from_user.id.func(db.is_allowed))
router.callback_query.filter(F.from_user.id.func(db.is_allowed))

# Albums arrive as separate messages sharing media_group_id: collect them briefly.
_albums: dict[str, list[Message]] = {}

IMAGE_TYPES = ("image/jpeg", "image/png", "image/gif", "image/webp")


async def _download(bot: Bot, file_id: str, suffix: str) -> str:
    fd, path = tempfile.mkstemp(suffix=suffix)
    os.close(fd)
    await bot.download(file_id, destination=path)
    return path


async def _read(bot: Bot, file_id: str, suffix: str) -> bytes:
    path = await _download(bot, file_id, suffix)
    try:
        with open(path, "rb") as f:
            return f.read()
    finally:
        os.remove(path)


async def collect(bot: Bot, messages: list[Message]):
    """Turn Telegram messages into (images, text, source description).

    images: list of (bytes, media_type). Voice and video audio are transcribed.
    """
    images: list[tuple[bytes, str]] = []
    texts: list[str] = []
    kinds: list[str] = []
    for m in messages:
        if m.photo:
            images.append((await _read(bot, m.photo[-1].file_id, ".jpg"), "image/jpeg"))
            kinds.append("фото")
        elif m.document and (m.document.mime_type or "") in IMAGE_TYPES:
            images.append((await _read(bot, m.document.file_id, ".img"), m.document.mime_type))
            kinds.append("фото")
        elif m.voice or m.audio:
            path = await _download(bot, (m.voice or m.audio).file_id, ".ogg")
            try:
                said = await media.transcribe(path)
            finally:
                os.remove(path)
            if said:
                texts.append(f"Голосовое (расшифровка): {said}")
            else:
                log.warning("empty transcript for voice message")
                texts.append("Голосовое не удалось расшифровать.")
            kinds.append("голосовое")
        elif m.video or m.video_note or m.animation:
            path = await _download(bot, (m.video or m.video_note or m.animation).file_id, ".mp4")
            try:
                frames, said = await media.video(path)
            finally:
                os.remove(path)
            images += [(fr, "image/jpeg") for fr in frames]
            if said:
                texts.append(f"Звук из видео (расшифровка): {said}")
            kinds.append("видео")
        else:
            kinds.append("текст")
        caption = m.text or m.caption
        if caption:
            texts.append(f"Пользователь пишет: {caption}")
    text = "\n".join(texts)
    source = ", ".join(dict.fromkeys(kinds)) + (": " + text.replace("\n", " | ") if text else "")
    return images, text, source[:2000]


FRIDGE_RE = re.compile(r"^/fridge|холодос|холодильник|холодос|^чек\b|покупки", re.IGNORECASE)
EAT_RE = re.compile(r"^\s*(/eat\b|что\s+(бы\s+)?(мне\s+)?(съесть|поесть|пожрать|приготовить))",
                    re.IGNORECASE)


async def handle(bot: Bot, messages: list[Message]) -> None:
    first = messages[0]
    user_id = first.from_user.id
    caption = first.caption or ""
    if any(m.photo or m.document for m in messages) and FRIDGE_RE.search(caption):
        await fridge_photo(bot, messages)
        return
    u = db.user(user_id)
    reply_to = first.reply_to_message
    prev = None
    if reply_to and reply_to.from_user and reply_to.from_user.id == bot.id:
        prev = db.meal_by_bot_msg(first.chat.id, reply_to.message_id)

    await bot.send_chat_action(first.chat.id, "typing")
    status = await first.reply("Секунду…")
    try:
        images, text, source = await collect(bot, messages)
    except Exception:
        log.exception("collect failed")
        await status.edit_text("Не смог прочитать файл, попробуй ещё раз.")
        return
    if not images and not text:
        await status.edit_text("Не понял, что это. Кинь фото, текст, голосовое или видео.")
        return
    if images:
        codes = await barcode.describe([data for data, _ in images])
        if codes:
            text = (text + "\n" + codes).strip()
            source += " | штрихкод"

    if u["mode"] == "mcp" or not config.HAS_API_KEY:
        pid = db.add_pending(user_id, first.chat.id, text, images, prev["id"] if prev else None)
        db.set_pending_msg(pid, status.message_id)
        n = len(db.pending_for(user_id))
        await status.edit_text(
            f"🕐 Записал, жду подсчёта в Claude (в очереди: {n}).\n"
            "<i>Скажи Claude «посчитай еду из бота».</i>"
        )
        return

    await status.edit_text("Считаю…")
    parts = [analyzer.image_part(data, mt) for data, mt in images]
    if text:
        parts.append({"type": "text", "text": text})
    previous = None
    if prev:
        previous = json.dumps(
            {"title": prev["title"], "meal_type": prev["meal_type"],
             "items": json.loads(prev["items"])},
            ensure_ascii=False,
        )
    try:
        meal = await analyzer.estimate(parts, db.now(), previous,
                                       fridge=db.fridge(user_id) or None)
    except analyzer.NotFood as e:
        await status.edit_text("Не вижу тут еды." + (f" {html.escape(str(e))}" if str(e) else ""))
        return
    except Exception:
        log.exception("analysis failed")
        await status.edit_text("Что-то сломалось при подсчёте, попробуй ещё раз.")
        return

    await service.save_meal(
        user_id, first.chat.id, meal, source,
        meal_id=prev["id"] if prev else None, status_msg_id=status.message_id,
    )


@router.message(CommandStart())
async def start(m: Message) -> None:
    db.user(m.from_user.id)
    await m.answer(
        "Кидай что съел: фото, текст, голосовое, видео или кружок. Посчитаю калории и БЖУ, "
        "а приложение-мост отправит их в Health Connect.\n\n"
        "Ответь на мой расчёт, чтобы поправить (\"там 300 г, а не 200\").\n\n"
        "Вес записывается просто числом: <code>82.4</code>.\n\n"
        "/today — что съедено сегодня\n"
        "/repeat — повторить вчерашнее или частое\n"
        "/eat — что съесть, чтобы попасть в норму\n"
        "/fridge — холодильник (можно фото с подписью «холодос»)\n"
        "/mode — кто считает: бот через API или Claude через MCP\n"
        "/mcp — ссылка для подключения к Claude\n"
        "/phone — настройки для приложения на телефоне\n"
        "/apk — скачать приложение для телефона"
    )


@router.message(Command("today"))
async def today(m: Message) -> None:
    rows = db.meals_between(m.from_user.id, *service.day_bounds())
    if not rows:
        await m.answer("Сегодня пока ничего.")
        return
    lines = [f"{r['eaten_at'][11:16]} {html.escape(r['title'])} — {fmt(r['kcal'])} ккал"
             for r in rows]
    lines += ["", service.total_line(m.from_user.id)]
    await m.answer("\n".join(lines))


def _mode_kb(mode: str) -> InlineKeyboardMarkup:
    def b(code: str, label: str) -> InlineKeyboardButton:
        return InlineKeyboardButton(text=("✅ " if code == mode else "") + label,
                                    callback_data=f"mode:{code}")
    return InlineKeyboardMarkup(inline_keyboard=[[b("api", "Бот сам (API)"), b("mcp", "Claude по MCP")]])


@router.message(Command("mode"))
async def mode(m: Message) -> None:
    u = db.user(m.from_user.id)
    note = "" if config.HAS_API_KEY else "\n\nНа сервере не задан ANTHROPIC_API_KEY, работает только MCP."
    await m.answer("Кто считает калории?" + note, reply_markup=_mode_kb(u["mode"]))


@router.callback_query(F.data.startswith("mode:"))
async def set_mode(cb: CallbackQuery) -> None:
    new = cb.data.split(":", 1)[1]
    if new == "api" and not config.HAS_API_KEY:
        await cb.answer("На сервере нет API-ключа", show_alert=True)
        return
    db.set_user(cb.from_user.id, mode=new)
    await cb.message.edit_reply_markup(reply_markup=_mode_kb(new))
    await cb.answer("Готово")


@router.message(Command("mcp"))
async def mcp_link(m: Message) -> None:
    u = db.user(m.from_user.id)
    if not config.PUBLIC_URL:
        await m.answer("На сервере не задан PUBLIC_URL.")
        return
    url = f"{config.PUBLIC_URL}/u/{u['mcp_token']}/mcp"
    await m.answer(
        "Добавь в Claude свой коннектор (Settings → Connectors → Add custom connector) "
        f"с этим адресом:\n\n<code>{url}</code>\n\n"
        "Ссылка секретная: кто её знает, тот видит твой дневник. /mcp_reset — выдать новую."
    )


@router.message(Command("mcp_reset"))
async def mcp_reset(m: Message) -> None:
    import secrets

    db.user(m.from_user.id)
    db.set_user(m.from_user.id, mcp_token=secrets.token_urlsafe(24))
    await mcp_link(m)


@router.message(Command("phone_reset"))
async def phone_reset(m: Message) -> None:
    import secrets

    db.user(m.from_user.id)
    db.set_user(m.from_user.id, sync_token=secrets.token_urlsafe(24))
    await m.answer("Старый токен телефона больше не работает. Новый ниже, впиши его в приложение.")
    await phone(m)


@router.message(Command("phone"))
async def phone(m: Message) -> None:
    u = db.user(m.from_user.id)
    await m.answer(
        "Настройки для приложения kcal bridge на телефоне:\n\n"
        f"Сервер: <code>{config.PUBLIC_URL or '(PUBLIC_URL не задан)'}</code>\n"
        f"Токен: <code>{u['sync_token']}</code>\n\n"
        "Самого приложения нет? Жми /apk\n"
        "Токен утёк? /phone_reset выдаст новый"
    )


_APK_CACHE_FILE = os.path.join(config.DATA_DIR, "apk_cache.json")


def _apk_cache() -> dict:
    """Release tag -> Telegram file_id, kept in DATA_DIR so restarts don't re-upload."""
    try:
        with open(_APK_CACHE_FILE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


async def _latest_apk() -> tuple[str, str, str]:
    """Return (tag, asset name, download url) of the newest APK release."""
    import aiohttp
    url = f"https://api.github.com/repos/{config.APK_REPO}/releases/latest"
    async with aiohttp.ClientSession(headers={"User-Agent": "kcal-bot"}) as s:
        async with s.get(url, timeout=aiohttp.ClientTimeout(total=15)) as r:
            r.raise_for_status()
            rel = await r.json()
    for a in rel.get("assets", []):
        if a["name"].endswith(".apk"):
            return rel["tag_name"], a["name"], a["browser_download_url"]
    raise LookupError("no apk in latest release")


@router.message(Command("apk"))
async def apk(m: Message) -> None:
    import aiohttp
    try:
        tag, name, url = await _latest_apk()
    except Exception:
        log.exception("apk lookup failed")
        await m.answer("Не смог найти APK в релизах на GitHub, попробуй позже.")
        return
    caption = f"kcal bridge, сборка {tag}. После установки открой /phone."
    cache = _apk_cache()
    if tag in cache:
        try:
            await m.answer_document(cache[tag], caption=caption)
            return
        except Exception:
            log.warning("cached apk file_id failed, re-uploading")
    await m.bot.send_chat_action(m.chat.id, "upload_document")
    try:
        async with aiohttp.ClientSession(headers={"User-Agent": "kcal-bot"}) as s:
            async with s.get(url, timeout=aiohttp.ClientTimeout(total=120)) as r:
                r.raise_for_status()
                data = await r.read()
    except Exception:
        log.exception("apk download failed")
        await m.answer(f"Не смог скачать APK, вот прямая ссылка:\n{url}")
        return
    sent = await m.answer_document(BufferedInputFile(data, filename=name), caption=caption)
    with open(_APK_CACHE_FILE, "w") as f:
        json.dump({tag: sent.document.file_id}, f)  # only the newest build


# --- repeat -------------------------------------------------------------------

def _repeat_kb(user_id: int) -> InlineKeyboardMarkup | None:
    opts = service.repeat_options(user_id)
    if not opts:
        return None
    rows = [[InlineKeyboardButton(text=f"{r['title']} · {fmt(r['kcal'])}",
                                  callback_data=f"rep:{r['id']}")] for r in opts]
    return InlineKeyboardMarkup(inline_keyboard=rows)


@router.message(Command("repeat"))
async def repeat_cmd(m: Message) -> None:
    kb = _repeat_kb(m.from_user.id)
    if not kb:
        await m.answer("Пока нечего повторять: нужны записи за вчера или блюда, которые ты ел хотя бы дважды.")
        return
    await m.answer("Что записать ещё раз? Вчерашнее и частое:", reply_markup=kb)


@router.callback_query(F.data == "repeat")
async def repeat_menu_cb(cb: CallbackQuery) -> None:
    await cb.answer()
    kb = _repeat_kb(cb.from_user.id)
    await cb.message.answer("Что записать ещё раз?" if kb else "Пока нечего повторять.", reply_markup=kb)


@router.callback_query(F.data.startswith("rep:"))
async def repeat_cb(cb: CallbackQuery) -> None:
    mid = await service.repeat_meal(cb.from_user.id, cb.message.chat.id, int(cb.data[4:]))
    await cb.answer("Записал" if mid else "Не нашёл")


# --- fridge -------------------------------------------------------------------

UNITS = {"г": ("г", 1), "гр": ("г", 1), "кг": ("г", 1000), "мл": ("мл", 1), "л": ("мл", 1000),
         "шт": ("шт", 1)}
ITEM_RE = re.compile(r"^(.*?)\s*(\d+(?:[.,]\d+)?)\s*(г|гр|кг|мл|л|шт)?\.?$", re.IGNORECASE)


def parse_items(text: str) -> list[dict]:
    out = []
    for part in re.split(r"[,;\n]+", text):
        part = part.strip(" .-•")
        if not part:
            continue
        m = ITEM_RE.match(part)
        if m and m.group(1):
            unit, mul = UNITS.get((m.group(3) or "шт").lower(), ("шт", 1))
            out.append({"name": m.group(1).strip(), "qty": float(m.group(2).replace(",", ".")) * mul,
                        "unit": unit})
        else:
            out.append({"name": part, "qty": None, "unit": ""})
    return out


def _fridge_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🍳 Что съесть?", callback_data="eat"),
        InlineKeyboardButton(text="🧹 Очистить", callback_data="fridge:clear"),
    ]])


@router.message(Command("fridge"))
async def fridge_cmd(m: Message) -> None:
    rest = (m.text or "").split(maxsplit=1)
    if len(rest) > 1:
        service.fridge_add(m.from_user.id, parse_items(rest[1]))
    await m.answer(service.fridge_text(db.fridge(m.from_user.id)), reply_markup=_fridge_kb())


async def fridge_photo(bot: Bot, messages: list[Message]) -> None:
    first = messages[0]
    if not config.HAS_API_KEY or db.user(first.from_user.id)["mode"] != "api":
        await first.reply("Фото холодильника разбирает только режим API. В MCP-режиме скажи Claude "
                          "«вот что у меня в холодильнике» — он сохранит через set_fridge.")
        return
    status = await first.reply("Смотрю, что там…")
    images, _, _ = await collect(bot, messages)
    try:
        items = await analyzer.read_fridge([analyzer.image_part(d, mt) for d, mt in images])
    except Exception:
        log.exception("fridge photo failed")
        await status.edit_text("Не получилось разобрать фото.")
        return
    service.fridge_add(first.from_user.id, [i.model_dump() for i in items])
    await status.edit_text(f"Добавил {len(items)} шт.\n\n" + service.fridge_text(db.fridge(first.from_user.id)),
                           reply_markup=_fridge_kb())


@router.callback_query(F.data == "fridge:clear")
async def fridge_clear(cb: CallbackQuery) -> None:
    db.set_fridge(cb.from_user.id, [])
    await cb.message.edit_text(service.fridge_text([]))
    await cb.answer("Очистил")


# --- what to eat --------------------------------------------------------------

_ideas: dict[int, list] = {}


async def suggest(m: Message, user_id: int, wish: str) -> None:
    if not config.HAS_API_KEY or db.user(user_id)["mode"] != "api":
        await m.answer("В MCP-режиме спроси у Claude «что мне съесть?» — у него есть твой дневник и холодильник.")
        return
    status = await m.answer("Думаю, что тебе съесть…")
    try:
        ideas = await analyzer.suggest(service.day_context(user_id), wish)
    except Exception:
        log.exception("suggest failed")
        await status.edit_text("Не получилось придумать, попробуй ещё раз.")
        return
    ctx = service.day_context(user_id)
    head = "🍳 <b>Что съесть</b>"
    if ctx["left"].get("kcal") is not None:
        head += f" (осталось {ctx['left']['kcal']} ккал"
        if ctx["left"].get("protein") is not None:
            head += f", белка {ctx['left']['protein']} г"
        head += ")"
    lines = [head, ""]
    for n, i in enumerate(ideas, 1):
        lines.append(f"<b>{n}. {html.escape(i.title)}</b> — {fmt(i.kcal)} ккал")
        lines.append(f"Б {fmt(i.protein)} · Ж {fmt(i.fat)} · У {fmt(i.carbs)}. {html.escape(i.why)}")
        lines.append("")
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=f"✅ Съел {n}", callback_data=f"ate:{n - 1}")
        for n in range(1, len(ideas) + 1)]])
    await status.edit_text("\n".join(lines).strip(), reply_markup=kb)
    _ideas[status.message_id] = ideas
    while len(_ideas) > 50:
        _ideas.pop(next(iter(_ideas)))


@router.message(Command("eat"))
async def eat_cmd(m: Message) -> None:
    wish = (m.text or "").split(maxsplit=1)
    await suggest(m, m.from_user.id, wish[1] if len(wish) > 1 else "")


@router.message(~F.reply_to_message, F.text.regexp(EAT_RE))
async def eat_text(m: Message) -> None:
    await suggest(m, m.from_user.id, EAT_RE.sub("", m.text or "").strip(" ?"))


@router.callback_query(F.data == "eat")
async def eat_cb(cb: CallbackQuery) -> None:
    await cb.answer()
    await suggest(cb.message, cb.from_user.id, "")


@router.callback_query(F.data.startswith("ate:"))
async def ate_cb(cb: CallbackQuery) -> None:
    ideas = _ideas.get(cb.message.message_id)
    n = int(cb.data[4:])
    if not ideas or n >= len(ideas):
        await cb.answer("Устарело, спроси ещё раз")
        return
    i = ideas[n]
    est = analyzer.Estimate(
        is_food=True, title=i.title, meal_type="unknown", eaten_minutes_ago=0, comment="",
        items=[analyzer.Item(name=i.title, grams=0, kcal=i.kcal, protein=i.protein, fat=i.fat,
                             carbs=i.carbs)],
    )
    meal = analyzer.Meal.from_estimate(est)
    h = db.now().hour
    meal.meal_type = "breakfast" if h < 11 else "lunch" if h < 16 else "dinner" if h < 22 else "snack"
    await service.save_meal(cb.from_user.id, cb.message.chat.id, meal, "идея: " + i.title)
    await cb.answer("Записал")


WEIGHT_RE = re.compile(r"^\s*(?:/weight|вес|weight)?\s*:?\s*(\d{2,3}(?:[.,]\d{1,2})?)\s*(?:кг|kg)?\s*$",
                       re.IGNORECASE)


def parse_weight(text: str | None) -> float | None:
    if not text:
        return None
    m = WEIGHT_RE.match(text)
    if not m:
        return None
    kg = float(m.group(1).replace(",", "."))
    return kg if 25 <= kg <= 350 else None


@router.message(Command("weight"))
async def weight_cmd(m: Message) -> None:
    kg = parse_weight(m.text)
    if kg is None:
        rows = db.weights(m.from_user.id)
        last = f"Последний: {rows[-1]['kg']:.1f} кг.\n" if rows else ""
        await m.answer(last + "Чтобы записать вес, просто пришли число, например <code>82.4</code>.")
        return
    await save_weight(m, kg)


async def save_weight(m: Message, kg: float) -> None:
    wid = db.add_weight(m.from_user.id, kg)
    msg = await m.reply(service.weight_text(m.from_user.id, kg), reply_markup=service.weight_kb(wid))
    db.set_weight_msg(wid, msg.message_id)


@router.message(~F.reply_to_message, F.text.func(lambda t: parse_weight(t) is not None))
async def weight_plain(m: Message) -> None:
    await save_weight(m, parse_weight(m.text))


@router.callback_query(F.data.startswith("delw:"))
async def delete_weight(cb: CallbackQuery) -> None:
    wid = int(cb.data.split(":", 1)[1])
    row = db.get_weight(wid)
    if not row or row["deleted"] or row["user_id"] != cb.from_user.id:
        await cb.answer("Уже удалено")
        return
    db.delete_weight(wid)
    await cb.message.edit_text(f"🗑 <s>{row['kg']:.1f} кг</s>")
    await cb.answer("Удалил")


@router.callback_query(F.data.startswith("del:"))
async def delete(cb: CallbackQuery) -> None:
    meal_id = int(cb.data.split(":", 1)[1])
    row = db.get_meal(meal_id)
    if not row or row["deleted"] or row["user_id"] != cb.from_user.id:
        await cb.answer("Уже удалено")
        return
    db.delete_meal(meal_id)
    await cb.message.edit_text(f"🗑 <s>{html.escape(row['title'])}, {fmt(row['kcal'])} ккал</s>")
    await cb.answer("Удалил")


def _is_owner(uid: int) -> bool:
    return uid in config.ALLOWED_USERS


def _who(u) -> str:
    name = html.escape(" ".join(x for x in (u.first_name, u.last_name) if x) or "без имени")
    return name + (f" (@{html.escape(u.username)})" if u.username else "")


@router.message(Command("allow"))
async def allow_cmd(m: Message) -> None:
    if not _is_owner(m.from_user.id):
        return
    parts = (m.text or "").split()
    if len(parts) < 2 or not parts[1].lstrip("-").isdigit():
        await m.answer("Так: <code>/allow 123456789</code>")
        return
    uid = int(parts[1])
    db.allow(uid)
    await m.answer(f"✅ <code>{uid}</code> теперь может пользоваться ботом.")
    try:
        await m.bot.send_message(uid, "Тебе открыли доступ к боту 🎉 Жми /start")
    except Exception:
        pass


@router.message(Command("deny"))
async def deny_cmd(m: Message) -> None:
    if not _is_owner(m.from_user.id):
        return
    parts = (m.text or "").split()
    if len(parts) < 2 or not parts[1].isdigit():
        await m.answer("Так: <code>/deny 123456789</code>")
        return
    uid = int(parts[1])
    if _is_owner(uid):
        await m.answer("Это владелец из .env, его так не убрать.")
    elif db.deny(uid):
        await m.answer(f"🚫 <code>{uid}</code> больше не пускаю.")
    else:
        await m.answer("Его и так не было в списке.")


@router.message(Command("users"))
async def users_cmd(m: Message) -> None:
    if not _is_owner(m.from_user.id):
        return
    extra = db.allowed_extra()
    lines = ["👥 <b>Доступ к боту</b>", ""]
    lines += [f"👑 <code>{u}</code>" for u in sorted(config.ALLOWED_USERS)]
    lines += [f"• <code>{u}</code>  /deny_{u}" for u in extra]
    if not extra:
        lines.append("\nБольше никого. Добавить: <code>/allow id</code>")
    await m.answer("\n".join(lines))


@router.message(F.text.regexp(r"^/deny_(\d+)"))
async def deny_link(m: Message) -> None:
    if not _is_owner(m.from_user.id):
        return
    uid = int(m.text.split("_", 1)[1].split("@")[0])
    db.deny(uid)
    await m.answer(f"🚫 <code>{uid}</code> больше не пускаю.")


@router.callback_query(F.data.startswith("allow:"))
async def allow_button(cb: CallbackQuery) -> None:
    if not _is_owner(cb.from_user.id):
        await cb.answer()
        return
    uid = int(cb.data.split(":", 1)[1])
    db.allow(uid)
    await cb.answer("Пустил")
    try:
        await cb.message.edit_text(cb.message.html_text + "\n\n✅ Доступ открыт")
        await cb.bot.send_message(uid, "Тебе открыли доступ к боту 🎉 Жми /start")
    except Exception:
        pass


@router.message(F.text.startswith("/"))
async def unknown_command(m: Message) -> None:
    """Anything that looks like a command is never logged as food."""
    await m.answer("Не знаю такой команды. Список: /start")


@router.message(F.media_group_id)
async def album(m: Message, bot: Bot) -> None:
    gid = m.media_group_id
    if gid in _albums:
        _albums[gid].append(m)
        return
    _albums[gid] = [m]
    await asyncio.sleep(1.5)
    msgs = sorted(_albums.pop(gid), key=lambda x: x.message_id)
    await handle(bot, msgs)


@router.message()
async def anything(m: Message, bot: Bot) -> None:
    await handle(bot, [m])


stranger = Router()


_knocked: set[int] = set()


@stranger.message()
async def unknown_user(m: Message) -> None:
    uid = m.from_user.id
    log.info("message from user %s who is not allowed", uid)
    await m.answer(f"Этот бот приватный. Твой Telegram id: <code>{uid}</code>\n"
                   "Я спросил владельца, пустить ли тебя.")
    if uid in _knocked:
        return
    _knocked.add(uid)
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Пустить", callback_data=f"allow:{uid}")]])
    for owner in config.ALLOWED_USERS:
        try:
            await m.bot.send_message(
                owner, f"🚪 Просится в бота: {_who(m.from_user)}, id <code>{uid}</code>",
                reply_markup=kb)
        except Exception:
            log.exception("could not notify owner %s", owner)


def build() -> tuple[Bot, Dispatcher]:
    from aiogram.client.default import DefaultBotProperties

    bot = Bot(config.BOT_TOKEN, default=DefaultBotProperties(parse_mode="HTML"))
    service.BOT = bot
    dp = Dispatcher()
    dp.include_router(router)
    dp.include_router(stranger)
    return bot, dp


async def setup_menu(bot: Bot) -> None:
    from aiogram.types import BotCommand

    await bot.set_my_commands([
        BotCommand(command="today", description="Что съедено сегодня"),
        BotCommand(command="repeat", description="Повторить вчерашнее или частое"),
        BotCommand(command="eat", description="Что съесть"),
        BotCommand(command="fridge", description="Холодильник"),
        BotCommand(command="weight", description="Записать вес"),
        BotCommand(command="mode", description="Кто считает: API или MCP"),
        BotCommand(command="mcp", description="Ссылка для Claude"),
        BotCommand(command="phone", description="Настройки приложения на телефоне"),
        BotCommand(command="apk", description="Скачать приложение для телефона"),
    ])
    if config.PUBLIC_URL:
        await bot.set_chat_menu_button(menu_button=MenuButtonWebApp(
            text="Дневник", web_app=WebAppInfo(url=f"{config.PUBLIC_URL}/app/")))
