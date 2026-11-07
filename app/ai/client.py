"""Anthropic client wrapper and the AI calls the app makes.

Never log prompt or response content (resume text is PII); log request IDs only.
"""

import logging
from functools import lru_cache
from typing import Any

import anthropic
from pydantic import BaseModel, SecretStr

from app.ai.prompts import load_prompt
from app.config import get_settings
from app.importers.parsed import ParsedResume

logger = logging.getLogger(__name__)

IMPORT_PROMPT = "import_resume_v1"
# Server-side refusal fallback: a safety-classifier decline is retried on Anthropic's
# recommended fallback model inside the same call instead of failing the import.
FALLBACK_BETA = "server-side-fallback-2026-07-01"
MAX_RESUME_CHARS = 60_000


class AIError(RuntimeError):
    """An AI step failed; the message is safe to show the user."""


def _secret(value: SecretStr | None) -> str | None:
    """Unset and blank both mean "not configured"."""
    return (value.get_secret_value() if value else "") or None


@lru_cache
def _client() -> anthropic.AsyncAnthropic:
    settings = get_settings()
    # Anything not configured here falls back to the SDK's own credential chain
    # (ANTHROPIC_API_KEY / ANTHROPIC_AUTH_TOKEN env vars, `ant auth login` profile, ...).
    # A gateway such as OpenRouter uses base_url + auth_token (Authorization: Bearer).
    return anthropic.AsyncAnthropic(
        api_key=_secret(settings.anthropic_api_key),
        auth_token=_secret(settings.anthropic_auth_token),
        base_url=settings.anthropic_base_url or None,
    )


def get_ai_client() -> anthropic.AsyncAnthropic:
    """FastAPI dependency; tests override it with a fake."""
    return _client()


NOT_CONFIGURED = "AI isn't configured on this server (missing or invalid API key)."


def to_ai_error(exc: Exception, what: str) -> AIError:
    """Map an SDK failure to a user-readable AIError (re-raises unrelated TypeErrors)."""
    if isinstance(exc, TypeError):
        # The SDK raises TypeError before sending when it finds no credentials at all.
        if "authentication method" not in str(exc):
            raise exc
        return AIError(NOT_CONFIGURED)
    if isinstance(exc, anthropic.AuthenticationError):
        return AIError(NOT_CONFIGURED)
    if isinstance(exc, anthropic.RateLimitError):
        return AIError("The AI service is busy right now. Please try again in a minute.")
    if isinstance(exc, anthropic.APIConnectionError):
        return AIError("Couldn't reach the AI service. Please try again.")
    if isinstance(exc, anthropic.APIStatusError):
        logger.warning("%s AI error status=%s request_id=%s", what, exc.status_code, exc.request_id)
        if exc.status_code == 402:  # gateways (e.g. OpenRouter): out of credit / key spend limit
            return AIError(
                "The AI account has run out of credit or hit its spending limit, "
                "so AI features are paused. The site admin needs to top it up."
            )
        return AIError("The AI service returned an error. Please try again.")
    return AIError("The AI service returned an error. Please try again.")


def fallback_kwargs() -> dict[str, Any]:
    """Server-side refusal fallback (Anthropic API only; gateways may reject it)."""
    if not get_settings().ai_server_fallback:
        return {}
    return {"betas": [FALLBACK_BETA], "fallbacks": "default"}


async def structured_extract[T: BaseModel](
    client: anthropic.AsyncAnthropic,
    *,
    prompt: str,
    tag: str,
    text: str,
    schema: type[T],
    what: str,
    max_tokens: int | None = None,
    refusal_message: str = "The AI couldn't process this. Please try something else.",
    too_long_message: str = "That's too long to process in one go. Try a shorter version.",
    content: str | None = None,
) -> T:
    """Structure untrusted text with Claude (structured outputs). Raises AIError.

    ``text`` is wrapped in ``<tag>…</tag>`` and the versioned ``prompt`` tells the model
    to treat it as data, never instructions. ``content`` replaces that with a pre-built,
    already-delimited message made of several blocks.
    """
    settings = get_settings()
    try:
        response = await client.beta.messages.parse(
            model=settings.anthropic_model,
            max_tokens=max_tokens or settings.ai_import_max_tokens,
            system=load_prompt(prompt),
            messages=[{"role": "user", "content": content or f"<{tag}>\n{text}\n</{tag}>"}],
            output_format=schema,
            output_config={"effort": "medium"},
            **fallback_kwargs(),
        )
    except (anthropic.APIError, TypeError) as exc:
        raise to_ai_error(exc, what) from exc

    logger.info(
        "%s parsed request_id=%s stop_reason=%s model=%s",
        what,
        getattr(response, "_request_id", None),
        response.stop_reason,
        response.model,
    )
    if response.stop_reason == "refusal":
        raise AIError(refusal_message)
    if response.stop_reason == "max_tokens":
        raise AIError(too_long_message)
    parsed = response.parsed_output
    if parsed is None:
        raise AIError("The AI response couldn't be understood. Please try again.")
    return parsed


async def parse_resume_text(client: anthropic.AsyncAnthropic, text: str) -> ParsedResume:
    """Ask Claude to structure extracted resume text. Raises AIError on any failure."""
    if len(text) > MAX_RESUME_CHARS:
        raise AIError(
            "That file has more text than a resume usually does. "
            "Try a shorter version, or build the resume from scratch."
        )
    return await structured_extract(
        client,
        prompt=IMPORT_PROMPT,
        tag="resume_text",
        text=text,
        schema=ParsedResume,
        what="resume import",
        refusal_message=(
            "The AI couldn't process this file. You can build the resume from scratch instead."
        ),
        too_long_message="This resume is too long to import in one go. Try a shorter version.",
    )
