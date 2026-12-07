import logging
import os
from typing import Set

from dotenv import load_dotenv

# Load environment variables from .env file
load_dotenv()


# --------------------------------------------------
# Helpers
# --------------------------------------------------


def require_env(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"ENV variable {name} is not set")
    return value


def parse_chat_ids(raw: str, name: str = "ALLOWED_CHAT_IDS", strict: bool = False) -> Set[int]:
    """Parses a comma-separated ID list. Malformed input is logged and yields an empty set, or raises if strict."""
    try:
        return {int(x.strip()) for x in raw.split(",") if x.strip()}
    except ValueError:
        if strict:
            raise RuntimeError(f"ENV variable {name} must be comma-separated numeric IDs, got {raw!r}") from None
        logging.error("Invalid %s format", name)
        return set()


# --------------------------------------------------
# Environment Variables
# --------------------------------------------------

BOT_TOKEN = require_env("BOT_TOKEN")
WEATHER_API_KEY = require_env("WEATHER_API_KEY")
ALLOWED_CHAT_IDS = parse_chat_ids(require_env("ALLOWED_CHAT_IDS"))
ADMIN_IDS = parse_chat_ids(require_env("ADMIN_IDS"), "ADMIN_IDS")
# Users the bot completely ignores (optional, comma-separated numeric Telegram user IDs).
# Bans used to be a BLOCKED_USER_IDS list here; they now live in the database (user_profile.banned_at,
# managed with /ban and /unban). Warn so a leftover entry is not mistaken for an active ban.
if os.getenv("BLOCKED_USER_IDS", "").strip():
    logging.warning("BLOCKED_USER_IDS is no longer used: bans are stored in the database, use /ban in a DM")

# --------------------------------------------------
# LLM Engine
# --------------------------------------------------
# Selects which cloud LLM core/llm powers the bot with. Only the API key for
# the active engine is required; the other provider's key may be left blank.
# Add a new provider by adding a file under core/llm/ implementing
# LLMProvider and registering it in core/llm/engine.py's _PROVIDERS dict.

LLM_ENGINE = os.getenv("LLM_ENGINE", "groq").strip().lower()

GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")

if LLM_ENGINE not in ("groq", "openai"):
    raise RuntimeError(f"Unknown LLM_ENGINE '{LLM_ENGINE}', expected 'groq' or 'openai'")
if LLM_ENGINE == "groq" and not GROQ_API_KEY:
    raise RuntimeError("LLM_ENGINE=groq requires GROQ_API_KEY to be set")
if LLM_ENGINE == "openai" and not OPENAI_API_KEY:
    raise RuntimeError("LLM_ENGINE=openai requires OPENAI_API_KEY to be set")

GROQ_MODEL_TEXT = os.getenv("GROQ_MODEL_TEXT", "llama-3.3-70b-versatile")
GROQ_MODEL_VISION = os.getenv("GROQ_MODEL_VISION", "meta-llama/llama-4-scout-17b-16e-instruct")
OPENAI_MODEL_TEXT = os.getenv("OPENAI_MODEL_TEXT", "gpt-6-luna")
OPENAI_MODEL_VISION = os.getenv("OPENAI_MODEL_VISION", "gpt-6-luna")
# Only sent to reasoning models (gpt-6*). "none" keeps custom temperature/top_p
# working and bills no reasoning tokens; other values: low/medium/high/xhigh.
OPENAI_REASONING_EFFORT = os.getenv("OPENAI_REASONING_EFFORT", "none").strip().lower()
if OPENAI_REASONING_EFFORT not in ("none", "low", "medium", "high", "xhigh"):
    raise RuntimeError(
        f"Unknown OPENAI_REASONING_EFFORT '{OPENAI_REASONING_EFFORT}', expected none/low/medium/high/xhigh"
    )

# --------------------------------------------------
# Paths
# --------------------------------------------------

BASE_DIR = os.path.dirname(os.path.dirname(__file__))

# --------------------------------------------------
# Image generation (/image)
# --------------------------------------------------
# Always goes straight to OpenAI's Images API regardless of LLM_ENGINE — this
# is a separate API surface from chat completions, not routed through
# core/llm/engine.py's provider registry.

IMAGE_GEN_ENABLED = os.getenv("IMAGE_GEN_ENABLED", "true").lower() == "true"
IMAGE_GEN_MODEL = os.getenv("IMAGE_GEN_MODEL", "gpt-image-2.6-sunburst")
IMAGE_GEN_MAX_PER_DAY = int(os.getenv("IMAGE_GEN_MAX_PER_DAY", "5"))
IMAGE_GEN_SIZE = os.getenv("IMAGE_GEN_SIZE", "1024x1024")

# Independent of LLM_ENGINE==openai above: either reason requires the same key.
if IMAGE_GEN_ENABLED and not OPENAI_API_KEY:
    raise RuntimeError("IMAGE_GEN_ENABLED=true requires OPENAI_API_KEY to be set")

# --------------------------------------------------
# Limits / Behavior
# --------------------------------------------------

MAX_INPUT_CHARS = 1500
MAX_CONTEXT_MESSAGES = 10
MEMORY_LIMIT = 50
MEMORY_TTL_SECONDS = 3600 * 24

# Weight of the freshest sample in the behavioral profile's exponential
# moving average (0..1). Higher = more reactive to recent behavior.
PROFILE_EMA_ALPHA = float(os.getenv("PROFILE_EMA_ALPHA", "0.3"))

# --------------------------------------------------
# Personalization
# --------------------------------------------------
# How often (in bot responses) the full profile_update/notes/facts turn runs,
# in addition to always on the first message (message_count == 0).
PROFILE_FULL_UPDATE_INTERVAL = int(os.getenv("PROFILE_FULL_UPDATE_INTERVAL", "3"))

# Up to how many of the current user's own earlier messages (outside the
# rolling MAX_CONTEXT_MESSAGES window) are surfaced as a background block in
# the system prompt. Kept small and char-truncated for token economy.
PERSONALIZATION_EARLIER_MESSAGES_COUNT = int(os.getenv("PERSONALIZATION_EARLIER_MESSAGES_COUNT", "3"))
PERSONALIZATION_EARLIER_MESSAGE_CHARS = int(os.getenv("PERSONALIZATION_EARLIER_MESSAGE_CHARS", "150"))

# Group context: when the bot is addressed in a group, up to this many of the latest
# ordinary chat messages (from the `messages` table, so only PROACTIVE_CHAT_IDS chats)
# written since the bot's last reply are shown right before the user's message, so the
# bot knows what people were discussing. Never older than GROUP_CONTEXT_MAX_AGE_SECONDS.
# 0 disables it.
GROUP_CONTEXT_MESSAGES = int(os.getenv("GROUP_CONTEXT_MESSAGES", "6"))
GROUP_CONTEXT_MESSAGE_CHARS = int(os.getenv("GROUP_CONTEXT_MESSAGE_CHARS", "200"))
GROUP_CONTEXT_MAX_AGE_SECONDS = int(os.getenv("GROUP_CONTEXT_MAX_AGE_SECONDS", str(3 * 3600)))

# Caps on what the model keeps about a person (it tends to grow both without bound).
PROFILE_MAX_INTERESTS = int(os.getenv("PROFILE_MAX_INTERESTS", "10"))
PROFILE_NOTES_MAX_CHARS = int(os.getenv("PROFILE_NOTES_MAX_CHARS", "400"))

# --------------------------------------------
# Additional rate limit parameters
# (can be moved to settings later)
# --------------------------------------------

RATE_LIMIT_COUNT = 2
RATE_LIMIT_WINDOW = 60
RATE_LIMIT_PENALTY = 180
USER_COOLDOWN_SECONDS = 10

# --------------------------------------------------
# MQTT Settings
# --------------------------------------------------

MQTT_BROKER = "localhost"
MQTT_PORT = 1883
MQTT_KEEPALIVE = 60

# --------------------------------------------------
# Starmap service (MQTT star-chart generation)
# --------------------------------------------------
# Shared MQTT contract with the starmap-service repository (its API.md is the
# single source of truth). The bot publishes render requests and receives a
# `queued` acknowledgement followed by a final `ok`/`error` reply, plus a
# retained availability status on STARMAP_STATUS_TOPIC.

STARMAP_COMMAND_TOPIC = "starmap/command"
STARMAP_RESULT_TOPIC = "starmap/result"
STARMAP_STATUS_TOPIC = "starmap/status"

# Total time to wait for a finished chart (queued ack + render). The service
# targets ~90–120s on the Raspberry Pi, so allow a generous margin.
STARMAP_MAX_WAIT = int(os.getenv("STARMAP_MAX_WAIT", "120"))

# Directory the starmap-service writes rendered charts into, shared with the
# bot host. `image_path` values in starmap results are validated against this
# directory (realpath + prefix check) before being read, so a compromised
# service or broker cannot point the bot at arbitrary host files. When unset,
# file reads are disabled and only the base64 fallback is used.
STARMAP_IMAGE_DIR = os.getenv("STARMAP_IMAGE_DIR", "")

# When true, the bot deletes the rendered chart file from STARMAP_IMAGE_DIR after
# it has been successfully delivered to Telegram, so charts don't accumulate on
# disk. Only applies to the `file` mode (image_path); the base64 fallback has no
# file to remove. Deletion is best-effort and only the file that was just sent is
# removed (path already validated against STARMAP_IMAGE_DIR). (default: false)
STARMAP_DELETE_AFTER_SEND = os.getenv("STARMAP_DELETE_AFTER_SEND", "false").lower() == "true"

# --------------------------------------------------
# Database
# --------------------------------------------------

# Overridable mainly so the test suite never writes into the real data/ database.
DB_PATH = os.getenv("DB_PATH") or os.path.join(BASE_DIR, "data", "tars_user_profiles.db")

# --------------------------------------------------
# Versioning
# --------------------------------------------------
# Single source of truth is the VERSION file at the repo root (see "Versioning
# & Releases" in CLAUDE.md). Read once at import time; a missing file (e.g. a
# packaging mistake) falls back to "unknown" rather than crashing the bot.


def _read_version() -> str:
    try:
        with open(os.path.join(BASE_DIR, "VERSION"), encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return "unknown"


BOT_VERSION = _read_version()

# --------------------------------------------------
# Allowed shell commands
# --------------------------------------------------

ALLOWED_COMMANDS = {"status": True}

# --------------------------------------------------
# Proactive Engagement
# --------------------------------------------------

PROACTIVE_ENABLED = os.getenv("PROACTIVE_ENABLED", "true").lower() == "true"
_proactive_parsed = parse_chat_ids(os.getenv("PROACTIVE_CHAT_IDS", ""), "PROACTIVE_CHAT_IDS")
PROACTIVE_CHAT_IDS = _proactive_parsed & ALLOWED_CHAT_IDS
_dropped = _proactive_parsed - ALLOWED_CHAT_IDS
if _dropped:
    logging.warning("Proactive chat IDs not in ALLOWED_CHAT_IDS (ignored): %s", _dropped)
PROACTIVE_MAX_PER_DAY = int(os.getenv("PROACTIVE_MAX_PER_DAY", "2"))
PROACTIVE_MIN_GAP_SECONDS = int(os.getenv("PROACTIVE_MIN_GAP_SECONDS", "3600"))
PROACTIVE_NEXT_MIN_SECONDS = int(os.getenv("PROACTIVE_NEXT_MIN_SECONDS", "7200"))
PROACTIVE_NEXT_MAX_SECONDS = int(os.getenv("PROACTIVE_NEXT_MAX_SECONDS", "14400"))
PROACTIVE_CONTEXT_MESSAGES = int(os.getenv("PROACTIVE_CONTEXT_MESSAGES", "25"))
PROACTIVE_MIN_CONTEXT_MESSAGES = int(os.getenv("PROACTIVE_MIN_CONTEXT_MESSAGES", "10"))
PROACTIVE_MIN_WORD_COUNT = int(os.getenv("PROACTIVE_MIN_WORD_COUNT", "3"))
PROACTIVE_MIN_CHAR_COUNT = int(os.getenv("PROACTIVE_MIN_CHAR_COUNT", "15"))

# Direct replies to specific past messages (in addition to the general
# proactive posts above), up to PROACTIVE_REPLY_MAX_PER_DAY per chat per day. Target selection happens in Python/SQL, not
# via the LLM, so only one API call (the reply itself) is ever spent on it.
PROACTIVE_REPLY_ENABLED = os.getenv("PROACTIVE_REPLY_ENABLED", "true").lower() == "true"
PROACTIVE_REPLY_MAX_PER_DAY = int(os.getenv("PROACTIVE_REPLY_MAX_PER_DAY", "4"))
# Minimum word count for a message to qualify as a reply target — deliberately
# higher than PROACTIVE_MIN_WORD_COUNT so a two-word message is never picked.
PROACTIVE_REPLY_MIN_WORD_COUNT = int(os.getenv("PROACTIVE_REPLY_MIN_WORD_COUNT", "8"))
# Random delay window (from UTC midnight) before the day's first reply becomes
# eligible to fire, so it doesn't always land right after the day resets.
# Later replies the same day are spaced by PROACTIVE_NEXT_MIN/MAX_SECONDS.
PROACTIVE_REPLY_MIN_DELAY_SECONDS = int(os.getenv("PROACTIVE_REPLY_MIN_DELAY_SECONDS", "3600"))
PROACTIVE_REPLY_MAX_DELAY_SECONDS = int(os.getenv("PROACTIVE_REPLY_MAX_DELAY_SECONDS", "43200"))

# --------------------------------------------------
# Message reactions (no LLM)
# --------------------------------------------------
# The bot occasionally reacts to ordinary chat messages with an emoji, chosen by
# keyword matching (core/reactions.py). Master toggle, probabilities and a
# per-chat minimum gap keep it rare.

REACTIONS_ENABLED = os.getenv("REACTIONS_ENABLED", "true").lower() == "true"
REACTIONS_KEYWORD_PROBABILITY = float(os.getenv("REACTIONS_KEYWORD_PROBABILITY", "0.15"))
REACTIONS_RANDOM_PROBABILITY = float(os.getenv("REACTIONS_RANDOM_PROBABILITY", "0.02"))
REACTIONS_MIN_GAP_SECONDS = int(os.getenv("REACTIONS_MIN_GAP_SECONDS", "600"))

MESSAGE_TTL_SECONDS = int(os.getenv("MESSAGE_TTL_SECONDS", "86400"))
CLEANUP_LOOP_INTERVAL_SECONDS = int(os.getenv("CLEANUP_LOOP_INTERVAL_SECONDS", "1800"))
PROACTIVE_LOOP_INTERVAL_SECONDS = int(os.getenv("PROACTIVE_LOOP_INTERVAL_SECONDS", "600"))
