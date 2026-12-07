"""TARS character texts (core.prompts) and the closing reminder/attitude turn (core.brain)."""

import core.brain as brain_mod
from core.personality_engine import PersonalityEngine
from core.prompts import (
    TARS_ATTITUDES,
    TARS_REMINDER,
    build_general_system_prompt,
    build_me_prompt,
    build_proactive_prompt,
    build_proactive_reply_prompt,
    build_reply_only_system_prompt,
)


def test_prompts_carry_the_tars_character():
    for prompt in (build_general_system_prompt("id", "profile"), build_reply_only_system_prompt("id", "profile")):
        assert 'You are TARS, an autonomous robot from the movie "Interstellar".' in prompt
        assert "calm and direct in tone" in prompt
        assert "Subtle dry humor" in prompt
        assert '"ТАРС"/"TARS"/"Тарс*"' in prompt
    assert "dry, precise, slightly ironic" in build_proactive_prompt(["a"], "t")
    assert "dry, precise, slightly ironic" in build_proactive_reply_prompt(["a"], "u", "x", "t")
    assert "calm and direct in tone" in build_me_prompt("card")


def test_prompts_survive_braces_in_values():
    # Character texts and the user card are passed to str.format as values, not template text.
    assert "{not a field}" in build_general_system_prompt("{not a field}", "profile")


def test_attitudes_cover_every_key_the_engine_produces():
    keys = set(PersonalityEngine._MOOD_TO_ATTITUDE.values()) | {
        "rude",
        "provocative",
        "offtopic",
        "spammer",
        "friend",
        "newcomer",
        "regular",
        "expert",
        "beginner",
    }
    assert keys <= set(TARS_ATTITUDES)
    assert all(text.strip() for text in TARS_ATTITUDES.values())


def test_reminder_is_sent_right_after_the_user_turn():
    history = [(5, "user", "q"), (5, "assistant", "old voice")]
    msgs = brain_mod.brain._build_messages_array(history, "now", "SYS")
    assert msgs[-1] == {"role": "system", "content": TARS_REMINDER}
    assert msgs[-2] == {"role": "user", "content": "now"}
    # Ancient-reply path (quoted text not in the window) gets the reminder too.
    msgs = brain_mod.brain._build_messages_array(history, "now", "SYS", reply_to_text="a long-gone bot message")
    assert msgs[-1] == {"role": "system", "content": TARS_REMINDER}


def test_no_reminder_turn_when_reminder_is_empty(monkeypatch):
    monkeypatch.setattr(brain_mod, "TARS_REMINDER", "")
    msgs = brain_mod.brain._build_messages_array([(5, "user", "q"), (5, "assistant", "a")], "now", "SYS")
    assert all(m["role"] != "system" for m in msgs[1:])


def test_attitude_note_joins_the_reminder_turn():
    msgs = brain_mod.brain._build_messages_array([], "now", "SYS", attitude_note="NOTE")
    assert msgs[-1] == {"role": "system", "content": TARS_REMINDER + "\n\nNOTE"}
