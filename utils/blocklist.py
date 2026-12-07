"""Ban check: banned users (user_profile.banned_at, see /ban) are ignored completely."""

import logging

from database.db import is_user_banned


def is_banned(user_id) -> bool:
    """True if the user is banned. A database error lets the message through (logged): the bot must
    keep working for everyone else rather than go silent."""
    if user_id is None:
        return False
    try:
        return is_user_banned(user_id)
    except Exception:
        logging.exception("Ban check failed for user %s", user_id)
        return False


def is_blocked_user(message) -> bool:
    """True if the message's sender is banned (logged at debug level only)."""
    user = getattr(message, "from_user", None)
    user_id = getattr(user, "id", None)
    if is_banned(user_id):
        logging.debug("Ignoring message from banned user %s", user_id)
        return True
    return False
