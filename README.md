# kcal-bot

A self-hosted Telegram bot that counts calories from whatever you send it (a photo of your plate, a text, a voice message, a video or a round video note) and writes the result to Android Health Connect, so it shows up in Samsung Health, Google Fit and other apps that read nutrition from there.

Calorie apps make you search a database and weigh things. Here you just send the bot a photo of what you're eating, and Claude works out the dishes, the portion sizes, the calories and the macros.

The bot's interface is in Russian.

## How it works

```
Telegram ──► bot (this server) ──► Claude ──► meal saved ──► Android bridge app ──► Health Connect ──► Samsung Health
```

There are two ways to do the counting, chosen per user with `/mode` or in the Web App:

| Mode | How | Cost |
|---|---|---|
| **API** | The bot calls the Claude API itself and replies with the result within seconds. | Pay-as-you-go API usage, about 1–3 cents per meal. Needs `ANTHROPIC_API_KEY`. |
| **MCP** | The bot queues your food. You connect the bot to Claude as a custom connector and say "count the food from the bot"; Claude fetches the photos over MCP, counts and saves the result back. | Uses your Claude subscription, no API key. Not automatic. |

Health Connect is an on-device Android API, so a server cannot write to it directly. The small Android app in [`android/`](android) pulls new and changed meals from the server every 15 minutes (or when you tap Sync) and writes them as nutrition records. Edits and deletions in the bot are synced too.

### Features

- Photos, albums, text, voice messages, videos and video notes. Voice is transcribed locally with [tinyasr](https://github.com/dkaraush/tinyasr) (small Zipformer models, ~35 MB); for video, a few frames and the audio track are used.
- Reply to a result to correct it ("it was 300 g, not 200").
- "I had this for lunch" or "yesterday evening" sets the right time.
- `/today` shows today's meals and totals.
- Barcodes: a photo of a product's barcode pulls exact nutrition from [Open Food Facts](https://world.openfoodfacts.org).
- Quick repeat: `/repeat` or the chips in the Web App re-log yesterday's or frequent meals in one tap.
- Fridge: keep a list of what's at home (add items by text or by a photo of the fridge or a receipt captioned "холодос"). Food eaten from it is subtracted automatically.
- "What should I eat?": `/eat` (or just ask "что съесть?") suggests 2–3 dishes that fit what's left of your daily macros, using the fridge first.
- Activity: the phone app reads steps and burned calories from Health Connect. Optionally, active calories are added to the day's goal, and the day view shows your calorie balance.
- Evening and weekly summaries, a reminder to log food and a reminder to weigh in, each at a time you pick in the Web App.
- Weight tracking: send the bot a number (`82.4`) and it records your weight, shows the weekly change, plots it in the Web App and writes it to Health Connect.
- A Telegram Web App (the "Дневник" menu button) with a daily view, a 14-day history, a daily goal and meal editing.
- An MCP server per user with these tools: `list_pending`, `get_pending`, `save_meal`, `update_meal`, `dismiss_pending`, `get_diary`, `delete_meal`, `get_today`, `set_goals`, `get_fridge`, `update_fridge` (add / use / remove / set), `set_fridge` (replace the whole list), `log_weight` and `get_weights`. In API mode too, you can ask Claude about your diary ("how much protein did I eat this week?").

## Setup

### 1. Server

You need Docker and a public HTTPS address for the server (a Cloudflare Tunnel or any reverse proxy works).

```bash
git clone https://github.com/Floduat/kcal-bot && cd kcal-bot
cp .env.example .env    # fill in BOT_TOKEN, ALLOWED_USERS, PUBLIC_URL, optionally ANTHROPIC_API_KEY
docker compose up -d --build
```

Point your public address at `127.0.0.1:8080`. The speech model (~35 MB) is downloaded to `./data/cache` on the first voice message.

| Variable | |
|---|---|
| `BOT_TOKEN` | From [@BotFather](https://t.me/BotFather). |
| `ALLOWED_USERS` | Owner Telegram ids, comma separated. Owners can let more people in from the bot: `/allow <id>`, `/deny <id>`, `/users`. When a stranger writes, owners get a "let in" button. |
| `PUBLIC_URL` | `https://…` address of the server. Needed for the Web App, MCP links and the phone app. |
| `ANTHROPIC_API_KEY` | Optional. Without it, only MCP mode is available. |
| `CLAUDE_MODEL` | Default `claude-opus-5-5`. |
| `CLAUDE_EFFORT` | `low` / `medium` / `high`. Default `medium`. |
| `ASR_MODEL` | tinyasr model id. Default `en-ru-uk`. |
| `ASR_LANGUAGES` | Comma-separated language codes to expect, e.g. `ru`. Empty means detect. |
| `TZ` | Timezone for "today". Default `Europe/Warsaw`. |

Data lives in `./data` (SQLite and queued media).

### 2. Phone

1. Install the APK: send `/apk` to the bot, or grab it from [Releases](../../releases) (it's built by GitHub Actions from `android/`).
2. In the bot, send `/phone` to get the server address and your personal token, and paste them into the app. `/phone_reset` revokes the token and issues a new one.
3. Tap "Дать доступ к Health Connect" and allow nutrition, weight, and (optionally) steps and calories burned.
4. In Samsung Health: Settings → Health Connect, and allow Samsung Health to read nutrition and weight.

The app needs Android 9+ with Health Connect (built into Android 14+, otherwise install it from Google Play).

### 3. Claude (MCP mode)

Send `/mcp` to the bot. It replies with your personal connector URL, `PUBLIC_URL/u/<token>/mcp`. In Claude, go to Settings → Connectors → Add custom connector and paste it. Then say "посчитай еду из бота" (count the food from the bot) in any chat. The URL is the only credential, so keep it private. `/mcp_reset` issues a new one.

## Building the Android app yourself

GitHub Actions builds `android/` on every push to `main` and publishes the APK as a release. To keep a stable signature, so that updates install over the previous version, add these repository secrets:

| Secret | |
|---|---|
| `KEYSTORE_B64` | `base64 -w0 release.jks` |
| `KEYSTORE_PASSWORD` | Store and key password. |
| `KEY_ALIAS` | Key alias. |

```bash
keytool -genkeypair -v -keystore release.jks -alias kcal -keyalg RSA -keysize 4096 -validity 10000
```

Without them, every build is signed with a throwaway key.

Locally: open `android/` in Android Studio, or run `gradle assembleRelease`.

## Project layout

```
server/app/
  main.py        FastAPI app: starts the bot, sync API, MCP and the Web App
  bot.py         Telegram handlers (aiogram)
  analyzer.py    Claude call and structured output
  media.py       speech-to-text (tinyasr), video frames (ffmpeg)
  barcode.py     Barcode decoding (zxing-cpp) and Open Food Facts lookup
  scheduler.py   Summaries and reminders
  mcp_server.py  MCP tools
  webapp.py      Web App API (Telegram initData auth)
  static/        Web App page
  db.py          SQLite
android/         Health Connect bridge (Kotlin)
```

## Caveats

- Calorie counts from photos are estimates. Hidden oil and sauces are the usual source of error, so mention them in the caption when it matters.
- Whether Samsung Health shows nutrition from Health Connect depends on its version and region.

## License

[MIT](LICENSE)

Note: tinyasr and its models are GPL-3.0-or-later. The bot's own code is MIT; a build that bundles tinyasr is covered by the GPL as a whole.
