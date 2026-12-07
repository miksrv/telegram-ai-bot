# Changelog

## 1.3.0

### Minor Changes

- Bans: stored in the database (`user_profile.banned_at`) and managed by admins in a DM: `/ban @username|<ID>`, `/unban`, `/ban` alone lists the latest 10 bans. A banned user is ignored everywhere, in groups and in DMs; their stored messages and the turns they left in chat memory never reach a prompt. `@username` is resolved from known profiles; an unknown or ambiguous one asks for the ID. Admins and the bot cannot be banned
- Bans: `BLOCKED_USER_IDS` is gone; a leftover value only logs a warning. Mark the users it listed with `/ban` before deploying, or they are no longer ignored
- Context: when addressed in a group, the bot also sees the chat messages written since its last reply (at most `GROUP_CONTEXT_MESSAGES`, none older than `GROUP_CONTEXT_MAX_AGE_SECONDS`, each cut to `GROUP_CONTEXT_MESSAGE_CHARS`; observed chats only)
- Context: the current user turn carries the speaker's real name like the history turns, and the earlier-messages block no longer repeats the message being answered or the group context
- Profiles: interests are capped at `PROFILE_MAX_INTERESTS` (10) and notes at `PROFILE_NOTES_MAX_CHARS` (400); notes describe the person (style last), facts are read from all of the user's turns in the window
- Character: the bot is always TARS; swappable personas (`PERSONA`, `personas/`, `data/active_persona`) are removed and the character lives in `core/prompts.py`
- OpenAI: `gpt-6-luna` for text and vision and `gpt-image-2.6-sunburst` for `/image` by default. Reasoning models get `max_completion_tokens` and `reasoning_effort` (`OPENAI_REASONING_EFFORT`, default `none`); `gpt-4o-mini` still works as a rollback via `OPENAI_MODEL_TEXT`/`OPENAI_MODEL_VISION`
- Access: `/image` in a DM is admin-only (each image is a paid call); star charts work in any DM, with the spam cooldown for non-admins

### Patch Changes

- Settings: `DB_PATH` overrides the SQLite location; the test suite uses a throwaway database instead of `data/`
- Logs: the startup line shows the real version from `VERSION`
- Docs: README, CLAUDE.md and `.env.example` shortened and checked against the code; the outdated systemd unit `telegram-bot.service` is removed (production runs in Docker)

## 1.2.1

### Patch Changes

- Blacklist: `BLOCKED_USER_IDS` (comma-separated Telegram user IDs) makes the bot ignore those users completely: no replies, commands, reactions, storage or profile updates. A gate registered first in `services/telegram_service.py` swallows their messages; their stored rows are left out of direct-reply candidates, recent context and the earlier-messages block, and their quoted text is not passed to the model. A malformed value stops the bot at startup

## 1.2.0

### Minor Changes

- Attitudes: every reply tags the tone of the user's latest message (`mood`: friendly, rude, provocative, offtopic, spam or neutral), held for up to 3 replies and at most 6 hours; the full profile update tracks a new `friendliness` average. `PersonalityEngine.attitudes()` turns the mood, reputation, familiarity and experience into attitude keys, and a rude, provocative, off-topic or spam message gets its reaction in the reply to that very message. New `user_profile` columns are migrated in place
- Personas: an optional `## attitudes` section says how to treat each attitude, and an optional `## reminder` is sent with the attitude note as a system turn after the user's message, so earlier replies in another voice do not override the persona
- Commands: `/me`, the bot tells the user in its own voice how it sees them (interests, facts, notes, attitude); one LLM call, same access rules and cooldown as ordinary questions
- Personas: Микула (`peasant`) speaks stylized Old Russian in every sentence and answers only through folk signs, old tales and peasant wisdom
- Personas: when `PERSONA` changes, the restored chat history of the previous persona is dropped at startup (marker `data/active_persona`, written on shutdown); the "bot spoke last" guard is kept

### Patch Changes

- Profiles: a malformed numeric field in the model's `profile_update` (e.g. `null`) no longer discards the whole update; that metric keeps its previous average

## 1.1.1

### Patch Changes

- Personas: the name, character, tone, self-names and extra trigger words moved from `core/prompts.py` into `personas/<name>.md`, selected with `PERSONA` (an unknown name fails at startup). `tars` keeps the previous behavior; the new `peasant` persona (Микула, a peasant from ancient Rus') is the default. The bot still answers to "тарс"/"tars" and also to the persona's own name
- Reactions: keyword-based emoji reactions to ordinary chat messages without an LLM call (`core/reactions.py`): `REACTIONS_ENABLED`, `REACTIONS_KEYWORD_PROBABILITY` (0.15), `REACTIONS_RANDOM_PROBABILITY` (0.02, only without a keyword match) and a per-chat `REACTIONS_MIN_GAP_SECONDS` (600)
- Proactive: `PROACTIVE_MAX_PER_DAY` default 5 → 2, `PROACTIVE_REPLY_MAX_PER_DAY` default 1 → 4
- Proactive: posts and direct replies are skipped while the bot's own message is the newest in the chat, so it no longer talks to itself in a quiet chat; the guard holds after a restart too (restored from the persisted chat memory)
- Proactive: after a direct reply the next one is scheduled later the same day while budget remains, instead of always waiting for the next UTC day

## 1.1.0

### Minor Changes

- Context: history turns are labeled with the speaker's real name (first name, then `@username`, then `User#<id>`), from one batched DB lookup
- Context: the user card shows a few of the user's own earlier messages that left the rolling window, labeled as background (`PERSONALIZATION_EARLIER_MESSAGES_COUNT`, `PERSONALIZATION_EARLIER_MESSAGE_CHARS`)
- Profiles: structured facts (`name`, `location`, `equipment`, `experience`, `topics`) maintained by the model through a new `facts` field of the full update, merged into `user_profile.facts` (migrated in place)
- Profiles: `PersonalityEngine` adds a familiarity rule (newcomer or regular) and a depth rule from the `experience` fact
- Profiles: the full update runs every `PROFILE_FULL_UPDATE_INTERVAL` messages (default 3, was 5)
- Prompts: a self-identity line ("ТАРС"/"TARS"/"Тарс*", including third-person mentions), a personalization line, and a capabilities line listing the usable commands (`/image` only when `IMAGE_GEN_ENABLED`, star charts only while starmap-service is online)

## 1.0.0

### Major Changes

- Conversation: LLM assistant for the group chat on Groq or OpenAI (`LLM_ENGINE`), switching to the other provider when the quota runs out
- Profiles: per-user adaptive profiles (behavioral averages, interests, notes) that shape the prompt
- Proactive: spontaneous posts on a schedule and a daily direct reply to a past message
- CubeSat: `/status` (telemetry) and `/photo` over MQTT
- Star charts: `/sky`, `/horizon`, `/skymap`, `/galaxy` over MQTT through starmap-service
- Commands: `/weather`, `/stats`, `/help` and `/image` (OpenAI image generation with a per-user daily quota)
- Startup: admins get a DM with the LLM engine, model, MQTT and proactive status
- Versioning: the `VERSION` file is the single source of the running version; `/status` shows it on every reply, including timeouts and errors

### Patch Changes

- Profiles: a full update whose `notes` came back as a JSON object no longer crashes the SQLite write and discards the reply; `notes` and `profile_update` are normalized and validated
