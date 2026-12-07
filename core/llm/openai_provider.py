import requests

from config.settings import OPENAI_API_KEY, OPENAI_MODEL_TEXT, OPENAI_MODEL_VISION, OPENAI_REASONING_EFFORT
from core.llm.base import (
    LLMProvider,
    LLMQuotaExceededError,
    build_session,
    extract_message_content,
    is_quota_error,
    post_with_retry,
)

# Model name prefixes of OpenAI reasoning models that use the newer
# chat-completions parameter shape (see build_payload). Checked against the live
# API for gpt-6-luna and gpt-6.1-terra on 2026-11-19.
_REASONING_MODEL_PREFIXES = ("gpt-6",)


def is_reasoning_model(model: str) -> bool:
    return model.strip().lower().startswith(_REASONING_MODEL_PREFIXES)


def build_payload(
    model: str,
    messages: list,
    *,
    temperature: float,
    max_tokens: int,
    top_p: float,
    json_mode: bool,
    reasoning_effort: str = OPENAI_REASONING_EFFORT,
) -> dict:
    """Builds the chat-completions request body for `model`.

    Classic models (gpt-4o-mini) take `max_tokens`. Reasoning models (gpt-6*)
    reject `max_tokens` and want `max_completion_tokens`; they also reject a
    custom `temperature`/`top_p` unless `reasoning_effort` is "none". So for
    them we send `reasoning_effort` and drop the sampling knobs when reasoning
    is on (reasoning tokens then count against the completion cap).
    """
    payload = {"model": model, "messages": messages}

    if is_reasoning_model(model):
        payload["max_completion_tokens"] = max_tokens
        payload["reasoning_effort"] = reasoning_effort
        if reasoning_effort == "none":
            payload["temperature"] = temperature
            payload["top_p"] = top_p
    else:
        payload["temperature"] = temperature
        payload["max_tokens"] = max_tokens
        payload["top_p"] = top_p

    if json_mode:
        payload["response_format"] = {"type": "json_object"}

    return payload


class OpenAIProvider(LLMProvider):
    name = "openai"

    API_URL = "https://api.openai.com/v1/chat/completions"

    def __init__(self):
        self._session = build_session()
        self._headers = {
            "Authorization": f"Bearer {OPENAI_API_KEY}",
            "Content-Type": "application/json",
        }

    def complete(
        self,
        messages: list,
        *,
        kind: str = "text",
        temperature: float,
        max_tokens: int,
        top_p: float,
        json_mode: bool = True,
    ) -> str:
        model = OPENAI_MODEL_VISION if kind == "vision" else OPENAI_MODEL_TEXT

        payload = build_payload(
            model, messages, temperature=temperature, max_tokens=max_tokens, top_p=top_p, json_mode=json_mode
        )

        try:
            response = post_with_retry(self._session, self.API_URL, self._headers, payload)
        except requests.exceptions.HTTPError as e:
            if is_quota_error(e.response):
                raise LLMQuotaExceededError(f"{self.name}: {e}") from e
            raise

        return extract_message_content(response.json(), self.name)
