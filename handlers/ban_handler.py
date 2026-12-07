"""
Ban Handler
/ban and /unban: admins ban users from the bot in a private chat with it.

A banned user is ignored everywhere, in groups and in private (the gate in
services/telegram_service.py checks the database on every message). Bans are by
Telegram user ID; "@username" is resolved through the profiles the bot already has,
since the Bot API cannot look a username up.
"""

import logging
from datetime import datetime

from telebot import TeleBot, types

from config.settings import ADMIN_IDS
from database.db import ban_user, find_users_by_username, get_banned_users, unban_user

USAGE = (
    "Использование:\n"
    "/ban @username или /ban <ID> — забанить\n"
    "/unban @username или /unban <ID> — разбанить\n"
    "/ban без аргументов — список забаненных"
)


def _argument(message: types.Message) -> str:
    """Everything after the command (/ban or /ban@botname), stripped."""
    parts = (message.text or "").split(maxsplit=1)
    return parts[1].strip() if len(parts) > 1 else ""


def _label(user: dict) -> str:
    """Readable "Имя (@username, ID 123)" for replies."""
    details = [f"@{user['username']}"] if user.get("username") else []
    details.append(f"ID {user['user_id']}")
    name = user.get("first_name") or "Без имени"
    return f"{name} ({', '.join(details)})"


def _resolve(arg: str):
    """Turns "@username" or a numeric ID into (user_id, label), or (None, error text)."""
    token = arg.split()[0]
    if token.lstrip("-").isdigit():
        user_id = int(token)
        return user_id, f"ID {user_id}"

    matches = find_users_by_username(token)
    username = token.lstrip("@")
    if not matches:
        return None, (
            f"Не знаю пользователя @{username}: он не писал там, где есть бот, или сменил username. "
            "Можно указать ID: /ban 123456789"
        )
    if len(matches) > 1:
        listed = "\n".join(f"- {_label(u)}" for u in matches)
        return None, f"Username @{username} есть у нескольких пользователей, укажите ID:\n{listed}"
    return matches[0]["user_id"], _label(matches[0])


def _allowed(bot: TeleBot, message: types.Message) -> bool:
    """Admins only, private chat only. In groups the command is ignored silently, so it does not
    clash with moderation bots that also use /ban."""
    if message.chat.type != "private":
        return False
    if message.from_user.id not in ADMIN_IDS:
        bot.reply_to(message, "Доступ запрещён.")
        return False
    return True


# /ban lists only the latest bans, so the reply stays well under Telegram's 4096-character limit.
BAN_LIST_LIMIT = 10


def _format_banned(users: list) -> str:
    """`users` come newest ban first (get_banned_users); only the first BAN_LIST_LIMIT are listed."""
    if not users:
        return "Забаненных пользователей нет.\n\n" + USAGE
    shown = users[:BAN_LIST_LIMIT]
    lines = [
        f"- {_label(u)}, с {datetime.fromtimestamp(u['banned_at']).astimezone().strftime('%d.%m.%Y')}" for u in shown
    ]
    header = "Забанены:" if len(users) <= BAN_LIST_LIMIT else f"Забанены (последние {len(shown)} из {len(users)}):"
    return header + "\n" + "\n".join(lines) + "\n\n" + USAGE


def handle_ban(bot: TeleBot, message: types.Message):
    if not _allowed(bot, message):
        return
    arg = _argument(message)
    try:
        if not arg:
            bot.reply_to(message, _format_banned(get_banned_users()))
            return

        user_id, label = _resolve(arg)
        if user_id is None:
            bot.reply_to(message, label)
            return
        if user_id in ADMIN_IDS or user_id == getattr(bot, "bot_id", None):
            bot.reply_to(message, "Администратора и самого бота забанить нельзя.")
            return

        if ban_user(user_id):
            logging.info("User %s banned by admin %s", user_id, message.from_user.id)
            bot.reply_to(message, f"Забанен: {label}. Бот больше не будет ему отвечать нигде.")
        else:
            bot.reply_to(message, f"{label} уже забанен.")
    except Exception:
        logging.exception("/ban failed")
        bot.reply_to(message, "Не удалось выполнить команду, подробности в логе.")


def handle_unban(bot: TeleBot, message: types.Message):
    if not _allowed(bot, message):
        return
    arg = _argument(message)
    if not arg:
        bot.reply_to(message, USAGE)
        return
    try:
        user_id, label = _resolve(arg)
        if user_id is None:
            bot.reply_to(message, label)
            return
        if unban_user(user_id):
            logging.info("User %s unbanned by admin %s", user_id, message.from_user.id)
            bot.reply_to(message, f"Разбанен: {label}.")
        else:
            bot.reply_to(message, f"{label} не был забанен.")
    except Exception:
        logging.exception("/unban failed")
        bot.reply_to(message, "Не удалось выполнить команду, подробности в логе.")
