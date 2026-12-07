import pytest

from core.llm.openai_provider import OpenAIProvider, build_payload, is_reasoning_model

MESSAGES = [{"role": "user", "content": "hi"}]


@pytest.mark.parametrize(
    "model, expected",
    [
        ("gpt-6-luna", True),
        ("gpt-6.1-terra", True),
        (" GPT-6-Luna ", True),
        ("gpt-4o-mini", False),
        ("gpt-4o", False),
    ],
)
def test_is_reasoning_model(model, expected):
    assert is_reasoning_model(model) is expected


def test_classic_model_keeps_old_shape():
    payload = build_payload("gpt-4o-mini", MESSAGES, temperature=0.7, max_tokens=200, top_p=0.9, json_mode=True)

    assert payload == {
        "model": "gpt-4o-mini",
        "messages": MESSAGES,
        "temperature": 0.7,
        "max_tokens": 200,
        "top_p": 0.9,
        "response_format": {"type": "json_object"},
    }


def test_reasoning_model_with_effort_none_keeps_sampling():
    payload = build_payload(
        "gpt-6-luna", MESSAGES, temperature=0.7, max_tokens=200, top_p=0.9, json_mode=True, reasoning_effort="none"
    )

    assert payload == {
        "model": "gpt-6-luna",
        "messages": MESSAGES,
        "max_completion_tokens": 200,
        "reasoning_effort": "none",
        "temperature": 0.7,
        "top_p": 0.9,
        "response_format": {"type": "json_object"},
    }
    assert "max_tokens" not in payload


def test_reasoning_model_with_effort_drops_sampling():
    payload = build_payload(
        "gpt-6.1-terra", MESSAGES, temperature=0.7, max_tokens=200, top_p=0.9, json_mode=False, reasoning_effort="low"
    )

    assert payload == {
        "model": "gpt-6.1-terra",
        "messages": MESSAGES,
        "max_completion_tokens": 200,
        "reasoning_effort": "low",
    }


class _OkResponse:
    def json(self):
        return {"choices": [{"finish_reason": "stop", "message": {"content": '{"reply": "ok"}'}}]}


@pytest.mark.parametrize(
    "kind, text_model, vision_model, expected_model",
    [("text", "gpt-6-luna", "gpt-4o-mini", "gpt-6-luna"), ("vision", "gpt-6-luna", "gpt-4o-mini", "gpt-4o-mini")],
)
def test_complete_sends_shape_of_resolved_model(monkeypatch, kind, text_model, vision_model, expected_model):
    monkeypatch.setattr("core.llm.openai_provider.OPENAI_MODEL_TEXT", text_model)
    monkeypatch.setattr("core.llm.openai_provider.OPENAI_MODEL_VISION", vision_model)
    sent = {}

    def fake_post(session, url, headers, payload):
        sent.update(payload)
        return _OkResponse()

    monkeypatch.setattr("core.llm.openai_provider.post_with_retry", fake_post)

    result = OpenAIProvider().complete(MESSAGES, kind=kind, temperature=0.5, max_tokens=10, top_p=1)

    assert result == '{"reply": "ok"}'
    assert sent["model"] == expected_model
    if expected_model.startswith("gpt-6"):
        assert sent["max_completion_tokens"] == 10 and "max_tokens" not in sent
    else:
        assert sent["max_tokens"] == 10 and "reasoning_effort" not in sent
