"""Bans stored in the database: the gate check, exclusion from stored-message reads, /ban and /unban."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from config.settings import parse_chat_ids
from database import db
from database.db import ban_user, get_reply_candidate, is_user_banned, save_message, unban_user
from handlers import ban_handler, message_handler
from utils import blocklist


@pytest.fixture(autouse=True)
def temp_db(tmp_path, monkeypatch):
    """Isolated SQLite file so reruns never see rows (or bans) left by earlier runs."""
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "test.db"))
    db._init_db()


def _msg(user_id):
    return SimpleNamespace(from_user=SimpleNamespace(id=user_id))


# --------------------------------------------------
# Storage and the gate
# --------------------------------------------------


def test_ban_and_unban_round_trip():
    assert is_user_banned(111) is False
    assert ban_user(111) is True  # creates a bare profile for a never-seen user
    assert is_user_banned(111) is True
    assert ban_user(111) is False  # already banned
    assert [u["user_id"] for u in db.get_banned_users()] == [111]
    assert unban_user(111) is True
    assert unban_user(111) is False
    assert is_user_banned(111) is False
    assert db.get_banned_users() == []


def test_ban_keeps_existing_profile():
    db.ensure_user_profile_exists(222, "Иван", "", "ivan")
    db.increment_message_count(222)
    ban_user(222)
    profile = db.get_user_profile(222)
    assert profile["first_name"] == "Иван"
    assert profile["message_count"] == 1


def test_banned_column_added_to_existing_database(tmp_path, monkeypatch):
    import sqlite3

    path = str(tmp_path / "old.db")
    with sqlite3.connect(path) as conn:
        # A profile table from before banned_at existed.
        conn.execute(
            "CREATE TABLE user_profile (user_id INTEGER PRIMARY KEY, first_name TEXT, username TEXT, last_updated INTEGER)"
        )
        conn.execute("INSERT INTO user_profile VALUES (5, 'Old', 'old', 0)")
    monkeypatch.setattr(db, "DB_PATH", path)
    db._init_db()
    assert is_user_banned(5) is False
    assert ban_user(5) is True


def test_gate_blocks_banned_user_only():
    ban_user(111)
    assert blocklist.is_blocked_user(_msg(111)) is True
    assert blocklist.is_blocked_user(_msg(222)) is False


@pytest.mark.parametrize("message", [SimpleNamespace(from_user=None), SimpleNamespace()])
def test_message_without_sender_is_not_blocked(message):
    assert blocklist.is_blocked_user(message) is False


def test_gate_lets_messages_through_when_db_fails(monkeypatch):
    def boom(_user_id):
        raise RuntimeError("db down")

    monkeypatch.setattr(blocklist, "is_user_banned", boom)
    assert blocklist.is_blocked_user(_msg(111)) is False


def test_find_users_by_username_is_case_insensitive():
    db.ensure_user_profile_exists(333, "Анна", "", "AnnaSky")
    assert [u["user_id"] for u in db.find_users_by_username("@annasky")] == [333]
    assert db.find_users_by_username("@") == []
    assert db.find_users_by_username("nobody") == []


# --------------------------------------------------
# Stored messages of banned users never reach prompts or reply targets
# --------------------------------------------------


def test_reply_candidate_skips_banned_user():
    chat_id = -9_000_201
    save_message(chat_id, 9_000_011, 1, "Bad", "bad", "это достаточно длинное сообщение от заблокированного")
    save_message(chat_id, 9_000_012, 2, "Ok", "ok", "это достаточно длинное сообщение от обычного юзера")
    ban_user(9_000_011)
    for _ in range(10):
        candidate = get_reply_candidate(chat_id, min_word_count=6)
        assert candidate is not None
        assert candidate["telegram_message_id"] == 2


def test_reply_candidate_none_when_only_banned_user():
    chat_id = -9_000_202
    save_message(chat_id, 9_000_013, 1, "Bad", "bad", "это достаточно длинное сообщение от заблокированного")
    ban_user(9_000_013)
    assert get_reply_candidate(chat_id, min_word_count=6) is None


def test_recent_messages_skip_banned_user():
    chat_id = -9_000_203
    save_message(chat_id, 9_000_021, 1, "Bad", "bad", "сообщение заблокированного")
    save_message(chat_id, 9_000_022, 2, "Ok", "ok", "сообщение обычного")
    ban_user(9_000_021)
    assert [m["text"] for m in db.get_recent_messages(chat_id, 10)] == ["сообщение обычного"]
    assert db.get_recent_user_messages(chat_id, 9_000_021, 10) == []
    assert db.get_recent_user_messages(chat_id, 9_000_022, 10) == ["сообщение обычного"]
    assert [m["text"] for m in db.get_chat_messages_since(chat_id, 0, 10)] == ["сообщение обычного"]


def test_chat_window_drops_banned_user_turns():
    """Chat memory still holds what a user wrote before the ban; neither it nor the bot's answer
    to it (stored under the same user_id) reaches the prompt."""
    from core.brain import TARSBrain

    ban_user(9_000_031)
    window = [
        (9_000_031, "user", "слова забаненного"),
        (9_000_031, "assistant", "ответ забаненному"),
        (9_000_032, "user", "обычный вопрос"),
        (9_000_032, "assistant", "обычный ответ"),
        (0, "assistant", "проактивный пост"),
    ]
    assert TARSBrain._without_banned(window) == window[2:]
    assert db.get_banned_among({9_000_031, 9_000_032, 0}) == {9_000_031}


def test_chat_window_kept_when_ban_lookup_fails(monkeypatch):
    from core import brain as brain_module

    def boom(_ids):
        raise RuntimeError("db down")

    monkeypatch.setattr(brain_module, "db_get_banned_among", boom)
    window = [(1, "user", "a"), (1, "assistant", "b")]
    assert brain_module.TARSBrain._without_banned(window) == window


def test_quoted_text_dropped_for_banned_author():
    ban_user(111)
    quoted = SimpleNamespace(from_user=SimpleNamespace(id=111), text="секрет", caption=None)
    assert message_handler._quoted_text(quoted) is None


def test_quoted_text_kept_for_other_author():
    quoted = SimpleNamespace(from_user=SimpleNamespace(id=222), text="привет", caption=None)
    assert message_handler._quoted_text(quoted) == "привет"


def test_id_lists_still_parse():
    assert parse_chat_ids("1, 2,,3") == {1, 2, 3}
    assert parse_chat_ids("") == set()
    assert parse_chat_ids("111,abc", "ADMIN_IDS") == set()
    with pytest.raises(RuntimeError, match="ADMIN_IDS"):
        parse_chat_ids("111,abc", "ADMIN_IDS", strict=True)


# --------------------------------------------------
# /ban and /unban
# --------------------------------------------------

ADMIN = 900


@pytest.fixture
def bot(monkeypatch):
    monkeypatch.setattr(ban_handler, "ADMIN_IDS", {ADMIN})
    bot = MagicMock()
    bot.bot_id = 1
    return bot


def _cmd(text, user_id=ADMIN, chat_type="private"):
    return SimpleNamespace(text=text, from_user=SimpleNamespace(id=user_id), chat=SimpleNamespace(type=chat_type))


def _reply(bot) -> str:
    return bot.reply_to.call_args[0][1]


def test_ban_by_username_bans_by_id(bot):
    db.ensure_user_profile_exists(4242, "Тролль", "", "troll")
    ban_handler.handle_ban(bot, _cmd("/ban @Troll"))
    assert is_user_banned(4242) is True
    assert "Забанен: Тролль (@troll, ID 4242)" in _reply(bot)


def test_ban_by_numeric_id_for_unknown_user(bot):
    ban_handler.handle_ban(bot, _cmd("/ban 818080915"))
    assert is_user_banned(818080915) is True


def test_ban_unknown_username_explains_and_bans_nobody(bot):
    ban_handler.handle_ban(bot, _cmd("/ban @ghost"))
    assert "Не знаю пользователя @ghost" in _reply(bot)
    assert db.get_banned_users() == []


def test_ban_ambiguous_username_asks_for_id(bot):
    db.ensure_user_profile_exists(1001, "Старый", "", "nick")
    db.ensure_user_profile_exists(1002, "Новый", "", "Nick")
    ban_handler.handle_ban(bot, _cmd("/ban @nick"))
    assert "укажите ID" in _reply(bot)
    assert db.get_banned_users() == []


def test_admins_and_bot_cannot_be_banned(bot):
    ban_handler.handle_ban(bot, _cmd(f"/ban {ADMIN}"))
    ban_handler.handle_ban(bot, _cmd("/ban 1"))
    assert db.get_banned_users() == []


def test_ban_without_argument_lists_banned(bot):
    db.ensure_user_profile_exists(4242, "Тролль", "", "troll")
    ban_user(4242)
    ban_handler.handle_ban(bot, _cmd("/ban"))
    assert "Тролль (@troll, ID 4242)" in _reply(bot)


def test_ban_list_shows_only_latest_bans():
    users = [
        {"user_id": i, "first_name": f"U{i}", "username": "", "banned_at": 1_700_000_000 - i} for i in range(1, 26)
    ]
    text = ban_handler._format_banned(users)
    assert text.startswith(f"Забанены (последние {ban_handler.BAN_LIST_LIMIT} из 25):")
    assert "ID 1)" in text and f"ID {ban_handler.BAN_LIST_LIMIT})" in text
    assert f"ID {ban_handler.BAN_LIST_LIMIT + 1})" not in text


def test_unban(bot):
    ban_user(4242)
    ban_handler.handle_unban(bot, _cmd("/unban 4242"))
    assert is_user_banned(4242) is False
    assert "Разбанен" in _reply(bot)


def test_non_admin_is_refused_in_private(bot):
    ban_handler.handle_ban(bot, _cmd("/ban 4242", user_id=5))
    assert _reply(bot) == "Доступ запрещён."
    assert is_user_banned(4242) is False


def test_group_command_ignored_silently(bot):
    ban_handler.handle_ban(bot, _cmd("/ban 4242", chat_type="supergroup"))
    ban_handler.handle_unban(bot, _cmd("/unban 4242", chat_type="supergroup"))
    bot.reply_to.assert_not_called()
    assert is_user_banned(4242) is False
