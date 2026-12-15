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
WHISPER_HAS_API_KEY = bool(os.environ.get("ANTHROPIC_API_KEY", "").strip())
# Public https URL of this server, used for the Telegram Web App and MCP links
PUBLIC_URL = os.environ.get("PUBLIC_URL", "").rstrip("/")

MODEL = os.environ.get("WHISPER_MODEL", "small")
TZ = ZoneInfo(os.environ.get("TZ", "Europe/Warsaw"))
DATA_DIR = os.environ.get("DATA_DIR", "/data")
PORT = int(os.environ.get("PORT", "8080"))
