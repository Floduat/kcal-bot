import os
from zoneinfo import ZoneInfo


def _req(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"env {name} is required")
    return value


BOT_TOKEN = _req("BOT_TOKEN")
# Telegram user ids allowed to use the bot, comma separated. Empty: the bot only
# tells people their id, so the owner can find theirs on first run.
ALLOWED_USERS = {int(x) for x in os.environ.get("ALLOWED_USERS", "").split(",") if x.strip()}

HAS_API_KEY = bool(os.environ.get("ANTHROPIC_API_KEY", "").strip())
# Public https URL of this server, used for the Telegram Web App and MCP links
PUBLIC_URL = os.environ.get("PUBLIC_URL", "").rstrip("/")

MODEL = os.environ.get("CLAUDE_MODEL", "claude-opus-5-5")
EFFORT = os.environ.get("CLAUDE_EFFORT", "medium")
# Local speech recognition (tinyasr): model id and languages to expect
ASR_MODEL = os.environ.get("ASR_MODEL", "en-ru-uk")
ASR_LANGUAGES = [x.strip() for x in os.environ.get("ASR_LANGUAGES", "").split(",") if x.strip()]
ASR_THREADS = int(os.environ.get("ASR_THREADS", "2"))
# GitHub repo whose latest release carries the Android bridge APK (/apk)
APK_REPO = os.environ.get("APK_REPO", "Floduat/kcal-bot")
TZ = ZoneInfo(os.environ.get("TZ", "Europe/Warsaw"))
DATA_DIR = os.environ.get("DATA_DIR", "/data")
PORT = int(os.environ.get("PORT", "8080"))
