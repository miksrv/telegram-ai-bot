# TARS - Telegram AI Bot

TARS is a Telegram bot for the Russian astronomy community [@astronom_chat](https://t.me/astronom_chat), named after the robot from *Interstellar*. It is an LLM-powered conversational assistant (Groq or OpenAI) and a front end for a CubeSat ground station and a star-chart generator over MQTT.

![TARS](docs/cover.jpg)

[![Checks](https://github.com/miksrv/telegram-ai-bot/actions/workflows/checks.yml/badge.svg)](https://github.com/miksrv/telegram-ai-bot/actions/workflows/checks.yml)
[![Quality Gate](https://github.com/miksrv/telegram-ai-bot/actions/workflows/sonarcloud.yml/badge.svg)](https://github.com/miksrv/telegram-ai-bot/actions/workflows/sonarcloud.yml)
[![Coverage](https://sonarcloud.io/api/project_badges/measure?project=miksrv_telegram-ai-bot&metric=coverage)](https://sonarcloud.io/summary/new_code?id=miksrv_telegram-ai-bot)

## Features

- **Conversation**: answers when mentioned (`тарс`, `TARS` and word forms) or replied to in a group; understands photos. One LLM engine at a time (`LLM_ENGINE=groq|openai`), with automatic failover to the other when quota runs out.
- **Memory**: recent chat history, the latest group messages since its last reply, and a profile per person (lasting interests, facts, notes, behavior scores) that shapes how it talks to them.
- **Proactive posts and direct replies**: a few times a day it joins the conversation on its own or answers one earlier message.
- **Reactions**: occasional emoji reactions picked by keywords (no LLM).
- **Commands**: star charts, CubeSat telemetry and photos, weather, image generation, `/me`, `/stats`.
- **Bans**: `/ban` in a DM makes the bot ignore a user everywhere.

## Companion services

Optional; without them the bot runs and only their commands are unavailable. Both talk to the bot over a local Mosquitto broker. Their repositories hold the authoritative MQTT contracts.

| Service | Topics | Powers |
|---------|--------|--------|
| [starmap-service](https://github.com/miksrv/starmap-service) | `starmap/command`, `starmap/result`, `starmap/status` | `/sky`, `/horizon`, `/skymap`, `/galaxy` |
| [cubesat-sim](https://github.com/miksrv/cubesat-sim) | `cubesat/command`, `cubesat/telemetry/data`, `cubesat/payload/photo` | `/status`, `/photo` |

Star-chart commands appear in the `/` menu only while starmap-service reports `online` on its retained `starmap/status` topic.

## Commands

| Command | Where | Description |
|---------|-------|-------------|
| `тарс <text>` or a reply to the bot | Allowed chats, admin DM | Conversation; photos are analyzed too |
| `/sky <city>` | Allowed chats, any DM | Sky overhead at a city, now |
| `/horizon <city> [N/NE/E/SE/S/SW/W/NW]` | Allowed chats, any DM | Sky near the horizon (default S; Russian aliases work) |
| `/skymap` | Allowed chats, any DM | Full all-sky chart |
| `/galaxy` | Allowed chats, any DM | All-sky chart in galactic coordinates |
| `/weather <city>` | Allowed chats, any DM | Current weather |
| `/help`, `/start` | Allowed chats, any DM | Description and command list |
| `/image <description>` | Allowed chats, admin DM | Image via the OpenAI Images API, `IMAGE_GEN_MAX_PER_DAY` per user per day |
| `/me` | Allowed chats, admin DM | How the bot sees you |
| `/stats` | Allowed chats, admin DM | Database statistics |
| `/status` | Allowed chats, admin DM | CubeSat telemetry and bot version |
| `/photo [overlay]` | Allowed chats, admin DM | Photo from the CubeSat camera |
| `/ban @username\|<ID>`, `/unban …` | Admin DM | Ban or unban a user; `/ban` alone lists the latest 10 bans |

## Access control

- Groups: only `ALLOWED_CHAT_IDS`. A mention in another group gets a pointer to @astronom_chat.
- Private chat: conversation, `/image`, `/me`, `/stats`, `/status`, `/photo` only for `ADMIN_IDS` (others get a pointer to the group for conversation and `/image`, a refusal or silence for the rest). Star charts, `/weather` and `/help` work for everyone.
- Rate limit per user: 10 s between messages, 2 per minute, 3 minutes lockout on breach.
- Banned users are ignored completely, in groups and in DMs. A `@username` can be banned only if the bot has seen that user write; otherwise use the numeric ID. Admins cannot be banned.

## Setup

Requirements: Python 3.11, a Telegram bot token, an OpenWeatherMap key, and a Groq or OpenAI key. `/image` needs an OpenAI key even with `LLM_ENGINE=groq`. MQTT commands need Mosquitto on `localhost:1883` (hard-coded in `config/settings.py`).

```sh
git clone https://github.com/miksrv/telegram-ai-bot.git
cd telegram-ai-bot
cp .env.example .env   # fill in the Required section
```

**Docker (production):**

```sh
docker compose up -d --build
docker compose logs -f tars-bot
```

The SQLite database lives in `./data` (mounted to `/app/data`). To reach a broker on the host, add `network_mode: host` in a `docker-compose.override.yml`. Update with `git pull && docker compose up -d --build`.

**Local:**

```sh
python3.11 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python main.py
```

The database (`data/tars_user_profiles.db`, or `DB_PATH`) is created on first run.

## Configuration

All settings come from `.env`. Required: `BOT_TOKEN`, `WEATHER_API_KEY`, `ALLOWED_CHAT_IDS`, `ADMIN_IDS` and the key of the active LLM engine. Every optional variable is listed with its default in [`.env.example`](.env.example). The main groups:

- **LLM**: `LLM_ENGINE`, `GROQ_API_KEY`, `OPENAI_API_KEY`, model overrides, `OPENAI_REASONING_EFFORT`. Defaults: Groq `llama-3.3-70b-versatile` (text) and `llama-4-scout` (vision); OpenAI `gpt-6-luna`.
- **Image generation**: `IMAGE_GEN_ENABLED`, `IMAGE_GEN_MODEL`, `IMAGE_GEN_MAX_PER_DAY`, `IMAGE_GEN_SIZE`.
- **Personalization**: profile update interval and caps, earlier-messages block, group context.
- **Proactive**: `PROACTIVE_ENABLED` and `PROACTIVE_CHAT_IDS` turn it on; daily caps, gaps and schedule windows for posts and direct replies; `MESSAGE_TTL_SECONDS` for saved messages.
- **Reactions**, **star charts** (`STARMAP_MAX_WAIT`, `STARMAP_IMAGE_DIR`, `STARMAP_DELETE_AFTER_SEND`), `LOG_LEVEL`, `DB_PATH`.

Rate limits, context window size and memory TTL are constants in `config/settings.py`.

## How it works

**Conversation.** Each reply is one LLM call with: the TARS character and rules, the last 10 turns of chat memory, the group messages written since the bot last spoke (observed chats only), a short card about the person, the message itself, and a closing reminder of the bot's style and attitude to this person. On the first message and every 3rd reply the model also updates the person's profile.

**Memory.** Chat memory is kept in RAM (up to 50 turns per chat, evicted after 24 h idle) and saved to SQLite every 30 minutes and on shutdown. Messages in `PROACTIVE_CHAT_IDS` chats are saved to the `messages` table for 24 hours; they feed group context and proactive features.

**Proactive posts.** A background loop checks each `PROACTIVE_CHAT_IDS` chat every 10 minutes. A post needs: its scheduled time reached, the daily cap (`PROACTIVE_MAX_PER_DAY`) not used up, the minimum gap passed, enough saved messages, a new user message since the last post, and someone other than the bot speaking last. A failed generation does not use the daily budget.

**Direct replies.** In the same loop (`PROACTIVE_REPLY_ENABLED`), up to `PROACTIVE_REPLY_MAX_PER_DAY` times a day the bot answers one recent message as a Telegram reply. The message is picked by SQL (random, long enough, never answered before), so only the reply costs an LLM call.

**MQTT.** Each command waits for its reply in a background thread; replies are matched by `request_id`. starmap-service sends a `queued` ack and then the result; the chart is read from `STARMAP_IMAGE_DIR` or decoded from base64. After an unexpected disconnect the client reconnects with backoff (5 s to 300 s, 10 attempts).

## Troubleshooting

- **No replies in a group**: the chat ID must be in `ALLOWED_CHAT_IDS`; with privacy mode on, the bot must be an admin or privacy mode disabled in BotFather.
- **Star charts missing or "service unavailable"**: starmap-service must be running on the same broker and publish `online` to `starmap/status`. File delivery also needs a shared filesystem and `STARMAP_IMAGE_DIR` pointing at the service's output directory.
- **`/status` or `/photo` time out**: the CubeSat (or cubesat-sim) must be connected to the same broker and answer with the same `request_id`.
- **No proactive posts**: `PROACTIVE_CHAT_IDS` must be a subset of `ALLOWED_CHAT_IDS`, and the chat needs at least `PROACTIVE_MIN_CONTEXT_MESSAGES` saved messages.
- **No startup DM**: an admin must have opened a private chat with the bot once.

## Development

```sh
pip install -r requirements.txt -r requirements-dev.txt
pytest tests/
```

CI runs black (`--line-length 120`), isort (`--profile black`), pylint (`fail-under 7.0`) and pytest. Use the tool versions pinned in `requirements-dev.txt`. See [CLAUDE.md](CLAUDE.md) for the architecture and [CHANGELOG.md](CHANGELOG.md) for releases.

## License

MIT
