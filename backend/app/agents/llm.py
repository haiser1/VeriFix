"""Provider-neutral structured-output LLM client.

The implementation uses an OpenAI-compatible Chat Completions endpoint so the
same code works with OpenAI, OpenRouter, Groq, local Ollama, or any compatible
gateway. Prompts are scrubbed before transmission; API keys are only sent in
headers and are never logged or persisted by this module.
"""

from __future__ import annotations

import asyncio
import json
import re
from typing import Protocol, TypeVar

import httpx
from pydantic import BaseModel, ValidationError
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from app.config import LLMRuntime
from app.core.config_resolver import ResolvedProjectConfig
from app.ingestion.scrubber import scrub_text

T = TypeVar("T", bound=BaseModel)

_PROVIDER_BASES = {
    "openai": "https://api.openai.com/v1",
    "openai_compatible": "",
    "openrouter": "https://openrouter.ai/api/v1",
    "groq": "https://api.groq.com/openai/v1",
    "ollama": "http://localhost:11434/v1",
    "google": "https://generativelanguage.googleapis.com/v1beta/openai/",
}
_JSON_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)
_MAX_OUTPUT_TOKEN_LIMIT = 16_384


class LLMError(RuntimeError):
    """Raised when an LLM response is unavailable or invalid."""


class LLMNotConfigured(LLMError):
    """Raised when no provider/model/key is available for a project."""


class _TransientLLMError(Exception):
    pass


class _InvalidLLMOutput(LLMError):
    pass


class _OutputTruncated(_InvalidLLMOutput):
    pass


class LLMClient(Protocol):
    async def complete_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_model: type[T],
    ) -> T: ...

    async def aclose(self) -> None: ...


def build_llm(
    runtime: LLMRuntime,
    config: ResolvedProjectConfig,
    http_client: httpx.AsyncClient | None = None,
) -> LLMClient:
    """Build the configured client; fail closed with an actionable error."""
    provider = (config.llm.provider or "").strip().lower()
    model = (config.llm.reasoning_model or config.llm.fast_model or "").strip()
    api_key = (config.llm.api_key or "").strip()
    if not provider:
        raise LLMNotConfigured("No LLM provider is configured for this project")
    if not model:
        raise LLMNotConfigured("No LLM model is configured for this project")
    if provider not in _PROVIDER_BASES:
        raise LLMNotConfigured(f"Unsupported LLM provider: {provider}")
    if not api_key and provider != "ollama":
        raise LLMNotConfigured("An LLM API key is required for this provider")

    base_url = (
        (config.llm.base_url or runtime.api_base or _PROVIDER_BASES[provider]).strip().rstrip("/")
    )
    if not base_url:
        raise LLMNotConfigured("LLM_API_BASE is required for the openai_compatible provider")
    return OpenAICompatibleLLM(
        api_key=api_key,
        model=model,
        base_url=base_url,
        timeout_seconds=runtime.timeout_seconds,
        max_output_tokens=runtime.max_output_tokens,
        http_client=http_client,
    )


class OpenAICompatibleLLM:
    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        base_url: str,
        timeout_seconds: int,
        max_output_tokens: int,
        max_attempts: int = 3,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._model = model
        self._max_output_tokens = max_output_tokens
        self._max_attempts = max(1, max_attempts)
        self._owns_client = http_client is None
        headers = {
            "Content-Type": "application/json",
            "User-Agent": "VeriFix-Agent",
        }
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        self._client = http_client or httpx.AsyncClient(
            base_url=base_url,
            timeout=httpx.Timeout(float(timeout_seconds)),
            headers=headers,
        )

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def complete_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_model: type[T],
    ) -> T:
        schema_text = json.dumps(
            response_model.model_json_schema(),
            sort_keys=True,
            separators=(",", ":"),
        )
        messages = [
            {
                "role": "system",
                "content": (
                    f"{scrub_text(system_prompt)}\n\n"
                    "Return only one JSON object. It must conform exactly to this "
                    f"JSON Schema:\n{schema_text}"
                ),
            },
            {"role": "user", "content": scrub_text(user_prompt)},
        ]
        last_error = "LLM returned no usable structured output"
        max_tokens = self._max_output_tokens
        corrections: list[str] = []
        for attempt in range(1, self._max_attempts + 1):
            attempt_messages = [*messages, *({"role": "user", "content": c} for c in corrections)]
            payload = {
                "model": self._model,
                "messages": attempt_messages,
                "temperature": 0,
                "max_tokens": max_tokens,
                "response_format": {"type": "json_object"},
            }
            content = ""
            try:
                data = await self._request(payload)
                content = _extract_content(data)
                return response_model.model_validate_json(_strip_json_fence(content))
            except _OutputTruncated as exc:
                last_error = str(exc)
                max_tokens = _grow_token_budget(max_tokens, self._max_output_tokens)
                corrections.append(
                    "Your previous response was cut off mid-JSON. Emit a shorter "
                    "JSON object with only the required fields."
                )
            except _InvalidLLMOutput as exc:
                last_error = str(exc)
                corrections.append(
                    "Your previous response was not a usable JSON object. "
                    "Return one non-empty JSON object only."
                )
            except (ValidationError, ValueError, json.JSONDecodeError) as exc:
                last_error = f"LLM returned invalid structured output: {exc}"
                if content and not _is_complete_json(content):
                    # Gateways can report finish_reason="stop" on output they
                    # cut mid-JSON, so only the token budget can recover it.
                    max_tokens = _grow_token_budget(max_tokens, self._max_output_tokens)
                    corrections.append(
                        "Your previous response was cut off mid-JSON. Emit a "
                        "shorter JSON object with only the required fields."
                    )
                else:
                    corrections.append(
                        "Your previous response did not satisfy the JSON Schema. "
                        f"Here is the validation error:\n{exc}\n"
                        "Return a corrected JSON object with every required field "
                        "populated and no extra keys."
                    )
            except _TransientLLMError as exc:
                last_error = f"LLM unavailable after transport retries: {exc}"
                corrections.append(
                    "The previous request failed in transit. Return one non-empty "
                    "JSON object only."
                )
            if attempt < self._max_attempts:
                await asyncio.sleep(min(0.4 * attempt, 2.0))
        raise LLMError(last_error)

    @retry(
        retry=retry_if_exception_type(_TransientLLMError),
        wait=wait_exponential(multiplier=0.3, min=0.3, max=3.0),
        stop=stop_after_attempt(3),
        reraise=True,
    )
    async def _request(self, payload: dict[str, object]) -> object:
        try:
            response = await self._client.post("/chat/completions", json=payload)
        except httpx.HTTPError as exc:
            raise _TransientLLMError(str(exc)) from exc
        if response.status_code in {408, 409, 429, 500, 502, 503, 504, 520, 521, 522, 524}:
            raise _TransientLLMError(f"HTTP {response.status_code}")
        if response.status_code >= 400:
            raise LLMError(
                f"LLM API returned HTTP {response.status_code}: {scrub_text(response.text)[:300]}"
            )
        try:
            return response.json()
        except ValueError as exc:
            raise LLMError("LLM API returned non-JSON response") from exc


def _extract_content(data: object) -> str:
    if not isinstance(data, dict):
        raise _InvalidLLMOutput("LLM response is not a JSON object")
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        raise _InvalidLLMOutput("LLM response has no choices")
    first = choices[0]
    if not isinstance(first, dict):
        raise _InvalidLLMOutput("LLM response choice is malformed")
    message = first.get("message")
    if not isinstance(message, dict):
        raise _InvalidLLMOutput("LLM response has no message")
    finish_reason = first.get("finish_reason")
    if finish_reason == "length":
        raise _OutputTruncated("LLM output was truncated at max_tokens before completing JSON")
    content = message.get("content")
    if not isinstance(content, str) or not content.strip():
        detail = f" (finish_reason={finish_reason!r})" if finish_reason else ""
        raise _InvalidLLMOutput(f"LLM response content is empty{detail}")
    return content


def _strip_json_fence(content: str) -> str:
    text = content.strip()
    if text.startswith("```"):
        text = _JSON_FENCE.sub("", text).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("No JSON object found in LLM response")
    return text[start : end + 1]


def _is_complete_json(content: str) -> bool:
    """True when the content parses as a complete JSON object."""
    try:
        json.loads(_strip_json_fence(content))
    except (ValueError, json.JSONDecodeError):
        return False
    return True


def _grow_token_budget(current: int, configured: int) -> int:
    """Grow the token budget, capped so a retry cannot run away."""
    return min(current * 2, max(_MAX_OUTPUT_TOKEN_LIMIT, configured))
