import base64
import json
import logging
import time
from datetime import datetime

import requests

from config.settings import (
    GROUP_CONTEXT_MAX_AGE_SECONDS,
    GROUP_CONTEXT_MESSAGE_CHARS,
    GROUP_CONTEXT_MESSAGES,
    MAX_INPUT_CHARS,
    PERSONALIZATION_EARLIER_MESSAGE_CHARS,
    PERSONALIZATION_EARLIER_MESSAGES_COUNT,
    PROACTIVE_CONTEXT_MESSAGES,
    PROACTIVE_MIN_CONTEXT_MESSAGES,
    PROFILE_FULL_UPDATE_INTERVAL,
    PROFILE_MAX_INTERESTS,
    PROFILE_NOTES_MAX_CHARS,
)
from core.llm import llm_engine
from core.llm.base import LLMEmptyResponseError
from core.memory import memory
from core.personality_engine import PersonalityEngine
from core.prompts import (
    TARS_ATTITUDES,
    TARS_REMINDER,
    build_general_system_prompt,
    build_me_prompt,
    build_proactive_prompt,
    build_proactive_reply_prompt,
    build_reply_only_system_prompt,
    get_vision_prompt,
)
from database.db import get_chat_messages_since, get_recent_messages, get_recent_user_messages
from database.profile_repo import (
    db_get_banned_among,
    db_get_display_names,
    db_get_user_profile,
    db_increment_message_count,
    db_update_user_facts,
    db_update_user_mood,
    db_update_user_notes,
    db_update_user_profile,
)

# --------------------------------------------------
# Shared HTTP session (connection reuse) — for downloading Telegram photo
# bytes in analyze_image(); unrelated to the LLM provider calls, which go
# through core.llm.llm_engine.
# --------------------------------------------------

session = requests.Session()

# User-facing fallbacks. Kept as constants so handlers/tests can compare
# against them and so the wording lives in exactly one place.
LLM_FAILURE_REPLY = "Сбой логического модуля. Пожалуйста, попробуйте позже."
LLM_BAD_RESPONSE_REPLY = "Ошибка ответа логического модуля"
LLM_REFUSAL_REPLY = "Логический модуль отклонил этот запрос. Попробуйте переформулировать вопрос."
VISION_FAILURE_REPLY = "Ошибка визуального модуля"


# ==================================================
# TARS Brain
# ==================================================


class TARSBrain:

    # --------------------------------------------------
    # TEXT THINKING
    # --------------------------------------------------
    def think(
        self, chat_id, user_id, user_message, identity, reply_to_text=None, reply_to_is_bot=True, message_id=None
    ):

        user_message = user_message[:MAX_INPUT_CHARS]

        chat_history, identity_block, profile_summary, profile, user_names, group_lines = self._build_user_context(
            chat_id, user_id, identity, message_id
        )

        # Full profile update on first message (msg_count==0) and every Nth thereafter
        want_full_update = profile["message_count"] % PROFILE_FULL_UPDATE_INTERVAL == 0

        if want_full_update:
            system_content = build_general_system_prompt(identity_block, profile_summary)
        else:
            system_content = build_reply_only_system_prompt(identity_block, profile_summary)

        messages = self._build_messages_array(
            chat_history,
            user_message,
            system_content,
            reply_to_text,
            reply_to_is_bot,
            user_names,
            attitude_note=self._attitude_note(profile),
            group_lines=group_lines,
            current_name=self._display_name(profile, identity),
        )

        try:
            reply, err = self._process_llm_response(
                "text",
                messages,
                temperature=0.8,
                max_tokens=800,
                top_p=0.95,
                chat_id=chat_id,
                user_id=user_id,
                user_input=user_message,
                update_profile=want_full_update,
            )

            if err:
                return err

            return reply

        except LLMEmptyResponseError as e:
            # The API answered fine but the model produced no text — almost always a
            # refusal/content filter on this particular message. Not a bot fault, so
            # no stack trace and no "try again later": the same input would refuse again.
            logging.warning(f"LLM refused/empty completion (chat={chat_id} user={user_id}): {e}")
            return LLM_REFUSAL_REPLY

        except Exception as e:
            logging.exception(f"Text gen error: {e}")
            return LLM_FAILURE_REPLY

    # --------------------------------------------------
    # IMAGE ANALYSIS
    # --------------------------------------------------
    def analyze_image(
        self,
        chat_id,
        user_id,
        image_url,
        caption,
        identity,
        reply_to_text=None,
        reply_to_is_bot=True,
        photo_from_reply=False,
        message_id=None,
    ):

        try:
            chat_history, identity_block, profile_summary, profile, user_names, group_lines = self._build_user_context(
                chat_id, user_id, identity, message_id
            )

            want_full_update = profile["message_count"] % PROFILE_FULL_UPDATE_INTERVAL == 0

            caption_text = (caption or "").strip()
            vision_message = f"[IMAGE]\nCaption: {caption_text}" if caption_text else "[IMAGE]"

            # Same system-only templates as the text path, plus the vision extensions.
            if want_full_update:
                system_content = build_general_system_prompt(identity_block, profile_summary)
            else:
                system_content = build_reply_only_system_prompt(identity_block, profile_summary)
            system_content += "\n\n" + get_vision_prompt()

            # When the analyzed photo comes from a replied-to (older) message, the recent
            # chat history is about something else and is not useful for describing this
            # image — drop it. Otherwise the image accompanies the live conversation, so
            # keep the rolling context.
            history = [] if photo_from_reply else chat_history
            group_lines = [] if photo_from_reply else group_lines

            # Reuse the text path's conversation builder so the image turn gets the same
            # global context, ancient-reply pruning, and quote handling. Its final user
            # turn (a plain string) is then upgraded to a multimodal text+image message.
            messages = self._build_messages_array(
                history,
                vision_message,
                system_content,
                reply_to_text,
                reply_to_is_bot,
                user_names,
                attitude_note=self._attitude_note(profile),
                group_lines=group_lines,
                current_name=self._display_name(profile, identity),
            )

            img = session.get(image_url, timeout=15)
            img.raise_for_status()

            image_b64 = base64.b64encode(img.content).decode()

            # The final user turn (the reminder system turn may follow it).
            last_user = max(i for i, m in enumerate(messages) if m["role"] == "user")
            final_text = messages[last_user]["content"]
            messages[last_user] = {
                "role": "user",
                "content": [
                    {"type": "text", "text": final_text},
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{image_b64}"}},
                ],
            }

            # Record the photo in chat memory so following turns know one was shared and
            # what was said about it (the caption), instead of storing a bare None.
            memory_text = f"[изображение] {caption_text}".strip() if caption_text else "[изображение]"

            reply, err = self._process_llm_response(
                "vision",
                messages,
                temperature=0.9,
                max_tokens=400,
                top_p=0.9,
                chat_id=chat_id,
                user_id=user_id,
                user_input=memory_text,
                update_profile=want_full_update,
            )

            if err:
                return err

            return reply

        except LLMEmptyResponseError as e:
            logging.warning(f"Vision model refused/empty completion (chat={chat_id} user={user_id}): {e}")
            return LLM_REFUSAL_REPLY

        except Exception as e:
            logging.exception(f"Vision error: {e}")
            return VISION_FAILURE_REPLY

    # --------------------------------------------------
    # Core LLM response processing (shared logic for text and vision)
    # --------------------------------------------------
    def _process_llm_response(
        self,
        kind,
        messages,
        temperature,
        max_tokens,
        top_p,
        chat_id,
        user_id,
        user_input,
        update_profile: bool = True,
    ):
        raw = self._call_llm(
            kind,
            messages,
            temperature=temperature,
            max_tokens=max_tokens,
            top_p=top_p,
        )

        data = self._parse_json_safe(raw)
        if not isinstance(data, dict) or not data:
            return None, LLM_BAD_RESPONSE_REPLY

        # The model occasionally returns `"reply": null` or a non-string value
        # despite the schema in the prompt — treat anything but real text as empty.
        reply = data.get("reply")
        reply = reply.strip() if isinstance(reply, str) else ""
        if not reply:
            logging.error(f"LLM returned empty reply field: {raw}")
            return None, LLM_BAD_RESPONSE_REPLY

        # Memory update
        memory.add_chat_memory(chat_id, user_id, user_input, reply)

        # Always increment the interaction counter
        db_increment_message_count(user_id)

        # Short-term mood from this message's tone (every turn, not only full updates)
        try:
            db_update_user_mood(
                user_id, PersonalityEngine.normalize_mood(data.get("mood")), PersonalityEngine.MOOD_HOLD_TURNS
            )
        except Exception:
            logging.exception(f"Failed to update mood for user {user_id}")

        # Profile update only on designated turns (first message + every 5th).
        # These are optional side effects of an already-valid reply: a malformed
        # field or a DB error here must never turn a good reply into a failure
        # (see _apply_profile_update).
        if update_profile:
            self._apply_profile_update(user_id, data)

        return reply, None

    # --------------------------------------------------
    # Optional profile/notes side effects (full-update turns only)
    # --------------------------------------------------
    def _apply_profile_update(self, user_id, data: dict):
        """Applies `profile_update`/`notes` from a full-update LLM response.

        Both fields are defensively validated against malformed model output
        (e.g. a dict/list where the prompt asked for a string) and the whole
        block is wrapped so any exception — a bad shape or a DB error — is only
        logged, never raised: the reply itself was already produced and must
        still reach the user regardless of what happens here.
        """
        try:
            profile_update = data.get("profile_update")
            if profile_update:
                if isinstance(profile_update, dict):
                    db_update_user_profile(user_id, profile_update)
                else:
                    logging.warning(f"Ignoring non-dict profile_update for user {user_id}: {profile_update!r}")

            notes = self._normalize_notes(data.get("notes"))
            if notes:
                db_update_user_notes(user_id, notes)

            facts_update = data.get("facts")
            if facts_update:
                if isinstance(facts_update, dict):
                    db_update_user_facts(user_id, facts_update)
                else:
                    logging.warning(f"Ignoring non-dict facts for user {user_id}: {facts_update!r}")
        except Exception:
            logging.exception(f"Failed to apply profile/notes update for user {user_id}")

    @staticmethod
    def _normalize_notes(notes):
        """Coerces the model's `notes` field into a plain string for storage.

        The documented contract is a string, but the model occasionally returns
        a structured value instead (observed: a dict). A str is stripped and
        used only if non-empty; a dict/list is serialized to JSON text instead
        of being passed straight to sqlite3 (which raises ProgrammingError on
        non-primitive bind parameters); anything else is dropped with a warning.
        """
        if isinstance(notes, str):
            return TARSBrain._clip(notes.strip(), PROFILE_NOTES_MAX_CHARS)
        if isinstance(notes, (dict, list)):
            return TARSBrain._clip(json.dumps(notes, ensure_ascii=False), PROFILE_NOTES_MAX_CHARS)
        if notes is None or notes == "":
            return ""
        logging.warning(f"Ignoring notes of unexpected type {type(notes).__name__}: {notes!r}")
        return ""

    @staticmethod
    def _clip(text: str, limit: int) -> str:
        """Cuts `text` to at most `limit` characters, at a word boundary when one is near, adding "…"."""
        if limit <= 0 or len(text) <= limit:
            return text
        cut = text[: limit - 1]
        space = cut.rfind(" ")
        if space > limit * 0.6:
            cut = cut[:space]
        return cut.rstrip(" ,;:.") + "…"

    # --------------------------------------------------
    # Context building (for both text and vision)
    # --------------------------------------------------
    def _build_user_context(self, chat_id, user_id, identity, message_id=None):
        chat_history = self._without_banned(memory.get_chat_history(chat_id))

        identity_block = self._format_identity(identity)

        profile = db_get_user_profile(user_id, identity)

        # One batched lookup for every distinct user_id appearing in the window,
        # instead of one DB query per turn — used to label history with real
        # names instead of User#<id> (see _build_messages_array).
        window_user_ids = {uid for uid, role, _ in chat_history if role == "user"}
        user_names = db_get_display_names(window_user_ids) if window_user_ids else {}

        dynamic_rules = PersonalityEngine.build_prompt_rules(profile, TARS_ATTITUDES)
        facts_line = self._format_facts(profile.get("facts") or {})
        group_lines, group_texts = self._recent_group_lines(chat_id, chat_history, message_id)
        earlier_block = self._build_earlier_messages_block(
            chat_id, user_id, chat_history, exclude_message_id=message_id, exclude_texts=group_texts
        )

        interests = profile["interests"][:PROFILE_MAX_INTERESTS]
        profile_summary = (dynamic_rules + "\n\n" if dynamic_rules else "") + (
            f"Interests: {', '.join(interests) or 'none'}\n" f"Notes: {profile['notes'] or 'none'}"
        )
        if facts_line:
            profile_summary += f"\nFacts: {facts_line}"
        if earlier_block:
            profile_summary += f"\n{earlier_block}"

        return chat_history, identity_block, profile_summary, profile, user_names, group_lines

    @staticmethod
    def _without_banned(chat_history: list) -> list:
        """Drops a banned user's turns from the window. The ban gate stops new messages, but chat memory
        still holds what they wrote before the ban, and the bot's answers to them (stored under their
        user_id too) would repeat it. A DB error keeps the window as it is (logged)."""
        ids = {uid for uid, _role, _text in chat_history if uid}
        if not ids:
            return chat_history
        try:
            banned = db_get_banned_among(ids)
        except Exception:
            logging.exception("Ban lookup for the chat window failed")
            return chat_history
        if not banned:
            return chat_history
        return [entry for entry in chat_history if entry[0] not in banned]

    @staticmethod
    def _format_identity(identity: dict) -> str:
        """The asking user's Telegram identity for the user card: only the fields that are set
        (the numeric id and empty fields told the model nothing)."""
        name = " ".join(part for part in (identity.get("first_name"), identity.get("last_name")) if part)
        lines = []
        if name:
            lines.append(f"- Name: {name}")
        if identity.get("username"):
            lines.append(f"- Username: @{identity['username']}")
        if identity.get("language"):
            lines.append(f"- Language: {identity['language']}")
        return "\n".join(lines) + "\n" if lines else "- unknown\n"

    @staticmethod
    def _display_name(profile: dict, identity: dict) -> str:
        """How the current speaker is labeled in the conversation, the same way history turns are
        (first name, then @username)."""
        name = (identity.get("first_name") or profile.get("first_name") or "").strip()
        if name:
            return name
        username = (identity.get("username") or profile.get("username") or "").strip()
        return f"@{username}" if username else ""

    def _recent_group_lines(self, chat_id, chat_history, message_id=None):
        """What people wrote in the chat since the bot last spoke, so a reply to "what do you think?"
        knows the topic. Chat memory only holds turns the bot took part in; ordinary chatter lives in
        the `messages` table (observed chats only). At most GROUP_CONTEXT_MESSAGES messages, none
        older than GROUP_CONTEXT_MAX_AGE_SECONDS, each cut to GROUP_CONTEXT_MESSAGE_CHARS; the message
        being answered and texts already in the conversation window are left out.

        Returns (lines, texts): "Name: text" lines for the prompt and the full texts used, so the
        earlier-messages block does not repeat them."""
        if GROUP_CONTEXT_MESSAGES <= 0:
            return [], set()
        since = max(memory.last_bot_message_at(chat_id), time.time() - GROUP_CONTEXT_MAX_AGE_SECONDS)
        try:
            rows = get_chat_messages_since(chat_id, since, GROUP_CONTEXT_MESSAGES, exclude_message_id=message_id)
        except Exception:
            logging.exception(f"Failed to fetch recent group messages (chat={chat_id})")
            return [], set()

        window_texts = {(text or "").strip() for _uid, role, text in chat_history if role == "user"}
        lines, texts = [], set()
        for row in rows:
            text = (row.get("text") or "").strip()
            if not text or text in window_texts:
                continue
            name = row.get("first_name") or (f"@{row['username']}" if row.get("username") else "")
            name = name or f"User#{row.get('user_id')}"
            lines.append(f"{name}: {self._clip(text, GROUP_CONTEXT_MESSAGE_CHARS)}")
            texts.add(text)
        return lines, texts

    @staticmethod
    def _format_facts(facts: dict) -> str:
        """Renders structured user facts compactly for the user card: `key: value;
        ...`, omitting empty values. A list value (e.g. "topics") is joined with
        commas rather than repeated as separate entries."""
        if not isinstance(facts, dict) or not facts:
            return ""

        parts = []
        for key, value in facts.items():
            if isinstance(value, list):
                value = ", ".join(str(v) for v in value)
            value = str(value).strip()
            if value:
                parts.append(f"{key}: {value}")

        return "; ".join(parts)

    def _build_earlier_messages_block(
        self, chat_id, user_id, chat_history, exclude_message_id=None, exclude_texts=frozenset()
    ) -> str:
        """Builds a terse, clearly-labeled background block of up to
        PERSONALIZATION_EARLIER_MESSAGES_COUNT of this user's own earlier
        messages that fell out of the rolling window — capped and char-truncated
        per the token-economy constraint. Returns "" when there is nothing to add.

        `exclude_message_id` is the message being answered: the observe block has already
        saved it, so without it the DB supplement would repeat the current message as an
        "earlier" one. `exclude_texts` are texts already shown elsewhere (the group context).
        """
        count = PERSONALIZATION_EARLIER_MESSAGES_COUNT
        if count <= 0:
            return ""

        window_texts = {(text or "").strip() for uid, role, text in chat_history if role == "user" and uid == user_id}
        window_texts |= set(exclude_texts)

        texts = memory.get_user_earlier_messages(chat_id, user_id, count)

        if len(texts) < count:
            try:
                db_texts = get_recent_user_messages(
                    chat_id, user_id, count - len(texts), exclude_message_id=exclude_message_id
                )
                texts = db_texts + texts  # DB rows are older than anything still in RAM
            except Exception:
                logging.exception(f"Failed to fetch DB supplement for earlier messages (user={user_id})")

        seen = set()
        snippets = []
        for text in texts:
            text = (text or "").strip()
            if not text or text in window_texts or text in seen:
                continue
            seen.add(text)
            snippets.append(text[:PERSONALIZATION_EARLIER_MESSAGE_CHARS])

        snippets = snippets[-count:]
        if not snippets:
            return ""

        quoted = " | ".join(f'"{s}"' for s in snippets)
        return (
            f"Earlier messages from this user (background only — current conversation below takes priority): {quoted}"
        )

    # --------------------------------------------------
    # Build proper chat completions messages array from raw chat history
    # --------------------------------------------------
    def _build_messages_array(
        self,
        chat_history: list,
        current_message: str,
        system_content: str,
        reply_to_text: str = None,
        reply_to_is_bot: bool = True,
        user_names: dict = None,
        attitude_note: str = "",
        group_lines: list = None,
        current_name: str = "",
    ) -> list:
        messages = [{"role": "system", "content": system_content}]
        user_names = user_names or {}
        # Recent chatter not addressed to the bot, just before the turns being answered.
        group_turn = (
            {
                "role": "system",
                "content": "Meanwhile in the chat, since your last reply (not addressed to you; background for "
                "the message you are answering, oldest first):\n" + "\n".join(group_lines),
            }
            if group_lines
            else None
        )

        snippet = reply_to_text[:MAX_INPUT_CHARS].strip() if reply_to_text else ""

        # Is the replied-to message still inside the rolling window? Match on exact
        # text, or substantial containment to tolerate truncation on either side.
        in_window = False
        if snippet:
            for _uid, _role, text in chat_history:
                t = (text or "").strip()
                if t and (t == snippet or (len(snippet) >= 16 and (snippet in t or t in snippet))):
                    in_window = True
                    break

        # A reply to ANOTHER user's message is folded into the current user turn as an
        # explicit reference, rather than mislabeling another person's words as TARS's
        # own assistant turn.
        if snippet and not reply_to_is_bot:
            current_message = f'(в ответ на сообщение: "{snippet}")\n{current_message}'

        # Labeled like the history turns, so in a group the model knows who is speaking now.
        if current_name:
            current_message = f"{current_name}: {current_message}"

        # Ancient reply: the user is answering an OLD message (a proactive post, an old
        # photo, or a turn already evicted from memory). The recent rolling history is
        # about a different topic and would only mislead the model, so drop it entirely
        # and anchor solely on the quoted message. This also trims tokens.
        if snippet and not in_window:
            if group_turn:
                messages.append(group_turn)
            if reply_to_is_bot:
                messages.append({"role": "assistant", "content": snippet})
            messages.append({"role": "user", "content": current_message})
            self._append_reminder(messages, attitude_note)
            return messages

        last_assistant_text = None
        for user_id, role, text in chat_history:
            if role == "user":
                name = user_names.get(user_id) or f"User#{user_id}"
                messages.append({"role": "user", "content": f"{name}: {text}"})
            else:
                messages.append({"role": "assistant", "content": text})
                last_assistant_text = text

        if group_turn:
            messages.append(group_turn)

        # In-window reply to the bot: surface the exact quoted turn as the immediately
        # preceding assistant message so the model answers the right one, unless it
        # already is the latest assistant turn.
        if snippet and reply_to_is_bot and snippet != (last_assistant_text or "").strip():
            messages.append({"role": "assistant", "content": snippet})

        messages.append({"role": "user", "content": current_message})
        self._append_reminder(messages, attitude_note)
        return messages

    @staticmethod
    def _append_reminder(messages: list, attitude_note: str = ""):
        """Adds the in-character reminder, plus how to treat this particular person, as the last
        (system) turn, after the user's message. Earlier assistant turns pull the model toward their
        style more strongly than the distant system prompt; only a note after the latest turn reliably
        outweighs them (tested on gpt-4o-mini: placed before the user turn, the attitude note was
        mostly ignored)."""
        content = "\n\n".join(part for part in (TARS_REMINDER, attitude_note) if part)
        if content:
            messages.append({"role": "system", "content": content})

    @staticmethod
    def _attitude_note(profile: dict) -> str:
        """How TARS treats this person (PersonalityEngine attitudes + TARS_ATTITUDES texts)."""
        return PersonalityEngine.build_attitude_note(profile, TARS_ATTITUDES, profile.get("first_name", ""))

    # --------------------------------------------------
    # LLM call abstraction (for both text and vision) — delegates to the
    # active core.llm provider. `kind` is "text" or "vision", not a literal
    # model name; the provider resolves its own model per role.
    # --------------------------------------------------
    def _call_llm(self, kind, messages, temperature, max_tokens, top_p, json_mode=True):
        return llm_engine.complete(
            messages,
            kind=kind,
            temperature=temperature,
            max_tokens=max_tokens,
            top_p=top_p,
            json_mode=json_mode,
        )

    # --------------------------------------------------
    # PROACTIVE POSTING
    # --------------------------------------------------
    def post_proactively(self, chat_id: int):
        """
        Generates and returns a proactive message for the given chat.

        Returns the reply string on success, or None if there is not enough
        context or if the LLM call fails.
        """
        try:
            rows = get_recent_messages(chat_id, PROACTIVE_CONTEXT_MESSAGES)
            if len(rows) < PROACTIVE_MIN_CONTEXT_MESSAGES:
                return None

            context_lines = [f"{r['first_name']}: {r['text']}" for r in rows]
            utc_time = datetime.utcnow().strftime("%Y-%m-%d %H:%M UTC")
            prompt = build_proactive_prompt(context_lines, utc_time)

            raw = self._call_llm(
                "text",
                [{"role": "system", "content": prompt}],
                temperature=0.85,
                max_tokens=200,
                top_p=0.95,
            )

            data = self._parse_json_safe(raw)
            if not data:
                return None

            reply = data.get("reply", "").strip()
            if not reply:
                return None

            return reply

        except Exception as e:
            logging.exception(f"post_proactively error (chat={chat_id}): {e}")
            return None

    # --------------------------------------------------
    # /me — how the bot sees the asking user
    # --------------------------------------------------
    def describe_user(self, user_id: int, identity: dict):
        """/me: how the bot sees this user, from their profile and the attitude engine.
        Returns the reply text; LLM or DB failures map to the usual fixed failure replies."""
        try:
            raw = self._call_llm(
                "text",
                [{"role": "system", "content": build_me_prompt(self._describe_user_card(user_id, identity))}],
                temperature=0.9,
                max_tokens=400,
                top_p=0.95,
            )
            data = self._parse_json_safe(raw)
            reply = data.get("reply") if isinstance(data, dict) else None
            if not isinstance(reply, str) or not reply.strip():
                return LLM_BAD_RESPONSE_REPLY
            return reply.strip()
        except LLMEmptyResponseError:
            return LLM_REFUSAL_REPLY
        except Exception as e:
            logging.exception(f"describe_user error (user={user_id}): {e}")
            return LLM_FAILURE_REPLY

    def _describe_user_card(self, user_id: int, identity: dict) -> str:
        """What the bot knows about this user, for the /me prompt."""
        profile = db_get_user_profile(user_id, identity)
        name = profile.get("first_name") or identity.get("first_name") or ""
        attitude_lines = []
        for key, why in PersonalityEngine.attitudes(profile):
            how = TARS_ATTITUDES.get(key)
            attitude_lines.append(f"- {key} ({why}): {how}" if how else f"- {key} ({why})")
        return "\n".join(
            [
                f"Name: {name or 'unknown'}",
                f"Talks with you so far: {profile['message_count']}",
                f"Interests: {', '.join(profile['interests']) or 'unknown'}",
                f"Facts: {self._format_facts(profile.get('facts') or {}) or 'none'}",
                f"Notes: {profile['notes'] or 'none'}",
                "Who they are to you (and how you treat such people):",
                *(attitude_lines or ["- nothing special yet"]),
            ]
        )

    # --------------------------------------------------
    # PROACTIVE DIRECT REPLY (daily budget, targets one specific message)
    # --------------------------------------------------
    def post_proactive_reply(self, chat_id: int, target_text: str, target_author: str):
        """
        Generates a direct reply to a specific past message. The caller (the
        proactive engine) already picked the target message via SQL/Python, so
        this spends exactly one LLM call — none are spent on target selection.

        Returns the reply string on success, or None if there is not enough
        context or if the LLM call fails.
        """
        try:
            rows = get_recent_messages(chat_id, PROACTIVE_CONTEXT_MESSAGES)
            if len(rows) < PROACTIVE_MIN_CONTEXT_MESSAGES:
                return None

            context_lines = [f"{r['first_name']}: {r['text']}" for r in rows]
            utc_time = datetime.utcnow().strftime("%Y-%m-%d %H:%M UTC")
            prompt = build_proactive_reply_prompt(context_lines, target_author, target_text, utc_time)

            raw = self._call_llm(
                "text",
                [{"role": "system", "content": prompt}],
                temperature=0.85,
                max_tokens=200,
                top_p=0.95,
            )

            data = self._parse_json_safe(raw)
            if not data:
                return None

            reply = data.get("reply", "").strip()
            if not reply:
                return None

            return reply

        except Exception as e:
            logging.exception(f"post_proactive_reply error (chat={chat_id}): {e}")
            return None

    # --------------------------------------------------
    # Robust JSON parsing (handles common model formatting issues)
    # --------------------------------------------------
    def _parse_json_safe(self, raw):
        """Parses the model's JSON output, tolerating stray text around the object.

        Never raises: a completely unparseable payload returns None so the caller
        can report a clean "bad response" instead of a generic module failure.
        """
        if not isinstance(raw, str) or not raw.strip():
            logging.error(f"Unrecoverable JSON (empty/non-text payload): {raw!r}")
            return None

        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            pass

        # Fallback: model wrapped the object in prose/markdown fences — cut out the
        # outermost {...} and try again.
        start = raw.find("{")
        end = raw.rfind("}") + 1
        if start != -1 and end > start:
            try:
                return json.loads(raw[start:end])
            except json.JSONDecodeError:
                pass

        logging.error(f"Unrecoverable JSON: {raw}")
        return None


# Singleton brain instance
brain = TARSBrain()
