"""Compact, provider-neutral interview chat interface."""
from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass
from typing import Protocol

import config as app_config
from storage import user_settings


_log = logging.getLogger(__name__)


FAILURE_TAGS = {
    "ANSWER_FIRST", "RAMBLE", "DID_NOT_ANSWER", "KNOWLEDGE_GAP",
    "EVIDENCE_GAP", "WEAK_MECHANISM", "UNSUPPORTED_ASSERTION",
    "FAILED_PUSHBACK", "IMPLEMENTATION_GAP", "TOO_HEDGED", "OVERCONFIDENT",
}


class InterviewProviderError(RuntimeError):
    """The provider/transport call itself failed (network, auth, rate limit).

    Nothing about the candidate's answer is implicated; the caller may safely
    retry, and no evaluation should be saved.
    """


class InterviewOutputError(RuntimeError):
    """The model returned unusable structured output after the single repair.

    Distinct from a provider/transport failure: the call succeeded but the
    content could not be turned into a valid evaluation, so nothing is saved.
    """

# Each OpenRouter entry was smoke-tested with the app's own call shape (reasoning
# disabled, JSON mode, 450-token budget). qwen/qwen4-max is left out: none of its
# endpoints offer zero data retention, which this account requires.
INTERVIEW_MODELS_OPENROUTER = [
    "z-ai/glm-5.4",
    "z-ai/glm-5.3",
    "deepseek/deepseek-v4.1-flash",
    "deepseek/deepseek-v4-pro-0813",
    "moonshotai/kimi-k3.1-pro",
]

INTERVIEW_MODELS_OPENCODE_GO = [
    "glm-5.4",
    "glm-5.3",
    "deepseek-v4.1-flash",
    "deepseek-v4-pro",
    "kimi-k3.1-pro",
]


def model_choices(provider: str) -> list[str]:
    """The curated chat-model list for a provider (Practice picker and Settings)."""
    if provider == app_config.LLM_PROVIDER_OPENCODE_GO:
        return list(INTERVIEW_MODELS_OPENCODE_GO)
    return list(INTERVIEW_MODELS_OPENROUTER)


@dataclass
class CompletionOptions:
    model: str
    max_tokens: int = 500
    temperature: float = 0.4
    json_mode: bool = True


class LLMProvider(Protocol):
    def complete(self, messages: list[dict[str, str]], options: CompletionOptions) -> str: ...


def _env(name: str) -> str:
    return (os.environ.get(name) or "").strip()


def _provider() -> str:
    return user_settings.llm_provider()


def _provider_label() -> str:
    return "OpenRouter" if _provider() == app_config.LLM_PROVIDER_OPENROUTER else "OpenCode Go"


def _interview_models() -> list[str]:
    if _provider() == app_config.LLM_PROVIDER_OPENCODE_GO:
        return INTERVIEW_MODELS_OPENCODE_GO
    return INTERVIEW_MODELS_OPENROUTER


def interview_model(selected: str = "") -> str:
    if selected:
        return selected.strip()
    env_interview = _env("INTERVIEW_MODEL")
    if env_interview:
        return env_interview
    if _provider() == app_config.LLM_PROVIDER_OPENROUTER:
        env_or = _env("OPENROUTER_MODEL")
        if env_or:
            return env_or
    return user_settings.llm_model(_provider()) or _interview_models()[0]


def selectable_models() -> list[str]:
    """Return requested choices plus any environment-configured custom default."""
    configured = interview_model()
    return list(dict.fromkeys([configured, *_interview_models()]))


def grader_model() -> str:
    """Default grader for scored View practice; still user-overridable per session."""
    return user_settings.interview_grader_model()


def available() -> bool:
    return bool(user_settings.llm_api_key(_provider()))


class OpenAICompatibleProvider:
    """Works with OpenRouter, OpenCode Go, or any OpenAI-compatible endpoint."""

    def __init__(self) -> None:
        from openai import OpenAI

        provider = _provider()
        api_key = user_settings.llm_api_key(provider)
        base_url = user_settings.llm_base_url(provider)
        headers = {"X-Title": _env("OPENROUTER_APP_NAME") or "MacroQuantLedger Interview Practice"}
        if provider == app_config.LLM_PROVIDER_OPENROUTER:
            referer = _env("OPENROUTER_HTTP_REFERER")
            if referer:
                headers["HTTP-Referer"] = referer
        self.client = OpenAI(api_key=api_key, base_url=base_url, default_headers=headers)

    def complete(self, messages: list[dict[str, str]], options: CompletionOptions) -> str:
        kwargs = {
            "model": options.model,
            "messages": messages,
            "max_tokens": options.max_tokens,
            "temperature": options.temperature,
        }
        # Reasoning models spend max_tokens on hidden reasoning before emitting
        # any content, leaving these compact turns empty and unparseable. The
        # OpenAI SDK forwards extra_body verbatim and rejects unknown kwargs.
        kwargs["extra_body"] = {"reasoning": {"enabled": False}}
        if options.json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        try:
            response = self.client.chat.completions.create(**kwargs)
        except Exception as exc:
            # Some endpoints reject these optional hints instead of ignoring
            # them; drop only the rejected one, retry once, and never duplicate
            # auth, network, or rate-limit calls.
            lowered = str(exc).lower()
            dropped = False
            if "reasoning" in lowered and "extra_body" in kwargs:
                if "mandatory" in lowered or "cannot be disabled" in lowered:
                    # Some models (e.g. GLM 5.3) refuse to disable reasoning.
                    # Minimize it instead of dropping the hint, so reasoning
                    # cannot silently starve the compact response budget.
                    kwargs["extra_body"] = {"reasoning": {"effort": "minimal"}}
                else:
                    kwargs.pop("extra_body")
                dropped = True
            if ("response_format" in lowered or "json_object" in lowered) and "response_format" in kwargs:
                kwargs.pop("response_format")
                dropped = True
            if not dropped:
                raise InterviewProviderError(f"The interview provider call failed: {exc}") from exc
            try:
                response = self.client.chat.completions.create(**kwargs)
            except Exception as retry_exc:
                raise InterviewProviderError(
                    f"The interview provider call failed: {retry_exc}"
                ) from retry_exc
        if not response.choices:
            raise InterviewProviderError("The interview model returned no response.")
        content = (response.choices[0].message.content or "").strip()
        if not content:
            # Empty content is an output problem, not a provider failure: the
            # call succeeded but emitted nothing, usually because hidden
            # reasoning consumed the whole budget.
            _log.warning(
                "Interview model returned empty content (model=%s): "
                "possible reasoning-budget starvation.", options.model,
            )
            raise InterviewOutputError(
                "The interview model returned empty content; "
                "possible reasoning-budget starvation."
            )
        return content


def default_provider() -> LLMProvider:
    if not available():
        raise RuntimeError(
            f"Set the {_provider_label()} API key via environment variable or in Settings before starting practice."
        )
    return OpenAICompatibleProvider()


def parse_json_response(text: str) -> dict:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.IGNORECASE)
    try:
        value = json.loads(cleaned)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", cleaned, re.DOTALL)
        if not match:
            return {"question": cleaned}
        value = json.loads(match.group(0))
    return value if isinstance(value, dict) else {"question": cleaned}
