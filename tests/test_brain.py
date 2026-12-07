import json
import logging

import pytest

from core.brain import TARSBrain


@pytest.fixture(autouse=True)
def _no_reminder_or_attitudes(monkeypatch):
    """These tests pin the exact messages[] layout; the reminder/attitude turn is covered in test_character."""
    monkeypatch.setattr("core.brain.TARS_REMINDER", "")
    monkeypatch.setattr("core.brain.TARS_ATTITUDES", {})


def make_brain() -> TARSBrain:
    return TARSBrain()


# --------------------------------------------------
# _build_messages_array — reply-to context injection
# --------------------------------------------------


def test_messages_array_basic_shape():
    brain = make_brain()
    history = [(100, "user", "привет"), (100, "assistant", "здравствуй")]
    messages = brain._build_messages_array(history, "как дела?", "SYS")
    assert messages[0] == {"role": "system", "content": "SYS"}
    assert messages[1] == {"role": "user", "content": "User#100: привет"}
    assert messages[2] == {"role": "assistant", "content": "здравствуй"}
    assert messages[-1] == {"role": "user", "content": "как дела?"}


def test_messages_array_uses_display_name_when_provided():
    """user_names labels history turns with a real name instead of User#<id>."""
    brain = make_brain()
    history = [(100, "user", "привет"), (100, "assistant", "здравствуй")]
    messages = brain._build_messages_array(history, "как дела?", "SYS", user_names={100: "Иван"})
    assert messages[1] == {"role": "user", "content": "Иван: привет"}


def test_messages_array_falls_back_to_user_id_when_name_missing():
    """A user_id absent from the batched lookup still falls back to User#<id>."""
    brain = make_brain()
    history = [(100, "user", "привет")]
    messages = brain._build_messages_array(history, "?", "SYS", user_names={200: "Другой"})
    assert messages[1] == {"role": "user", "content": "User#100: привет"}


def test_reply_to_injected_when_absent_from_history():
    """Replying to a proactive post (not in memory) surfaces it as the last assistant turn."""
    brain = make_brain()
    messages = brain._build_messages_array([], "да, согласен", "SYS", reply_to_text="Кто-нибудь видел вчера комету?")
    assert messages[-2] == {"role": "assistant", "content": "Кто-нибудь видел вчера комету?"}
    assert messages[-1] == {"role": "user", "content": "да, согласен"}


def test_reply_to_not_duplicated_when_already_last_assistant_turn():
    brain = make_brain()
    history = [(100, "user", "вопрос"), (100, "assistant", "мой ответ")]
    messages = brain._build_messages_array(history, "уточнение", "SYS", reply_to_text="мой ответ")
    # No extra assistant turn appended — it is already the latest one.
    assistant_turns = [m for m in messages if m["role"] == "assistant"]
    assert assistant_turns == [{"role": "assistant", "content": "мой ответ"}]


def test_empty_reply_to_text_is_ignored():
    brain = make_brain()
    messages = brain._build_messages_array([], "сообщение", "SYS", reply_to_text="   ")
    assert messages[-1] == {"role": "user", "content": "сообщение"}
    assert all(m["role"] != "assistant" for m in messages)


def test_ancient_reply_prunes_unrelated_history():
    """Replying to an old bot message outside the window drops misleading recent history."""
    brain = make_brain()
    history = [
        (100, "user", "какая сегодня погода"),
        (100, "assistant", "облачно, наблюдения не выйдут"),
    ]
    messages = brain._build_messages_array(
        history,
        "и какое же увеличение лучше",
        "SYS",
        reply_to_text="Для Сатурна на этой апертуре оптимально около 150x",
    )
    # Unrelated recent turns are dropped; only the quoted message anchors the reply.
    assert messages == [
        {"role": "system", "content": "SYS"},
        {"role": "assistant", "content": "Для Сатурна на этой апертуре оптимально около 150x"},
        {"role": "user", "content": "и какое же увеличение лучше"},
    ]


def test_ancient_reply_to_other_user_folds_and_prunes():
    """Reply to another user's OLD message: folded as context, no bot turn, history dropped."""
    brain = make_brain()
    history = [(100, "user", "что-то старое"), (100, "assistant", "ответ бота")]
    messages = brain._build_messages_array(
        history,
        "ТАРС, это правда?",
        "SYS",
        reply_to_text="Луна сегодня в перигее",
        reply_to_is_bot=False,
    )
    # Quote is out of window -> recent history dropped, folded into the user turn.
    assert messages == [
        {"role": "system", "content": "SYS"},
        {"role": "user", "content": '(в ответ на сообщение: "Луна сегодня в перигее")\nТАРС, это правда?'},
    ]


def test_in_window_reply_to_other_user_keeps_history_and_folds():
    """Reply to another user's recent message keeps history and folds an explicit reference."""
    brain = make_brain()
    quoted = "Сегодня шикарно видна туманность Ориона"
    history = [(100, "user", quoted), (200, "assistant", "да, M42 эффектна")]
    messages = brain._build_messages_array(
        history, "ТАРС подтверди", "SYS", reply_to_text=quoted, reply_to_is_bot=False
    )
    # History preserved...
    assert messages[1] == {"role": "user", "content": f"User#100: {quoted}"}
    # ...and the current turn folds in the reference, with no bot turn for the quote.
    assert messages[-1]["role"] == "user"
    assert quoted in messages[-1]["content"]
    assert "ТАРС подтверди" in messages[-1]["content"]
    assert {"role": "assistant", "content": quoted} not in messages


def test_in_window_reply_keeps_history():
    """Replying to a message still in the window keeps the surrounding context."""
    brain = make_brain()
    history = [
        (100, "user", "вопрос про телескоп"),
        (100, "assistant", "Для Сатурна на этой апертуре оптимально около 150x увеличения"),
    ]
    messages = brain._build_messages_array(
        history,
        "а для Юпитера",
        "SYS",
        reply_to_text="Для Сатурна на этой апертуре оптимально около 150x увеличения",
    )
    # History is preserved; the quoted turn is already the latest assistant turn.
    assert messages[1] == {"role": "user", "content": "User#100: вопрос про телескоп"}
    assert messages[-1] == {"role": "user", "content": "а для Юпитера"}


# --------------------------------------------------
# analyze_image — caption in context, history pruning, multimodal turn
# --------------------------------------------------


class _FakeImg:
    content = b"\xff\xd8\xff\xe0"

    def raise_for_status(self):
        pass


def test_analyze_image_prunes_history_and_builds_multimodal_turn(monkeypatch):
    """A photo from a reply ignores recent chat history and answers about the image itself."""
    from core import brain as brain_mod

    captured = {}

    monkeypatch.setattr(brain_mod.session, "get", lambda *a, **k: _FakeImg())

    def fake_call(self, model, messages, **kw):
        captured["model"] = model
        captured["messages"] = messages
        return '{"reply": "наблюдение"}'

    monkeypatch.setattr(brain_mod.TARSBrain, "_call_llm", fake_call)

    chat_id, user_id = 987_654, 9_000_111
    # Seed unrelated recent chatter that must NOT leak into an old-photo analysis.
    brain_mod.memory.add_chat_memory(chat_id, user_id, "болтаем про погоду", "ответ про погоду")

    reply = brain_mod.brain.analyze_image(
        chat_id=chat_id,
        user_id=user_id,
        image_url="http://example/img.jpg",
        caption="что это за объект",
        identity={"id": user_id, "first_name": "CI"},
        photo_from_reply=True,
    )

    assert reply == "наблюдение"

    msgs = captured["messages"]
    # photo_from_reply -> no history turns: only system + the multimodal user turn.
    assert len(msgs) == 2
    assert msgs[0]["role"] == "system"
    content = msgs[-1]["content"]
    assert any(p["type"] == "image_url" for p in content)
    assert any(p["type"] == "text" and "что это за объект" in p["text"] for p in content)

    # The photo is recorded in chat memory with a marker and the caption.
    history = brain_mod.memory.get_chat_history(chat_id)
    assert history[-2] == (user_id, "user", "[изображение] что это за объект")
    assert history[-1] == (user_id, "assistant", "наблюдение")


def test_analyze_image_attaches_photo_to_user_turn_when_reminder_follows(monkeypatch):
    """The reminder comes after the user turn; the image must still go into the user turn."""
    from core import brain as brain_mod

    captured = {}
    monkeypatch.setattr(brain_mod, "TARS_REMINDER", "Stay TARS.")
    monkeypatch.setattr(brain_mod.session, "get", lambda *a, **k: _FakeImg())

    def fake_call(self, model, messages, **kw):
        captured["messages"] = messages
        return '{"reply": "наблюдение"}'

    monkeypatch.setattr(brain_mod.TARSBrain, "_call_llm", fake_call)

    brain_mod.brain.analyze_image(
        chat_id=987_655,
        user_id=9_000_112,
        image_url="http://example/img.jpg",
        caption="что это",
        identity={"id": 9_000_112, "first_name": "CI"},
        photo_from_reply=True,
    )

    msgs = captured["messages"]
    assert msgs[-1]["role"] == "system" and msgs[-1]["content"].startswith("Stay TARS.")
    assert msgs[-2]["role"] == "user"
    assert any(p["type"] == "image_url" for p in msgs[-2]["content"])


# --------------------------------------------------
# _process_llm_response — empty/invalid replies must be treated as an error,
# never sent to Telegram as an empty message (bot.reply_to rejects empty text).
# --------------------------------------------------


def test_process_llm_response_treats_empty_reply_as_error(monkeypatch):
    from core import brain as brain_mod

    monkeypatch.setattr(brain_mod.TARSBrain, "_call_llm", lambda self, *a, **kw: '{"reply": ""}')

    calls = {"memory": 0, "count": 0}
    monkeypatch.setattr(
        brain_mod.memory,
        "add_chat_memory",
        lambda *a, **kw: calls.__setitem__("memory", calls["memory"] + 1),
    )
    monkeypatch.setattr(
        brain_mod,
        "db_increment_message_count",
        lambda *a, **kw: calls.__setitem__("count", calls["count"] + 1),
    )

    brain = make_brain()
    reply, err = brain._process_llm_response(
        "text",
        [{"role": "system", "content": "SYS"}],
        temperature=0.8,
        max_tokens=100,
        top_p=0.9,
        chat_id=1,
        user_id=2,
        user_input="hi",
    )

    assert reply is None
    assert err == "Ошибка ответа логического модуля"
    # An error response skips memory/profile side effects, same as invalid JSON.
    assert calls["memory"] == 0
    assert calls["count"] == 0


def test_process_llm_response_returns_reply_when_present(monkeypatch):
    from core import brain as brain_mod

    monkeypatch.setattr(brain_mod.TARSBrain, "_call_llm", lambda self, *a, **kw: '{"reply": "привет!"}')
    monkeypatch.setattr(brain_mod.memory, "add_chat_memory", lambda *a, **kw: None)
    monkeypatch.setattr(brain_mod, "db_increment_message_count", lambda *a, **kw: None)

    brain = make_brain()
    reply, err = brain._process_llm_response(
        "text",
        [{"role": "system", "content": "SYS"}],
        temperature=0.8,
        max_tokens=100,
        top_p=0.9,
        chat_id=1,
        user_id=2,
        user_input="hi",
    )

    assert reply == "привет!"
    assert err is None


# --------------------------------------------------
# post_proactive_reply — direct reply to a specific message
# --------------------------------------------------


def test_post_proactive_reply_targets_selected_message(monkeypatch):
    """The target message/author picked by the caller reach the prompt in a single LLM call."""
    from core import brain as brain_mod

    captured = {}

    def fake_get_recent_messages(chat_id, limit):
        return [{"first_name": "Иван", "username": "ivan", "text": f"сообщение {i}"} for i in range(limit)]

    monkeypatch.setattr(brain_mod, "get_recent_messages", fake_get_recent_messages)

    def fake_call(self, model, messages, **kw):
        captured["prompt"] = messages[0]["content"]
        captured["call_count"] = captured.get("call_count", 0) + 1
        return '{"reply": "ответ по существу"}'

    monkeypatch.setattr(brain_mod.TARSBrain, "_call_llm", fake_call)

    reply = brain_mod.brain.post_proactive_reply(
        chat_id=123,
        target_text="Кто-нибудь наблюдал вчера туманность Ориона в телескоп?",
        target_author="Мария",
    )

    assert reply == "ответ по существу"
    assert captured["call_count"] == 1  # exactly one API call — no separate selection call
    assert "Мария" in captured["prompt"]
    assert "Кто-нибудь наблюдал вчера туманность Ориона в телескоп?" in captured["prompt"]


def test_post_proactive_reply_returns_none_on_insufficient_context(monkeypatch):
    from core import brain as brain_mod

    monkeypatch.setattr(brain_mod, "get_recent_messages", lambda chat_id, limit: [])

    reply = brain_mod.brain.post_proactive_reply(chat_id=123, target_text="что-то", target_author="Кто-то")
    assert reply is None


# --------------------------------------------------
# think() — model refusal / empty completion (OpenAI `content: null`) must give
# the user a clear in-character answer, not "Сбой логического модуля".
# --------------------------------------------------


def _think(brain_mod, user_id=7_777_001):
    return brain_mod.brain.think(
        chat_id=555_001,
        user_id=user_id,
        user_message="привет",
        identity={"id": user_id, "first_name": "CI"},
    )


def test_think_returns_refusal_reply_on_empty_completion(monkeypatch):
    from core import brain as brain_mod
    from core.llm.base import LLMEmptyResponseError

    def refuse(self, *a, **kw):
        raise LLMEmptyResponseError("openai", finish_reason="stop", refusal="I can't help with that.")

    monkeypatch.setattr(brain_mod.TARSBrain, "_call_llm", refuse)

    assert _think(brain_mod) == brain_mod.LLM_REFUSAL_REPLY


def test_think_returns_failure_reply_on_unexpected_exception(monkeypatch):
    from core import brain as brain_mod

    def boom(self, *a, **kw):
        raise RuntimeError("network down")

    monkeypatch.setattr(brain_mod.TARSBrain, "_call_llm", boom)

    assert _think(brain_mod) == brain_mod.LLM_FAILURE_REPLY


def test_think_returns_bad_response_reply_on_garbage_json(monkeypatch):
    """Braces around non-JSON used to raise from _parse_json_safe's second json.loads."""
    from core import brain as brain_mod

    monkeypatch.setattr(brain_mod.TARSBrain, "_call_llm", lambda self, *a, **kw: 'Sure! {reply: "unquoted"}')

    assert _think(brain_mod) == brain_mod.LLM_BAD_RESPONSE_REPLY


# --------------------------------------------------
# _parse_json_safe / reply validation — never raise on odd model output
# --------------------------------------------------


def test_parse_json_safe_never_raises():
    brain = make_brain()
    assert brain._parse_json_safe('{"reply": "ok"}') == {"reply": "ok"}
    assert brain._parse_json_safe('```json\n{"reply": "ok"}\n```') == {"reply": "ok"}
    assert brain._parse_json_safe('{reply: "unquoted"}') is None
    assert brain._parse_json_safe("no json here") is None
    assert brain._parse_json_safe("") is None
    assert brain._parse_json_safe(None) is None


# --------------------------------------------------
# _apply_profile_update / notes normalization — malformed model output must
# never turn an already-valid reply into a failure (see incident: gpt-4o-mini
# once returned `notes` as a dict, crashing sqlite3's parameter binding).
# --------------------------------------------------


def test_notes_dict_is_serialized_and_reply_still_returned(monkeypatch):
    from core import brain as brain_mod

    monkeypatch.setattr(
        brain_mod.TARSBrain,
        "_call_llm",
        lambda self, *a, **kw: json.dumps({"reply": "привет!", "notes": {"summary": "любит Сатурн"}}),
    )
    monkeypatch.setattr(brain_mod.memory, "add_chat_memory", lambda *a, **kw: None)
    monkeypatch.setattr(brain_mod, "db_increment_message_count", lambda *a, **kw: None)

    captured = {}
    monkeypatch.setattr(brain_mod, "db_update_user_notes", lambda user_id, notes: captured.setdefault("notes", notes))

    reply, err = make_brain()._process_llm_response(
        "text",
        [{"role": "system", "content": "SYS"}],
        temperature=0.8,
        max_tokens=100,
        top_p=0.9,
        chat_id=1,
        user_id=2,
        user_input="hi",
    )

    assert err is None
    assert reply == "привет!"
    assert isinstance(captured["notes"], str)
    assert "summary" in captured["notes"]
    assert "любит Сатурн" in captured["notes"]


def test_notes_list_is_serialized_to_string(monkeypatch):
    from core import brain as brain_mod

    monkeypatch.setattr(
        brain_mod.TARSBrain,
        "_call_llm",
        lambda self, *a, **kw: json.dumps({"reply": "ok", "notes": ["интересуется", "астрофото"]}),
    )
    monkeypatch.setattr(brain_mod.memory, "add_chat_memory", lambda *a, **kw: None)
    monkeypatch.setattr(brain_mod, "db_increment_message_count", lambda *a, **kw: None)

    captured = {}
    monkeypatch.setattr(brain_mod, "db_update_user_notes", lambda user_id, notes: captured.setdefault("notes", notes))

    reply, err = make_brain()._process_llm_response(
        "text",
        [{"role": "system", "content": "SYS"}],
        temperature=0.8,
        max_tokens=100,
        top_p=0.9,
        chat_id=1,
        user_id=2,
        user_input="hi",
    )

    assert err is None
    assert reply == "ok"
    assert isinstance(captured["notes"], str)
    assert "астрофото" in captured["notes"]


def test_notes_non_string_junk_is_ignored(monkeypatch, caplog):
    from core import brain as brain_mod

    monkeypatch.setattr(
        brain_mod.TARSBrain,
        "_call_llm",
        lambda self, *a, **kw: json.dumps({"reply": "ok", "notes": 12345}),
    )
    monkeypatch.setattr(brain_mod.memory, "add_chat_memory", lambda *a, **kw: None)
    monkeypatch.setattr(brain_mod, "db_increment_message_count", lambda *a, **kw: None)

    called = []
    monkeypatch.setattr(brain_mod, "db_update_user_notes", lambda *a, **kw: called.append(True))

    with caplog.at_level(logging.WARNING):
        reply, err = make_brain()._process_llm_response(
            "text",
            [{"role": "system", "content": "SYS"}],
            temperature=0.8,
            max_tokens=100,
            top_p=0.9,
            chat_id=1,
            user_id=2,
            user_input="hi",
        )

    assert err is None
    assert reply == "ok"
    assert not called
    assert any("notes" in rec.message.lower() for rec in caplog.records)


def test_profile_update_not_a_dict_is_ignored(monkeypatch, caplog):
    from core import brain as brain_mod

    monkeypatch.setattr(
        brain_mod.TARSBrain,
        "_call_llm",
        lambda self, *a, **kw: json.dumps({"reply": "ok", "profile_update": "not a dict"}),
    )
    monkeypatch.setattr(brain_mod.memory, "add_chat_memory", lambda *a, **kw: None)
    monkeypatch.setattr(brain_mod, "db_increment_message_count", lambda *a, **kw: None)

    called = []
    monkeypatch.setattr(brain_mod, "db_update_user_profile", lambda *a, **kw: called.append(True))

    with caplog.at_level(logging.WARNING):
        reply, err = make_brain()._process_llm_response(
            "text",
            [{"role": "system", "content": "SYS"}],
            temperature=0.8,
            max_tokens=100,
            top_p=0.9,
            chat_id=1,
            user_id=2,
            user_input="hi",
        )

    assert err is None
    assert reply == "ok"
    assert not called
    assert any("profile_update" in rec.message for rec in caplog.records)


def test_db_error_during_profile_update_still_returns_reply(monkeypatch, caplog):
    """A DB failure while applying the optional side effects must not cost the
    user the reply that was already generated (the original incident: a
    sqlite3.ProgrammingError here used to propagate and answer with
    LLM_FAILURE_REPLY instead)."""
    from core import brain as brain_mod

    monkeypatch.setattr(
        brain_mod.TARSBrain,
        "_call_llm",
        lambda self, *a, **kw: json.dumps({"reply": "ok", "notes": "обычная строка"}),
    )
    monkeypatch.setattr(brain_mod.memory, "add_chat_memory", lambda *a, **kw: None)
    monkeypatch.setattr(brain_mod, "db_increment_message_count", lambda *a, **kw: None)

    def _raise(*a, **kw):
        raise RuntimeError("sqlite3.ProgrammingError: Error binding parameter 1")

    monkeypatch.setattr(brain_mod, "db_update_user_notes", _raise)

    with caplog.at_level(logging.ERROR):
        reply, err = make_brain()._process_llm_response(
            "text",
            [{"role": "system", "content": "SYS"}],
            temperature=0.8,
            max_tokens=100,
            top_p=0.9,
            chat_id=1,
            user_id=2,
            user_input="hi",
        )

    assert err is None
    assert reply == "ok"
    assert any("profile/notes" in rec.message.lower() for rec in caplog.records)


# --------------------------------------------------
# _build_earlier_messages_block — per-user background context, capped and
# deduped against the current rolling window
# --------------------------------------------------


def test_earlier_messages_block_surfaces_memory_only_messages(monkeypatch):
    from core import brain as brain_mod

    chat_id, user_id = 42, 7
    monkeypatch.setattr(brain_mod, "get_recent_user_messages", lambda *a, **kw: [])
    monkeypatch.setattr(
        brain_mod.memory,
        "get_user_earlier_messages",
        lambda cid, uid, limit: ["старое сообщение один", "старое сообщение два"],
    )

    block = make_brain()._build_earlier_messages_block(chat_id, user_id, chat_history=[])
    assert "Earlier messages from this user" in block
    assert "старое сообщение один" in block
    assert "старое сообщение два" in block


def test_earlier_messages_block_dedupes_against_window(monkeypatch):
    from core import brain as brain_mod

    chat_id, user_id = 42, 7
    monkeypatch.setattr(brain_mod, "get_recent_user_messages", lambda *a, **kw: [])
    monkeypatch.setattr(
        brain_mod.memory,
        "get_user_earlier_messages",
        lambda cid, uid, limit: ["уже в окне", "новое сообщение"],
    )

    chat_history = [(user_id, "user", "уже в окне")]
    block = make_brain()._build_earlier_messages_block(chat_id, user_id, chat_history)
    assert "новое сообщение" in block
    assert "уже в окне" not in block


def test_earlier_messages_block_is_capped_and_truncated(monkeypatch):
    from core import brain as brain_mod

    chat_id, user_id = 42, 7
    monkeypatch.setattr(brain_mod, "PERSONALIZATION_EARLIER_MESSAGES_COUNT", 2)
    monkeypatch.setattr(brain_mod, "PERSONALIZATION_EARLIER_MESSAGE_CHARS", 10)
    monkeypatch.setattr(brain_mod, "get_recent_user_messages", lambda *a, **kw: [])
    monkeypatch.setattr(
        brain_mod.memory,
        "get_user_earlier_messages",
        lambda cid, uid, limit: ["a" * 50, "b" * 50, "c" * 50],
    )

    block = make_brain()._build_earlier_messages_block(chat_id, user_id, chat_history=[])
    # Capped to 2 snippets, each truncated to 10 chars.
    assert block.count('"') == 4
    assert "a" * 50 not in block
    assert "a" * 10 in block or "b" * 10 in block


def test_earlier_messages_block_empty_when_nothing_to_add(monkeypatch):
    from core import brain as brain_mod

    monkeypatch.setattr(brain_mod, "get_recent_user_messages", lambda *a, **kw: [])
    monkeypatch.setattr(brain_mod.memory, "get_user_earlier_messages", lambda cid, uid, limit: [])

    block = make_brain()._build_earlier_messages_block(1, 2, chat_history=[])
    assert block == ""


def test_earlier_messages_block_falls_back_to_db_supplement(monkeypatch):
    """When memory doesn't hold enough of this user's own turns, the DB
    (messages table) supplements the remainder."""
    from core import brain as brain_mod

    monkeypatch.setattr(brain_mod, "PERSONALIZATION_EARLIER_MESSAGES_COUNT", 3)
    monkeypatch.setattr(brain_mod.memory, "get_user_earlier_messages", lambda cid, uid, limit: ["из памяти"])
    monkeypatch.setattr(brain_mod, "get_recent_user_messages", lambda cid, uid, limit, **kw: ["из базы данных"])

    block = make_brain()._build_earlier_messages_block(1, 2, chat_history=[])
    assert "из памяти" in block
    assert "из базы данных" in block


# --------------------------------------------------
# _format_facts — compact rendering of structured facts
# --------------------------------------------------


def test_format_facts_renders_compact_line():
    facts = {"name": "Иван", "experience": "advanced", "topics": ["кометы", "туманности"]}
    rendered = TARSBrain._format_facts(facts)
    assert "name: Иван" in rendered
    assert "experience: advanced" in rendered
    assert "topics: кометы, туманности" in rendered


def test_format_facts_omits_empty_values():
    rendered = TARSBrain._format_facts({"name": "", "location": "Москва"})
    assert "name" not in rendered
    assert "location: Москва" in rendered


def test_format_facts_empty_dict_returns_empty_string():
    assert TARSBrain._format_facts({}) == ""
    assert TARSBrain._format_facts(None) == ""


# --------------------------------------------------
# _apply_profile_update — structured facts merge/validation
# --------------------------------------------------


def test_apply_profile_update_applies_valid_facts_dict(monkeypatch):
    from core import brain as brain_mod

    captured = {}
    monkeypatch.setattr(brain_mod, "db_update_user_facts", lambda user_id, facts: captured.setdefault("facts", facts))

    make_brain()._apply_profile_update(2, {"facts": {"location": "Москва", "experience": "beginner"}})
    assert captured["facts"] == {"location": "Москва", "experience": "beginner"}


def test_apply_profile_update_ignores_non_dict_facts(monkeypatch, caplog):
    from core import brain as brain_mod

    called = []
    monkeypatch.setattr(brain_mod, "db_update_user_facts", lambda *a, **kw: called.append(True))

    with caplog.at_level(logging.WARNING):
        make_brain()._apply_profile_update(2, {"facts": "not a dict"})

    assert not called
    assert any("facts" in rec.message for rec in caplog.records)


# --------------------------------------------------
# PROFILE_FULL_UPDATE_INTERVAL — controls how often the full-update schema
# (profile_update/notes/facts) is used, in addition to always on message 0
# --------------------------------------------------


def test_full_update_interval_setting_is_respected(monkeypatch):
    from core import brain as brain_mod

    monkeypatch.setattr(brain_mod, "PROFILE_FULL_UPDATE_INTERVAL", 2)

    def fake_build_user_context(self, chat_id, user_id, identity, message_id=None):
        return [], "ID", "PROFILE", {"message_count": 2}, {}, []

    monkeypatch.setattr(brain_mod.TARSBrain, "_build_user_context", fake_build_user_context)

    captured = {}

    def fake_call(self, kind, messages, **kw):
        captured["messages"] = messages
        return '{"reply": "ok"}'

    monkeypatch.setattr(brain_mod.TARSBrain, "_call_llm", fake_call)
    monkeypatch.setattr(brain_mod.memory, "add_chat_memory", lambda *a, **kw: None)
    monkeypatch.setattr(brain_mod, "db_increment_message_count", lambda *a, **kw: None)
    monkeypatch.setattr(brain_mod, "db_update_user_profile", lambda *a, **kw: None)
    monkeypatch.setattr(brain_mod, "db_update_user_notes", lambda *a, **kw: None)
    monkeypatch.setattr(brain_mod, "db_update_user_facts", lambda *a, **kw: None)

    brain_mod.brain.think(chat_id=1, user_id=2, user_message="hi", identity={"id": 2})

    # message_count=2 % PROFILE_FULL_UPDATE_INTERVAL=2 == 0 -> full-update schema used.
    assert '"profile_update"' in captured["messages"][0]["content"]


def test_full_update_interval_skips_on_off_turns(monkeypatch):
    from core import brain as brain_mod

    monkeypatch.setattr(brain_mod, "PROFILE_FULL_UPDATE_INTERVAL", 3)

    def fake_build_user_context(self, chat_id, user_id, identity, message_id=None):
        return [], "ID", "PROFILE", {"message_count": 1}, {}, []

    monkeypatch.setattr(brain_mod.TARSBrain, "_build_user_context", fake_build_user_context)

    captured = {}

    def fake_call(self, kind, messages, **kw):
        captured["messages"] = messages
        return '{"reply": "ok"}'

    monkeypatch.setattr(brain_mod.TARSBrain, "_call_llm", fake_call)
    monkeypatch.setattr(brain_mod.memory, "add_chat_memory", lambda *a, **kw: None)
    monkeypatch.setattr(brain_mod, "db_increment_message_count", lambda *a, **kw: None)

    brain_mod.brain.think(chat_id=1, user_id=2, user_message="hi", identity={"id": 2})

    assert '"profile_update"' not in captured["messages"][0]["content"]


def test_process_llm_response_treats_null_or_non_string_reply_as_error(monkeypatch):
    from core import brain as brain_mod

    monkeypatch.setattr(brain_mod.memory, "add_chat_memory", lambda *a, **kw: None)
    monkeypatch.setattr(brain_mod, "db_increment_message_count", lambda *a, **kw: None)

    brain = make_brain()
    for raw in ('{"reply": null}', '{"reply": ["a"]}', '["not", "an", "object"]'):
        monkeypatch.setattr(brain_mod.TARSBrain, "_call_llm", lambda self, *a, _raw=raw, **kw: _raw)
        reply, err = brain._process_llm_response(
            "text",
            [{"role": "system", "content": "SYS"}],
            temperature=0.8,
            max_tokens=100,
            top_p=0.9,
            chat_id=1,
            user_id=2,
            user_input="hi",
        )
        assert reply is None
        assert err == brain_mod.LLM_BAD_RESPONSE_REPLY


# --------------------------------------------------
# Group context, speaker label, identity card, notes cap
# --------------------------------------------------

GROUP_PREFIX = "Meanwhile in the chat, since your last reply"


def test_messages_array_places_group_context_before_labeled_current_turn():
    history = [(1, "user", "привет"), (1, "assistant", "здравствуй")]
    messages = make_brain()._build_messages_array(
        history,
        "как дела?",
        "SYS",
        user_names={1: "Анна"},
        group_lines=["Борис: смотрели Юпитер?"],
        current_name="Иван",
    )

    assert [m["role"] for m in messages] == ["system", "user", "assistant", "system", "user"]
    assert messages[3]["content"].startswith(GROUP_PREFIX)
    assert messages[3]["content"].endswith("Борис: смотрели Юпитер?")
    assert messages[4] == {"role": "user", "content": "Иван: как дела?"}


def test_messages_array_group_context_kept_for_reply_outside_window():
    # A reply to the bot's old message drops history, but the fresh chatter still matters.
    messages = make_brain()._build_messages_array(
        [(1, "user", "старое")],
        "а подробнее?",
        "SYS",
        reply_to_text="давний пост бота",
        group_lines=["Анна: о чём это?"],
        current_name="Иван",
    )

    assert [m["role"] for m in messages] == ["system", "system", "assistant", "user"]
    assert messages[2]["content"] == "давний пост бота"
    assert messages[3]["content"] == "Иван: а подробнее?"


def test_messages_array_label_goes_before_quote_of_another_user():
    messages = make_brain()._build_messages_array(
        [], "согласен?", "SYS", reply_to_text="Луна сегодня яркая", reply_to_is_bot=False, current_name="Иван"
    )
    assert messages[-1]["content"] == 'Иван: (в ответ на сообщение: "Луна сегодня яркая")\nсогласен?'


def test_messages_array_without_group_lines_or_name_unchanged():
    messages = make_brain()._build_messages_array([], "вопрос", "SYS")
    assert messages == [{"role": "system", "content": "SYS"}, {"role": "user", "content": "вопрос"}]


def test_recent_group_lines_since_bot_reply_deduped_and_clipped(monkeypatch):
    from core import brain as brain_mod

    captured = {}

    def fake_since(chat_id, since, limit, exclude_message_id=None):
        captured.update(chat_id=chat_id, since=since, limit=limit, exclude=exclude_message_id)
        return [
            {"user_id": 1, "first_name": "Анна", "username": "", "text": "уже в окне"},
            {"user_id": 2, "first_name": "", "username": "boris", "text": "б" * 500},
            {"user_id": 3, "first_name": "", "username": "", "text": "  "},
            {"user_id": 4, "first_name": "", "username": "", "text": "без имени"},
        ]

    monkeypatch.setattr(brain_mod, "get_chat_messages_since", fake_since)
    monkeypatch.setattr(brain_mod.memory, "last_bot_message_at", lambda cid: 10**12)  # bot spoke "now"
    monkeypatch.setattr(brain_mod, "GROUP_CONTEXT_MESSAGE_CHARS", 50)

    lines, texts = make_brain()._recent_group_lines(-5, [(1, "user", "уже в окне")], message_id=77)

    assert captured == {"chat_id": -5, "since": 10**12, "limit": brain_mod.GROUP_CONTEXT_MESSAGES, "exclude": 77}
    assert lines == ["@boris: " + "б" * 49 + "…", "User#4: без имени"]
    assert texts == {"б" * 500, "без имени"}


def test_recent_group_lines_never_older_than_max_age(monkeypatch):
    from core import brain as brain_mod

    captured = {}
    monkeypatch.setattr(brain_mod.memory, "last_bot_message_at", lambda cid: 0.0)  # bot never spoke
    monkeypatch.setattr(brain_mod.time, "time", lambda: 100_000.0)
    monkeypatch.setattr(
        brain_mod, "get_chat_messages_since", lambda cid, since, limit, **kw: captured.update(since=since) or []
    )

    assert make_brain()._recent_group_lines(1, []) == ([], set())
    assert captured["since"] == 100_000.0 - brain_mod.GROUP_CONTEXT_MAX_AGE_SECONDS


def test_recent_group_lines_disabled_or_failing(monkeypatch):
    from core import brain as brain_mod

    def boom(*a, **kw):
        raise RuntimeError("db down")

    monkeypatch.setattr(brain_mod, "get_chat_messages_since", boom)
    assert make_brain()._recent_group_lines(1, []) == ([], set())

    monkeypatch.setattr(brain_mod, "GROUP_CONTEXT_MESSAGES", 0)
    assert make_brain()._recent_group_lines(1, []) == ([], set())


def test_earlier_messages_block_skips_current_message_and_group_texts(monkeypatch):
    from core import brain as brain_mod

    captured = {}

    def fake_db(cid, uid, limit, exclude_message_id=None):
        captured["exclude"] = exclude_message_id
        return ["уже в контексте группы", "по-настоящему раннее"]

    monkeypatch.setattr(brain_mod.memory, "get_user_earlier_messages", lambda cid, uid, limit: [])
    monkeypatch.setattr(brain_mod, "get_recent_user_messages", fake_db)

    block = make_brain()._build_earlier_messages_block(
        1, 2, chat_history=[], exclude_message_id=55, exclude_texts={"уже в контексте группы"}
    )

    assert captured["exclude"] == 55
    assert "по-настоящему раннее" in block
    assert "уже в контексте группы" not in block


def test_format_identity_lists_only_set_fields():
    card = TARSBrain._format_identity(
        {"id": 5, "first_name": "Иван", "last_name": "", "username": "ivan", "language": ""}
    )
    assert card == "- Name: Иван\n- Username: @ivan\n"
    assert "5" not in card
    assert TARSBrain._format_identity({"id": 5}) == "- unknown\n"


def test_display_name_falls_back_to_username():
    assert TARSBrain._display_name({}, {"first_name": "Иван"}) == "Иван"
    assert TARSBrain._display_name({"username": "ivan"}, {"first_name": ""}) == "@ivan"
    assert TARSBrain._display_name({}, {}) == ""


def test_notes_are_capped(monkeypatch):
    from core import brain as brain_mod

    monkeypatch.setattr(brain_mod, "PROFILE_NOTES_MAX_CHARS", 20)
    notes = TARSBrain._normalize_notes("Наблюдает Луну с балкона и собирает телескоп")

    assert len(notes) <= 20
    assert notes.endswith("…")
    assert TARSBrain._normalize_notes("коротко") == "коротко"
