# TARS — Claude Code Guide

TARS is a Telegram bot for the Russian astronomy community (@astronom_chat), named after the robot from *Interstellar*. It is an LLM-powered conversational assistant plus a front end for two MQTT services: a CubeSat ground station and a star-chart renderer.

## Architecture

```
VERSION, CHANGELOG.md            # Running version (MAJOR.MINOR.PATCH) and release history
main.py                          # Entry point: logging, MQTT, bot, background loops, graceful shutdown
config/settings.py               # All configuration from .env; reads VERSION into BOT_VERSION
core/
  brain.py                       # TARSBrain: builds context and prompts, applies profile updates, proactive posts, /me
  llm/                           # Pluggable LLM engine (see "LLM engine")
    engine.py                    #   LLMEngine: active provider from LLM_ENGINE, quota fallback
    base.py                      #   LLMProvider interface, HTTP session/retry, error helpers
    groq_provider.py, openai_provider.py
  prompts.py                     # TARS character texts + all prompt templates and builders
  personality_engine.py          # Per-user directives and attitudes from profile scores
  memory.py                      # In-RAM chat history per chat, persisted to SQLite
  proactive_engine.py            # Per-chat schedule for proactive posts and direct replies
  reactions.py                   # Keyword emoji reactions (no LLM)
  cooldown.py                    # Per-user rate limiter
database/
  db.py                          # SQLite schema, migrations and all queries
  profile_repo.py                # Re-exports of db.py functions used by brain.py
handlers/                        # One module per command, plus message_handler.py (free text and photos)
  delivery.py                    # safe_reply/safe_delete for the transient status messages
services/
  telegram_service.py            # Bot init, handler registration (ban gate first), dynamic "/" menu
  mqtt_service.py                # MQTT client, per-request reply queues, starmap-service availability
  background_service.py          # Cleanup loop (message TTL + memory flush) and proactive loop
  weather_service.py             # OpenWeatherMap: weather + city geocoding
  image_service.py               # OpenAI Images API client for /image
  startup_notifier.py            # DMs admins at boot: chats, LLM engine/model, MQTT and proactive status
utils/                           # triggers, blocklist (ban check), identity, photo URL, typing_action
```

## Character

The bot is always TARS. Its character lives in `core/prompts.py`: `TARS_IDENTITY`, `TARS_STYLE`, `TARS_HUMOR` (the only place for humor), `TARS_PROACTIVE_CHARACTER`, `TARS_REMINDER` and `TARS_ATTITUDES` (how to treat a person, keyed by `PersonalityEngine.attitudes()`), plus `BOT_NAME` and `SELF_NAMES` (`ТАРС`/`TARS`/`Тарс*`, also third-person mentions). The same module holds the structural rules shared by all prompts: JSON contract, plain text only, honesty, personalization, capabilities line, profile/notes/facts rules. Texts go into templates as `str.format` values (`_character_fields()`), so braces in them are safe.

**Closing turn.** `brain._build_messages_array` ends every conversation with one `system` turn after the user's message: `TARS_REMINDER` plus `PersonalityEngine.build_attitude_note()`. It is last on purpose: earlier assistant turns outweigh a distant system prompt, and an attitude note placed before the user turn was mostly ignored. So `analyze_image` attaches the photo to the last *user* turn, not to `messages[-1]`.

Triggers (`utils/triggers.py`): word-start stems `тарс`/`tars` with any ending.

## LLM engine

`brain.py` never calls an API directly: everything goes through `llm_engine.complete(messages, *, kind, temperature, max_tokens, top_p, json_mode=True)`, where `kind` is `"text"` or `"vision"` and the provider picks its own model. `LLM_ENGINE` (`groq` default, or `openai`) selects the provider; only its API key is required. To add a provider: one file implementing `LLMProvider.complete()` and one entry in `engine._PROVIDERS`.

- **OpenAI reasoning models** (`gpt-6*`, `openai_provider.is_reasoning_model()`): `build_payload()` sends `max_completion_tokens` instead of `max_tokens` and adds `reasoning_effort` (`OPENAI_REASONING_EFFORT`, default `none`). `temperature`/`top_p` are sent only with `none` (the API rejects them otherwise); any other effort spends reply tokens on reasoning (proactive calls have only 200). Other models (`gpt-4o-mini`) keep the classic shape, so rollback is just `OPENAI_MODEL_TEXT`/`OPENAI_MODEL_VISION`.
- **Retries** (`base.post_with_retry`): up to 3 attempts with backoff for 500/502/503/504, connection errors and ordinary rate-limit 429s (honoring `Retry-After`). A quota 429/402 is not retried.
- **Quota fallback**: if the other provider's key is also set, it is kept on standby. `is_quota_error()` matches only HTTP 402 or a 429 with `insufficient_quota`-style codes (never 401); the provider raises `LLMQuotaExceededError`, and `LLMEngine` switches to the standby for the rest of the process and retries once.
- **Empty completions**: `extract_message_content()` raises `LLMEmptyResponseError` for null/blank content (OpenAI JSON-mode refusals put text in `message.refusal`). No failover; `brain` answers `LLM_REFUSAL_REPLY`. `_parse_json_safe` never raises (unparseable → `LLM_BAD_RESPONSE_REPLY`); `LLM_FAILURE_REPLY` is for unexpected exceptions.

Default models (override with `*_MODEL_TEXT`/`*_MODEL_VISION`):

| Provider | Text | Vision |
|----------|------|--------|
| Groq (default) | `llama-3.3-70b-versatile` | `meta-llama/llama-4-scout-17b-16e-instruct` |
| OpenAI | `gpt-6-luna` | `gpt-6-luna` |

## Key flows

### Access
- Groups: only `ALLOWED_CHAT_IDS`. A trigger or reply in another group gets a redirect to @astronom_chat.
- Private chat: free-text conversation, `/me`, `/stats`, `/status`, `/photo` only for `ADMIN_IDS` (non-admins: redirect for free text, "Доступ запрещён." for `/status`/`/photo`/`/stats`, silence for `/me`). `/image` in a DM is admin-only (paid call; others get `PRIVATE_IMAGE_TEXT`). Star charts, `/weather` and `/help` work in any DM; star charts in a DM go through the spam cooldown for non-admins.
- Rate limit (`core/cooldown.py`, RAM only): 10 s between messages, at most 2 per 60 s, 180 s lockout on breach.

### Bans
`user_profile.banned_at` (0 = not banned, else ban time). `services/telegram_service.py` registers `_blocked_user_handler` **first** with `func=utils.blocklist.is_blocked_user` (one DB lookup per message); telebot runs only the first matching handler, so a banned user's message never reaches anything else: no reply, reaction, storage or profile update, in groups and in DMs. A DB error lets the message through (logged). Reads of `messages` that feed prompts or reply targets exclude banned users (`_blocked_user_clause`), and `message_handler._quoted_text` drops a quoted banned user's text. New handlers need no extra check while the gate stays first.

`handlers/ban_handler.py`, admins in a DM only: `/ban @username|<ID>`, `/unban …`, `/ban` alone lists the latest `BAN_LIST_LIMIT` (10) bans. Always stored by ID; `@username` is resolved from known profiles (`find_users_by_username`, case-insensitive) because the Bot API has no lookup; unknown or ambiguous usernames ask for the ID. Admins and the bot cannot be banned. In groups the commands are ignored silently; they are not in the `/` menu.

### Conversational message
1. `message_handler.handle_message`: access checks → observe block (saves the message to `messages` if the chat is in `PROACTIVE_CHAT_IDS`, it is text, not a command, and has ≥ `PROACTIVE_MIN_WORD_COUNT` words or ≥ `PROACTIVE_MIN_CHAR_COUNT` chars) → reaction (below) → trigger/reply check → cooldown. For a reply, the quoted text goes to `brain.think` as `reply_to_text`.
2. `brain.think`/`analyze_image` run inside `typing_action` (re-sends "typing" every 4 s until the call returns).
3. `_build_user_context` assembles:
   - chat history: last `MAX_CONTEXT_MESSAGES` (10) entries of chat memory, user turns labeled with real names (`get_display_names`, one batched query);
   - group context (`_recent_group_lines`): chat memory holds only turns the bot took part in, so up to `GROUP_CONTEXT_MESSAGES` messages written since the bot's last reply (never older than `GROUP_CONTEXT_MAX_AGE_SECONDS`, each cut to `GROUP_CONTEXT_MESSAGE_CHARS`) come from `messages` (observed chats only), as one `system` turn just before the turns being answered;
   - user card: name/@username/language, adaptive rules, interests, notes, facts, and up to `PERSONALIZATION_EARLIER_MESSAGES_COUNT` of the user's own earlier messages that left the window (deduped against the window, the group context and the message being answered).
4. `_build_messages_array`: system prompt → history → group context → (quoted bot message, if not already the last assistant turn) → current user turn labeled `Name: text` → closing turn. If the quoted message is not in the window (reply to an old post), history is dropped and only the quote is kept. A reply to another user's message is folded into the user turn as a quote.
5. The model returns `{reply, mood}`, or the full update (below) on the first message and every `PROFILE_FULL_UPDATE_INTERVAL`-th (3) reply. `message_count` and mood are updated every turn, profile fields only on full updates. Then `bot.reply_to`.

The system prompt's capabilities line (`build_capabilities_line()`) lists `/image` only if `IMAGE_GEN_ENABLED` and star-chart commands only while starmap-service is online.

### Proactive posts and direct replies (background)
`background_service.start_proactive_loop` wakes every `PROACTIVE_LOOP_INTERVAL_SECONDS` (600) for each `PROACTIVE_CHAT_IDS` chat (must also be in `ALLOWED_CHAT_IDS`).
- **Post**: `should_post()` requires the schedule (`next_attempt_at`), daily cap (`PROACTIVE_MAX_PER_DAY`, UTC day), min gap, ≥ `PROACTIVE_MIN_CONTEXT_MESSAGES` stored messages, a new user message since the last post, and that the bot did not speak last (`memory.last_bot_message_at` vs the latest stored message; seeded from restored history on startup). `brain.post_proactively()` makes one call; success is sent, recorded as an assistant turn and reschedules within `PROACTIVE_NEXT_MIN/MAX_SECONDS`; failure reschedules without using the budget.
- **Direct reply** (`PROACTIVE_REPLY_ENABLED`, when no post fired): own schedule (first reply of the UTC day randomly `PROACTIVE_REPLY_MIN/MAX_DELAY_SECONDS` after midnight), cap `PROACTIVE_REPLY_MAX_PER_DAY`, the shared gap and the same last-speaker rule. The target is picked by SQL, not the LLM (`get_reply_candidate`: random recent message with ≥ `PROACTIVE_REPLY_MIN_WORD_COUNT` words, never replied to). Sent as a Telegram reply, then `mark_message_replied`.

### Memory and stored messages
- Chat memory (`core/memory.py`): per-chat deque of up to `MEMORY_LIMIT` (50) `(user_id, role, text)` entries; chats idle for `MEMORY_TTL_SECONDS` (24 h) are evicted. Saved to `chat_memory` on shutdown and every cleanup-loop pass (30 min), restored on startup.
- `messages` table: observed chat messages, purged after `MESSAGE_TTL_SECONDS` (24 h) by the cleanup loop. Used by proactive features, group context and the earlier-messages block.

### MQTT commands
All waits run in background daemon threads; replies are routed to per-request queues by `request_id` (`mqtt_service.register_request`). Status messages use `handlers/delivery.py`.
- `/status`: publishes `get_telemetry`, waits 30 s on `cubesat/telemetry/data`. Every reply, including timeouts, ends with `Версия TARS: v{BOT_VERSION}`.
- `/photo`: publishes `take_photo`, waits 45 s on `cubesat/payload/photo`, sends the image with `send_photo`.
- Star charts (`/sky` → `zenith`, `/horizon` → `horizon` with optional compass direction, default S; `/skymap` → `full`; `/galaxy` → `galactic`): the city is geocoded with `weather_service.get_coordinates()`. The contract (starmap-service `API.md`, authoritative, do not change unilaterally) sends two replies, a `queued` ack (bot posts a status message) and a final `ok`/`error`, so the queue is unbounded; waits up to `STARMAP_MAX_WAIT`. The chart is sent as a document from `image_path` only if it resolves inside `STARMAP_IMAGE_DIR` (else base64 fallback); `STARMAP_DELETE_AFTER_SEND` removes the file afterwards. The four commands are in the `/` menu only while the retained `starmap/status` topic says `online`. Not exposed: `map_type: optic` (the service cannot resolve object names to coordinates).
- Reconnect after an unexpected disconnect: backoff 5 s → 300 s, up to 10 attempts.

### Other commands
- `/image`: OpenAI Images API directly (`services/image_service.py`, independent of `LLM_ENGINE`; `IMAGE_GEN_ENABLED` requires `OPENAI_API_KEY`). After access and cooldown checks, `db.try_reserve_image_slot()` atomically reserves one unit of the daily quota (`IMAGE_GEN_MAX_PER_DAY`, UTC day, table `image_generation_usage`). Generation runs in a background thread; a moderation rejection, quota error or failure calls `release_image_usage()`. After a successful generation the unit stays used even if sending fails.
- `/me`: `brain.describe_user()` renders the profile and attitudes into `build_me_prompt()`, one LLM call, nothing written back.
- `/stats`: aggregate DB stats. `/weather`: OpenWeatherMap. `/help`: static text.
- Reactions (`core/reactions.py`): in allowed groups, for text that is not a command and not addressed to the bot. Per-chat gap `REACTIONS_MIN_GAP_SECONDS`; keyword match rolls `REACTIONS_KEYWORD_PROBABILITY`, otherwise `REACTIONS_RANDOM_PROBABILITY`. Emoji must be in `ALLOWED_REACTION_EMOJI` (a test enforces it). Errors are logged and ignored.

## User profiles

`user_profile` in SQLite (`data/tars_user_profiles.db`, `DB_PATH` overrides). Migrations for new columns run in `db._init_db`.

Full-update contract (reply-only turns return just `reply` and `mood`):
```json
{
  "reply": "...",
  "mood": "friendly|rude|provocative|offtopic|spam|neutral",
  "profile_update": {"offtopic": 0.0, "provocation": 0.0, "spam": 0.0, "rudeness": 0.0,
                     "verbosity": 0.5, "friendliness": 0.0, "interests": ["..."]},
  "notes": "What the bot knows about this person",
  "facts": {"name": "...", "location": "...", "equipment": "...", "experience": "beginner|amateur|advanced|pro", "topics": ["..."]}
}
```
- Scores: EMA (`PROFILE_EMA_ALPHA`, 0.3) on full-update turns only. EMA rather than a cumulative average, because updates land on a fraction of turns and a cumulative average would freeze.
- `interests`: lasting interests, newest first, capped at `PROFILE_MAX_INTERESTS`. `notes`: knowledge about the person (style last), rewritten in full each time, capped at `PROFILE_NOTES_MAX_CHARS`. `facts`: only new/changed keys, merged by `update_user_facts`; null/empty deletes a key; keys outside the five are dropped. The model reads facts from all of the user's turns in the window.
- `PersonalityEngine.build_prompt_rules(profile, TARS_ATTITUDES)`: directive per score level, plus familiarity and depth rules, skipping any rule whose signal has an attitude text (with the current texts only verbosity remains).
- Attitudes: each reply tags the user's `mood`; a non-neutral one is held for `MOOD_HOLD_TURNS` (3) replies, at most `MOOD_TTL_SECONDS` (6 h). `attitudes()` returns held mood, then reputation (`avg_*` ≥ 0.25, friendliness ≥ 0.5), then newcomer/regular and expert/beginner. `build_attitude_note()` also lists the rude/provocative/offtopic/spammer texts for the case where the current message is one of them.

## Configuration

Required: `BOT_TOKEN`, `WEATHER_API_KEY`, `ALLOWED_CHAT_IDS`, `ADMIN_IDS`, plus the API key of the active `LLM_ENGINE`. Everything else is optional and documented with defaults in `.env.example` (single source; keep it in sync with `config/settings.py`). Constants that are not env-configurable (rate limits, `MAX_CONTEXT_MESSAGES`, `MEMORY_LIMIT`, `MEMORY_TTL_SECONDS`, `MAX_INPUT_CHARS`, `MQTT_BROKER`/`MQTT_PORT`) live in `config/settings.py`.

## Development

- Python 3.11. `pip install -r requirements.txt -r requirements-dev.txt`.
- `pytest tests/`. `conftest.py` sets fake env vars before import (settings validate at import), points `DB_PATH` at a temp dir, and stubs `telebot`/`paho` if missing.
- CI: black (`--line-length 120`), isort (`--profile black`), pylint (`fail-under 7.0`, not on `tests/`), pytest. Use the versions pinned in `requirements-dev.txt`; newer black formats some files differently.

## Versioning & releases

- `VERSION` holds `MAJOR.MINOR.PATCH`; `/status` shows it.
- Before opening a PR: bump `VERSION` and add a `CHANGELOG.md` entry in the same branch. English only, newest first: `## X.Y.Z` (no date), then `### Major Changes` / `### Minor Changes` / `### Patch Changes` (features of a minor release under Minor, its fixes under Patch), one single-line bullet per change, `Area: what changed`.
- After merge: on `main`, tag the merge commit `vX.Y.Z` (annotated), push the tag, `gh release create vX.Y.Z --title vX.Y.Z --notes <changelog section>`.

## Roadmap

- **Recall of older context (RAG).** `brain.think` sees only the rolling window, the group context and the profile. Retrieval over stored history (keyword, e.g. SQLite FTS5, or embeddings) would let the bot recall older details. Needs a longer `MESSAGE_TTL_SECONDS` first (24 h today) and gating to keep prompts small (e.g. only when a message references absent context).
