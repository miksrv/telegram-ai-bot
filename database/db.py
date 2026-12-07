"""
TARS database module.
All user profile logic is centralized.
"""

import json
import logging
import os
import random
import sqlite3
import time
from typing import Any, Dict, Optional

from config.settings import DB_PATH, PROFILE_EMA_ALPHA, PROFILE_MAX_INTERESTS

# ==========================================================
# DATABASE CONNECTION
# ==========================================================


def get_connection() -> sqlite3.Connection:
    """Opens and returns a new SQLite connection.

    WAL journaling lets readers run concurrently with a writer, which matters
    because several daemon threads (polling, proactive, cleanup, status/photo)
    touch the DB at once. journal_mode persists at the DB level; synchronous and
    busy_timeout are per-connection, so they are set on every open.
    """
    conn = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=30)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


# ==========================================================
# TABLE INITIALIZATION
# ==========================================================


def _init_db():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = get_connection()
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS user_profile (
                user_id INTEGER PRIMARY KEY,
                first_name TEXT DEFAULT '',
                last_name TEXT DEFAULT '',
                username TEXT DEFAULT '',
                message_count INTEGER DEFAULT 0,
                avg_offtopic REAL DEFAULT 0.0,
                avg_provocation REAL DEFAULT 0.0,
                avg_spam REAL DEFAULT 0.0,
                avg_rudeness REAL DEFAULT 0.0,
                avg_verbosity REAL DEFAULT 0.5,
                interests TEXT DEFAULT '',
                notes TEXT DEFAULT '',
                facts TEXT DEFAULT '',
                last_updated INTEGER,
                avg_friendliness REAL DEFAULT 0.0,
                mood TEXT DEFAULT '',
                mood_turns INTEGER DEFAULT 0,
                mood_at INTEGER DEFAULT 0,
                banned_at INTEGER DEFAULT 0
            );
        """
        )
        # Migration for pre-existing databases created before facts existed.
        existing_profile_cols = {row[1] for row in conn.execute("PRAGMA table_info(user_profile)")}
        if "facts" not in existing_profile_cols:
            conn.execute("ALTER TABLE user_profile ADD COLUMN facts TEXT DEFAULT ''")
        # Migration for databases created before the attitude fields (friendliness + short-term mood).
        for col, ddl in (
            ("avg_friendliness", "REAL DEFAULT 0.0"),
            ("mood", "TEXT DEFAULT ''"),
            ("mood_turns", "INTEGER DEFAULT 0"),
            ("mood_at", "INTEGER DEFAULT 0"),
            # Ban flag: 0 = not banned, otherwise the Unix time of the ban (see ban_user).
            ("banned_at", "INTEGER DEFAULT 0"),
        ):
            if col not in existing_profile_cols:
                conn.execute(f"ALTER TABLE user_profile ADD COLUMN {col} {ddl}")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS chat_memory (
                chat_id INTEGER PRIMARY KEY,
                last_access REAL,
                history_json TEXT
            );
        """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS messages (
                id                  INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id             INTEGER NOT NULL,
                user_id             INTEGER NOT NULL,
                telegram_message_id INTEGER NOT NULL,
                first_name          TEXT    DEFAULT '',
                username            TEXT    DEFAULT '',
                text                TEXT    NOT NULL,
                word_count          INTEGER NOT NULL,
                timestamp           INTEGER NOT NULL,
                replied_at          INTEGER NOT NULL DEFAULT 0
            );
        """
        )
        # Migration for pre-existing databases created before replied_at existed.
        existing_cols = {row[1] for row in conn.execute("PRAGMA table_info(messages)")}
        if "replied_at" not in existing_cols:
            conn.execute("ALTER TABLE messages ADD COLUMN replied_at INTEGER NOT NULL DEFAULT 0")
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_messages_chat_ts
            ON messages(chat_id, timestamp);
        """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS image_generation_usage (
                user_id    INTEGER NOT NULL,
                usage_date TEXT    NOT NULL,
                count      INTEGER DEFAULT 0,
                PRIMARY KEY (user_id, usage_date)
            );
        """
        )
        conn.commit()
    finally:
        conn.close()


_init_db()


# ==========================================================
# USER PROFILE OPERATIONS
# ==========================================================


def _parse_interests(raw: str) -> list:
    """Decodes the stored interests field.

    New rows store a JSON array; legacy rows used a comma-separated string.
    Both are accepted so old databases keep working without a migration.
    """
    if not raw:
        return []
    raw = raw.strip()
    try:
        value = json.loads(raw)
        if isinstance(value, list):
            return [str(x).strip() for x in value if str(x).strip()]
    except (json.JSONDecodeError, TypeError):
        pass
    return [s.strip() for s in raw.split(",") if s.strip()]


# Structured facts the model maintains via the "facts" field of a full-update
# response. Kept deliberately small; keys outside this set are dropped rather
# than stored, so a drifting model can't grow the profile unbounded.
FACTS_ALLOWED_KEYS = {"name", "location", "equipment", "experience", "topics"}


def _parse_facts(raw: str) -> Dict[str, Any]:
    """Decodes the stored structured-facts JSON. Never raises: a missing or
    malformed value (legacy empty string, corrupt JSON, non-dict) returns {}."""
    if not raw:
        return {}
    try:
        value = json.loads(raw)
        if isinstance(value, dict):
            return value
    except (json.JSONDecodeError, TypeError):
        pass
    return {}


def get_user_profile(user_id: int, identity: Dict[str, str] = None) -> Dict[str, Any]:
    """
    Returns a user profile dictionary.
    If there is no record, a default one is created.
    Optionally updates identity info (first_name, last_name, username).
    Each call opens and closes its own connection to avoid shared-cursor races.
    """
    conn = get_connection()
    try:
        cursor = conn.cursor()
        row = cursor.execute(
            """
            SELECT message_count, avg_offtopic, avg_provocation,
                   avg_spam, avg_rudeness, avg_verbosity,
                   interests, notes, first_name, last_name, username, facts,
                   avg_friendliness, mood, mood_turns, mood_at
            FROM user_profile WHERE user_id=?
                 """,
            (user_id,),
        ).fetchone()

        if not row:
            first_name = identity.get("first_name", "") if identity else ""
            last_name = identity.get("last_name", "") if identity else ""
            username = identity.get("username", "") if identity else ""

            cursor.execute(
                """
                INSERT INTO user_profile(user_id, first_name, last_name, username, last_updated)
                VALUES (?, ?, ?, ?, ?)
                """,
                (user_id, first_name, last_name, username, int(time.time())),
            )
            conn.commit()

            return {
                "message_count": 0,
                "avg_offtopic": 0.0,
                "avg_provocation": 0.0,
                "avg_spam": 0.0,
                "avg_rudeness": 0.0,
                "avg_verbosity": 0.5,
                "avg_friendliness": 0.0,
                "mood": "",
                "mood_turns": 0,
                "mood_at": 0,
                "interests": [],
                "notes": "",
                "facts": {},
                "first_name": first_name,
                "last_name": last_name,
                "username": username,
            }

        # Если identity передали, обновляем
        if identity:
            cursor.execute(
                """
                UPDATE user_profile
                SET first_name=?, last_name=?, username=?, last_updated=?
                WHERE user_id=?
                """,
                (
                    identity.get("first_name", ""),
                    identity.get("last_name", ""),
                    identity.get("username", ""),
                    int(time.time()),
                    user_id,
                ),
            )
            conn.commit()

        return {
            "message_count": row[0],
            "avg_offtopic": row[1],
            "avg_provocation": row[2],
            "avg_spam": row[3],
            "avg_rudeness": row[4],
            "avg_verbosity": row[5],
            "interests": _parse_interests(row[6]),
            "notes": row[7] or "",
            "first_name": row[8] or "",
            "last_name": row[9] or "",
            "username": row[10] or "",
            "facts": _parse_facts(row[11]),
            "avg_friendliness": row[12] or 0.0,
            "mood": row[13] or "",
            "mood_turns": row[14] or 0,
            "mood_at": row[15] or 0,
        }
    finally:
        conn.close()


def update_user_mood(user_id: int, mood: str, hold_turns: int):
    """Short-term mood: a non-empty `mood` (the tone of the user's latest message) is held for the
    next `hold_turns` replies (stamped with `mood_at`, so it also expires with time); an empty one
    counts the held mood down and clears it at zero."""
    with get_connection() as conn:
        if mood:
            conn.execute(
                "UPDATE user_profile SET mood = ?, mood_turns = ?, mood_at = ? WHERE user_id = ?",
                (mood, hold_turns, int(time.time()), user_id),
            )
        else:
            conn.execute(
                """
                UPDATE user_profile
                SET mood_turns = MAX(mood_turns - 1, 0),
                    mood = CASE WHEN mood_turns <= 1 THEN '' ELSE mood END
                WHERE user_id = ?
                """,
                (user_id,),
            )
        conn.commit()


def increment_message_count(user_id: int):
    """
    Increments the interaction counter for every bot response.
    Always called, independent of whether a profile update runs.
    This keeps message_count reliable for throttling logic.
    """
    with get_connection() as conn:
        conn.execute(
            "UPDATE user_profile SET message_count = message_count + 1, last_updated = ? WHERE user_id = ?",
            (int(time.time()), user_id),
        )
        conn.commit()


def update_user_profile(user_id: int, profile_update: Dict[str, Any]):
    """
    Updates the user profile behavioral averages using an exponential moving
    average (EMA): avg = alpha * sample + (1 - alpha) * avg.

    EMA is intentionally independent of message_count. Profile updates run only
    on a fraction of messages (first + every 5th), so a cumulative average keyed
    on message_count would shrink each new sample's weight ~5x too fast and
    freeze the profile. EMA keeps the profile responsive to recent behavior and
    self-corrects over time.

    message_count is NOT modified here — use increment_message_count() for that.
    profile_update = {
        "offtopic": float,
        "provocation": float,
        "spam": float,
        "rudeness": float,
        "verbosity": float,
        "interests": List[str]
    }
    """
    profile = get_user_profile(user_id)
    alpha = PROFILE_EMA_ALPHA

    def ema(previous: float, sample) -> float:
        # A malformed sample (null, a string) keeps the previous average instead of failing the update.
        try:
            return alpha * float(sample) + (1 - alpha) * previous
        except (TypeError, ValueError):
            return previous

    avg_offtopic = ema(profile["avg_offtopic"], profile_update.get("offtopic", 0))
    avg_provocation = ema(profile["avg_provocation"], profile_update.get("provocation", 0))
    avg_spam = ema(profile["avg_spam"], profile_update.get("spam", 0))
    avg_rudeness = ema(profile["avg_rudeness"], profile_update.get("rudeness", 0))
    avg_verbosity = ema(profile["avg_verbosity"], profile_update.get("verbosity", 0.5))
    avg_friendliness = ema(profile["avg_friendliness"], profile_update.get("friendliness", 0))

    # Merge interests newest-first with a stable dedup, capped at PROFILE_MAX_INTERESTS. Putting
    # incoming before existing means that when the cap is hit the OLDEST entries
    # are dropped, not the freshest — and order is deterministic (unlike a set).
    incoming_interests = profile_update.get("interests", [])
    if not isinstance(incoming_interests, list):
        logging.warning(f"Ignoring non-list interests in profile_update for user {user_id}: {incoming_interests!r}")
        incoming_interests = []

    seen = set()
    merged = []
    for item in list(incoming_interests) + list(profile["interests"]):
        key = str(item).strip()
        if key and key not in seen:
            seen.add(key)
            merged.append(key)
    merged = merged[:PROFILE_MAX_INTERESTS]
    interests_str = json.dumps(merged, ensure_ascii=False)

    with get_connection() as conn:
        conn.execute(
            """
            UPDATE user_profile
            SET avg_offtopic=?, avg_provocation=?, avg_spam=?,
                avg_rudeness=?, avg_verbosity=?, avg_friendliness=?, interests=?, last_updated=?
            WHERE user_id=?
        """,
            (
                avg_offtopic,
                avg_provocation,
                avg_spam,
                avg_rudeness,
                avg_verbosity,
                avg_friendliness,
                interests_str,
                int(time.time()),
                user_id,
            ),
        )
        conn.commit()


def update_user_notes(user_id: int, new_info: str):
    """
    Replaces notes entirely (LLM maintains summary)
    """
    with get_connection() as conn:
        cursor = conn.cursor()

        cursor.execute(
            """
            UPDATE user_profile
            SET notes=?, last_updated=?
            WHERE user_id=?
            """,
            (new_info, int(time.time()), user_id),
        )

        conn.commit()


def update_user_facts(user_id: int, facts_update: Dict[str, Any]) -> None:
    """
    Merges `facts_update` into the user's stored structured facts (JSON text).

    The model is asked to send only new/changed keys each turn (see the
    "facts" field of the full-update JSON contract), so this always merges
    rather than replaces: a key not present in `facts_update` keeps its
    previously stored value. A null/empty value (None, "", [], {}) for a key
    deletes it instead of storing an empty placeholder. Keys outside
    FACTS_ALLOWED_KEYS are silently dropped — defensive against model drift,
    mirrors how update_user_profile ignores a non-list interests value.
    """
    profile = get_user_profile(user_id)
    facts = dict(profile.get("facts") or {})

    for key, value in facts_update.items():
        if key not in FACTS_ALLOWED_KEYS:
            continue
        if value in (None, "", [], {}):
            facts.pop(key, None)
        elif isinstance(value, (str, int, float, list)):
            facts[key] = value
        else:
            logging.warning(f"Ignoring facts[{key}] of unexpected type for user {user_id}: {value!r}")

    facts_str = json.dumps(facts, ensure_ascii=False)
    with get_connection() as conn:
        conn.execute(
            "UPDATE user_profile SET facts=?, last_updated=? WHERE user_id=?",
            (facts_str, int(time.time()), user_id),
        )
        conn.commit()


def get_display_names(user_ids) -> Dict[int, str]:
    """
    Batched lookup of display names for a set of user IDs — one query instead
    of N per-turn lookups — used to label conversation history with real names
    (first_name, falling back to "@username") instead of "User#<id>".

    IDs with no stored profile are simply absent from the result; callers fall
    back to "User#<id>" themselves.
    """
    ids = [uid for uid in set(user_ids) if uid]
    if not ids:
        return {}

    conn = get_connection()
    try:
        placeholders = ",".join("?" for _ in ids)
        rows = conn.execute(
            f"SELECT user_id, first_name, username FROM user_profile WHERE user_id IN ({placeholders})",
            ids,
        ).fetchall()

        names: Dict[int, str] = {}
        for uid, first_name, username in rows:
            first_name = (first_name or "").strip()
            username = (username or "").strip()
            names[uid] = first_name or (f"@{username}" if username else f"User#{uid}")
        return names
    finally:
        conn.close()


# ==========================================================
# MEMORY PERSISTENCE
# ==========================================================


def flush_memory(chat_storage: dict):
    """
    Writes the current in-RAM MemoryManager state to SQLite so it
    survives restarts.  Called by the shutdown handler.
    """
    conn = get_connection()
    try:
        conn.execute("DELETE FROM chat_memory")
        for chat_id, data in chat_storage.items():
            conn.execute(
                "INSERT INTO chat_memory(chat_id, last_access, history_json) VALUES (?, ?, ?)",
                (chat_id, data["last_access"], json.dumps(list(data["history"]))),
            )

        conn.commit()
        logging.info(f"Memory flushed: {len(chat_storage)} chats")
    except Exception as e:
        logging.error(f"Failed to flush memory: {e}")
    finally:
        conn.close()


def load_memory() -> dict:
    """
    Reads persisted chat history from SQLite.
    Returns chat_data suitable for reconstructing MemoryManager storage.
    Returns an empty dict on any error.
    """
    chat_data: dict = {}
    conn = get_connection()
    try:
        for row in conn.execute("SELECT chat_id, last_access, history_json FROM chat_memory"):
            chat_id, last_access, history_json = row
            chat_data[chat_id] = {
                "last_access": last_access,
                "history": [tuple(e) for e in json.loads(history_json)],
            }

        logging.info(f"Memory loaded: {len(chat_data)} chats")
    except Exception as e:
        logging.error(f"Failed to load memory: {e}")
    finally:
        conn.close()

    return chat_data


# ==========================================================
# MESSAGES TABLE OPERATIONS
# ==========================================================


def save_message(
    chat_id: int,
    user_id: int,
    telegram_message_id: int,
    first_name: str,
    username: str,
    text: str,
):
    """Saves a qualifying text message for proactive context."""
    word_count = len(text.split())
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO messages(chat_id, user_id, telegram_message_id,
                                 first_name, username, text, word_count, timestamp)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
            (chat_id, user_id, telegram_message_id, first_name, username, text, word_count, int(time.time())),
        )
        conn.commit()


_NOT_BANNED_SQL = " AND user_id NOT IN (SELECT user_id FROM user_profile WHERE banned_at > 0)"


def _blocked_user_clause() -> tuple:
    """Returns (sql_fragment, params) excluding banned users' rows from a `messages` query. Rows saved
    before a ban stay in the table but never reach a prompt or a reply target."""
    return _NOT_BANNED_SQL, ()


def get_recent_messages(chat_id: int, limit: int) -> list:
    """
    Returns up to `limit` most recent messages for a chat, ordered oldest-first.
    Each row is a dict with keys: first_name, username, text.
    """
    conn = get_connection()
    try:
        clause, params = _blocked_user_clause()
        rows = conn.execute(
            f"""
            SELECT first_name, username, text
            FROM messages
            WHERE chat_id = ?{clause}
            ORDER BY timestamp DESC
            LIMIT ?
        """,
            (chat_id, *params, limit),
        ).fetchall()
        return [{"first_name": r[0], "username": r[1], "text": r[2]} for r in reversed(rows)]
    finally:
        conn.close()


def get_chat_messages_since(chat_id: int, since: int, limit: int, exclude_message_id: int = None) -> list:
    """
    Returns up to `limit` most recent chat messages with `timestamp > since`, oldest-first,
    as dicts with keys user_id, first_name, username, text. `exclude_message_id` (a Telegram
    message id) leaves out the message currently being answered, which the observe block has
    already saved.
    """
    if limit <= 0:
        return []
    conn = get_connection()
    try:
        clause, params = _blocked_user_clause()
        rows = conn.execute(
            f"""
            SELECT user_id, first_name, username, text
            FROM messages
            WHERE chat_id = ? AND timestamp > ? AND telegram_message_id != ?{clause}
            ORDER BY timestamp DESC, id DESC
            LIMIT ?
        """,
            (chat_id, int(since), exclude_message_id if exclude_message_id is not None else -1, *params, limit),
        ).fetchall()
        return [{"user_id": r[0], "first_name": r[1], "username": r[2], "text": r[3]} for r in reversed(rows)]
    finally:
        conn.close()


def get_recent_user_messages(chat_id: int, user_id: int, limit: int, exclude_message_id: int = None) -> list:
    """
    Returns up to `limit` most recent messages from a single user in a chat,
    ordered oldest-first — a DB supplement for the per-user "earlier messages"
    background block when the in-RAM memory deque doesn't hold enough of this
    user's own turns. Only populated for chats observed via PROACTIVE_CHAT_IDS
    (see the observe block in handlers/message_handler.py). `exclude_message_id`
    (a Telegram message id) leaves out the message currently being answered, which
    the observe block saves before the bot replies.
    """
    if limit <= 0:
        return []
    conn = get_connection()
    try:
        clause, params = _blocked_user_clause()
        rows = conn.execute(
            f"""
            SELECT text
            FROM messages
            WHERE chat_id = ? AND user_id = ? AND telegram_message_id != ?{clause}
            ORDER BY timestamp DESC
            LIMIT ?
        """,
            (chat_id, user_id, exclude_message_id if exclude_message_id is not None else -1, *params, limit),
        ).fetchall()
        return [r[0] for r in reversed(rows)]
    finally:
        conn.close()


def get_latest_message_timestamp(chat_id: int) -> int:
    """Returns the Unix timestamp of the most recent user message in the chat, or 0 if none."""
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT timestamp FROM messages WHERE chat_id=? ORDER BY timestamp DESC LIMIT 1", (chat_id,)
        ).fetchone()
        return row[0] if row else 0
    finally:
        conn.close()


def get_reply_candidate(chat_id: int, min_word_count: int, pool_size: int = 30) -> Optional[Dict[str, Any]]:
    """
    Picks a message eligible for the proactive direct reply feature.

    Selection is pure SQL/Python — no LLM call is spent choosing a target, so the
    single subsequent API call is spent entirely on generating the reply text.
    Candidates must meet `min_word_count` (screens out too-short messages) and not
    have been used for a reply before (`replied_at = 0`); photo messages never
    qualify since the `messages` table only ever stores content_type == "text" rows.
    One is picked at random from the most recent `pool_size` qualifying rows so the
    same message isn't always chosen deterministically.

    Returns a dict with id, telegram_message_id, first_name, username, text, or
    None if no qualifying candidate exists.
    """
    conn = get_connection()
    try:
        blocked_clause, blocked = _blocked_user_clause()
        rows = conn.execute(
            f"""
            SELECT id, telegram_message_id, first_name, username, text
            FROM messages
            WHERE chat_id = ? AND word_count >= ? AND replied_at = 0{blocked_clause}
            ORDER BY timestamp DESC
            LIMIT ?
            """,
            (chat_id, min_word_count, *blocked, pool_size),
        ).fetchall()
        if not rows:
            return None

        row = random.choice(rows)
        return {
            "id": row[0],
            "telegram_message_id": row[1],
            "first_name": row[2],
            "username": row[3],
            "text": row[4],
        }
    finally:
        conn.close()


def mark_message_replied(message_id: int):
    """Marks a message as used for a proactive direct reply so it is never picked again."""
    with get_connection() as conn:
        conn.execute("UPDATE messages SET replied_at = ? WHERE id = ?", (int(time.time()), message_id))
        conn.commit()


def purge_expired_messages(ttl_seconds: int) -> int:
    """Deletes messages older than ttl_seconds. Returns the number of rows deleted."""
    cutoff = int(time.time()) - ttl_seconds
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM messages WHERE timestamp < ?", (cutoff,))
        conn.commit()
        return cursor.rowcount


def ensure_user_profile_exists(
    user_id: int,
    first_name: str,
    last_name: str,
    username: str,
):
    """
    Inserts a default user_profile row if none exists.
    Uses INSERT OR IGNORE — zero-cost no-op on duplicate. No LLM involved.
    """
    with get_connection() as conn:
        conn.execute(
            """
            INSERT OR IGNORE INTO user_profile(user_id, first_name, last_name, username, last_updated)
            VALUES (?, ?, ?, ?, ?)
        """,
            (user_id, first_name, last_name, username, int(time.time())),
        )
        conn.commit()


# ==========================================================
# BANS
# ==========================================================


def is_user_banned(user_id: int) -> bool:
    """True if the user is banned. Checked on every incoming message (the gate in
    services/telegram_service.py), so it is a single primary-key lookup."""
    conn = get_connection()
    try:
        row = conn.execute("SELECT banned_at FROM user_profile WHERE user_id = ?", (user_id,)).fetchone()
        return bool(row and row[0])
    finally:
        conn.close()


def get_banned_among(user_ids) -> set:
    """The banned users among `user_ids`, in one query. Used to drop a banned user's turns from the
    in-RAM chat memory, which still holds what they wrote before the ban."""
    ids = [uid for uid in set(user_ids) if uid]
    if not ids:
        return set()
    conn = get_connection()
    try:
        placeholders = ",".join("?" for _ in ids)
        rows = conn.execute(
            f"SELECT user_id FROM user_profile WHERE banned_at > 0 AND user_id IN ({placeholders})", ids
        ).fetchall()
        return {r[0] for r in rows}
    finally:
        conn.close()


def ban_user(user_id: int) -> bool:
    """Bans a user by Telegram ID, creating a bare profile row if the bot has never seen them.
    Returns False if they were already banned."""
    now = int(time.time())
    with get_connection() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO user_profile(user_id, last_updated) VALUES (?, ?)",
            (user_id, now),
        )
        cursor = conn.execute(
            "UPDATE user_profile SET banned_at = ? WHERE user_id = ? AND COALESCE(banned_at, 0) = 0",
            (now, user_id),
        )
        conn.commit()
        return cursor.rowcount > 0


def unban_user(user_id: int) -> bool:
    """Lifts a ban. Returns False if the user was not banned."""
    with get_connection() as conn:
        cursor = conn.execute("UPDATE user_profile SET banned_at = 0 WHERE user_id = ? AND banned_at > 0", (user_id,))
        conn.commit()
        return cursor.rowcount > 0


def get_banned_users() -> list:
    """Banned users, most recent ban first: dicts with user_id, first_name, username, banned_at."""
    conn = get_connection()
    try:
        rows = conn.execute(
            """
            SELECT user_id, first_name, username, banned_at
            FROM user_profile WHERE banned_at > 0
            ORDER BY banned_at DESC
        """
        ).fetchall()
        return [{"user_id": r[0], "first_name": r[1] or "", "username": r[2] or "", "banned_at": r[3]} for r in rows]
    finally:
        conn.close()


def find_users_by_username(username: str) -> list:
    """Profiles whose Telegram username matches (case-insensitive, without "@"). Usernames are only
    known for people who wrote where the bot sees it; Telegram itself offers bots no lookup.
    More than one row is possible when a username moved to another account."""
    username = username.strip().lstrip("@")
    if not username:
        return []
    conn = get_connection()
    try:
        rows = conn.execute(
            """
            SELECT user_id, first_name, username, banned_at
            FROM user_profile WHERE username = ? COLLATE NOCASE
            ORDER BY last_updated DESC
        """,
            (username,),
        ).fetchall()
        return [{"user_id": r[0], "first_name": r[1] or "", "username": r[2] or "", "banned_at": r[3]} for r in rows]
    finally:
        conn.close()


# ==========================================================
# IMAGE GENERATION USAGE (/image daily quota)
# ==========================================================


def _today_utc() -> str:
    return time.strftime("%Y-%m-%d", time.gmtime())


def get_image_usage_count(user_id: int) -> int:
    """Returns today's (UTC) image-generation count for the user, 0 if no row yet."""
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT count FROM image_generation_usage WHERE user_id = ? AND usage_date = ?",
            (user_id, _today_utc()),
        ).fetchone()
        return row[0] if row else 0
    finally:
        conn.close()


def increment_image_usage(user_id: int) -> None:
    """Upserts today's (UTC) usage row, incrementing the count by one.

    Only call this after a successful generation — never on failure, so a
    failed attempt doesn't consume the user's daily quota.

    Kept around for tests/callers that want an unconditional increment; the
    handler's actual gating decision goes through try_reserve_image_slot()
    below, which is atomic against the daily cap.
    """
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO image_generation_usage(user_id, usage_date, count)
            VALUES (?, ?, 1)
            ON CONFLICT(user_id, usage_date) DO UPDATE SET count = count + 1
            """,
            (user_id, _today_utc()),
        )
        conn.commit()


def try_reserve_image_slot(user_id: int, max_per_day: int) -> bool:
    """Atomically checks-and-reserves one of today's (UTC) image-generation slots.

    This replaces a separate "read count, compare, call OpenAI, then write"
    sequence — which is a check-then-act race across two worker threads — with
    a single conditional upsert. The UPDATE branch only fires (and increments
    the stored count) when the existing row is still under max_per_day; SQLite
    reports whether it fired via cursor.rowcount, and it serializes correctly
    across connections/threads via its own locking (WAL + busy_timeout, see
    get_connection()), not a Python-level lock.

    Returns True if a slot was reserved (caller should proceed and call
    OpenAI), False if the daily cap has already been reached (caller must not
    call OpenAI and should tell the user the limit is reached).
    """
    with get_connection() as conn:
        cursor = conn.execute(
            """
            INSERT INTO image_generation_usage(user_id, usage_date, count)
            VALUES (?, ?, 1)
            ON CONFLICT(user_id, usage_date) DO UPDATE SET count = count + 1
            WHERE image_generation_usage.count < ?
            """,
            (user_id, _today_utc(), max_per_day),
        )
        conn.commit()
        return cursor.rowcount > 0


def release_image_usage(user_id: int) -> None:
    """Releases a previously reserved slot (decrements today's count by one).

    Call this when a reserved generation ultimately fails (the OpenAI call
    itself raises), so a failed attempt doesn't cost the user's daily quota.
    Never call it after a failed delivery (send_photo) following a successful
    generation — that slot is deliberately left consumed (see image_handler.py).
    Clamped at 0 so it can never go negative.
    """
    with get_connection() as conn:
        conn.execute(
            """
            UPDATE image_generation_usage
            SET count = MAX(count - 1, 0)
            WHERE user_id = ? AND usage_date = ?
            """,
            (user_id, _today_utc()),
        )
        conn.commit()


# ==========================================================
# STATISTICS
# ==========================================================


def get_db_stats() -> Dict[str, Any]:
    """
    Returns aggregate statistics across the database for the /stats command.

    Keys:
        users               total user profiles known to the bot
        interactions        total bot replies served (sum of message_count)
        stored_messages     observed messages currently kept for proactive context
        observed_chats      distinct chats with stored messages
        oldest_message_ts   Unix timestamp of the oldest stored message (0 if none)
        newest_message_ts   Unix timestamp of the newest stored message (0 if none)
    """
    conn = get_connection()
    try:
        users = conn.execute("SELECT COUNT(*) FROM user_profile").fetchone()[0]
        interactions = conn.execute("SELECT COALESCE(SUM(message_count), 0) FROM user_profile").fetchone()[0]
        stored_messages = conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        observed_chats = conn.execute("SELECT COUNT(DISTINCT chat_id) FROM messages").fetchone()[0]
        bounds = conn.execute("SELECT MIN(timestamp), MAX(timestamp) FROM messages").fetchone()
        return {
            "users": users,
            "interactions": interactions,
            "stored_messages": stored_messages,
            "observed_chats": observed_chats,
            "oldest_message_ts": bounds[0] or 0,
            "newest_message_ts": bounds[1] or 0,
        }
    finally:
        conn.close()


# ==========================================================
# CLEANUP
# ==========================================================


def close_connection():
    """No-op — connections are now opened and closed per-operation."""
    pass
