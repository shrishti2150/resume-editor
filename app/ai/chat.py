"""Streaming chat call. Yields text deltas, then one ChatResult.

The model can answer in text and, when it wants to change the resume, call the
``propose_edits`` tool once. The tool is terminal: its input is returned as an
``EditProposal`` for the user to review; we never send a tool result back.
"""

import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import anthropic
from pydantic import ValidationError

from app.ai.chat_context import ChatRequest
from app.ai.client import AIError, fallback_kwargs, to_ai_error
from app.config import get_settings
from app.resume.patch import PROPOSE_EDITS_TOOL, EditProposal

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ChatResult:
    text: str
    proposal: EditProposal | None = None
    proposal_error: str = ""


def _tool() -> dict[str, Any]:
    tool = dict(PROPOSE_EDITS_TOOL)
    # Stream tool input as it's generated (default for streaming + client tools), but
    # not through a gateway, which may reject the field.
    if not get_settings().anthropic_base_url:
        tool["eager_input_streaming"] = True
    return tool


async def stream_chat(
    client: anthropic.AsyncAnthropic, request: ChatRequest
) -> AsyncIterator[str | ChatResult]:
    """Yield text chunks as they arrive, then a final ChatResult. Raises AIError."""
    settings = get_settings()
    chunks: list[str] = []
    try:
        async with client.beta.messages.stream(
            model=settings.anthropic_model,
            max_tokens=settings.ai_chat_max_tokens,
            system=request.system,
            messages=request.messages,  # type: ignore[arg-type]
            tools=[_tool()],  # type: ignore[list-item]
            tool_choice={"type": "auto"},
            output_config={"effort": "medium"},
            **fallback_kwargs(),
        ) as stream:
            async for event in stream:
                if event.type == "text":
                    chunks.append(event.text)
                    yield event.text
            final = await stream.get_final_message()
    except ValueError:
        # Tool input JSON the SDK couldn't parse at all: keep the text, drop the edits.
        yield ChatResult("".join(chunks), None, "The suggested edits came back garbled. Ask again.")
        return
    except (anthropic.APIError, TypeError) as exc:
        raise to_ai_error(exc, "chat") from exc

    # Streamed messages may not carry _request_id; log the message ID as a fallback.
    request_id = getattr(final, "_request_id", None) or getattr(final, "id", None)
    logger.info("chat reply request_id=%s stop_reason=%s", request_id, final.stop_reason)
    if final.stop_reason == "refusal":
        raise AIError("The assistant couldn't help with that request.")

    text = "".join(b.text for b in final.content if b.type == "text")
    tool_uses = [b for b in final.content if b.type == "tool_use" and b.name == "propose_edits"]
    if not tool_uses:
        yield ChatResult(text)
        return
    if final.stop_reason == "max_tokens":
        yield ChatResult(text, None, "The suggested edits were cut off. Ask for fewer at a time.")
        return
    try:
        # The SDK's tolerant parser can return a mistyped input: validate it.
        proposal = EditProposal.model_validate(tool_uses[-1].input)
    except ValidationError:
        yield ChatResult(text, None, "The suggested edits weren't in a usable format. Ask again.")
        return
    yield ChatResult(text, proposal)
