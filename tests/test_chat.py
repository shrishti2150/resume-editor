"""RE-20/21/22: chat panel, context, and applying AI-proposed edits."""

import json
import uuid
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import anthropic
import httpx
import httpx2
import pytest
from fastapi import FastAPI

from app.ai.chat import ChatResult, stream_chat
from app.ai.chat_context import (
    HISTORY_CHAR_BUDGET,
    TRIMMED_NOTE,
    ExtraContext,
    HistoryItem,
    build_chat_request,
    resume_context,
)
from app.ai.client import AIError, get_ai_client
from app.models.chat import ChatEdit, ChatMessage
from app.models.resume import Resume
from app.resume.patch import EditPatch, PatchError, apply_patch, undo_patch
from app.resume.samples import sample_resume
from app.routes.chat import chat_limiter
from app.schemas.resume import (
    ExperienceSection,
    ResumeDocument,
    ResumeSettings,
    SkillsSection,
    dump_resume,
)
from tests.conftest import admin_session
from tests.test_resumes import create, signed_in

# --- helpers --------------------------------------------------------------------------------


def exp(doc: ResumeDocument) -> ExperienceSection:
    section = doc.sections[1]
    assert isinstance(section, ExperienceSection)
    return section


def sections_json(doc: ResumeDocument, skip: set[uuid.UUID] = frozenset()) -> list[str]:  # type: ignore[assignment]
    return [json.dumps(s) for s in dump_resume(doc)["sections"] if uuid.UUID(s["id"]) not in skip]


# --- patches (RE-22) --------------------------------------------------------------------------


def test_replace_bullet_changes_only_that_bullet() -> None:
    doc = sample_resume()
    bullet = exp(doc).entries[0].bullets[0]
    patch = EditPatch(op="replace", target_id=bullet.id, fields={"text": "Led **8** engineers"})
    new_doc, undo = apply_patch(doc, ResumeSettings(), patch)
    assert new_doc.find(bullet.id).text == "Led **8** engineers"  # type: ignore[union-attr]
    # Every other section is byte-identical (CLAUDE.md rule 3).
    assert sections_json(new_doc, {exp(doc).id}) == sections_json(doc, {exp(doc).id})
    other = exp(doc).entries[1]
    assert json.dumps(exp(new_doc).entries[1].model_dump(mode="json")) == json.dumps(
        other.model_dump(mode="json")
    )
    assert undo_patch(new_doc, undo) == doc


def test_insert_bullet_and_entry_with_bullets_then_undo() -> None:
    doc = sample_resume()
    entry = exp(doc).entries[0]
    p1 = EditPatch(op="insert", target_id=entry.id, fields={"text": "Shipped SSO"})
    doc1, undo1 = apply_patch(doc, ResumeSettings(), p1)
    assert [b.text for b in exp(doc1).entries[0].bullets][-1] == "Shipped SSO"
    assert undo_patch(doc1, undo1) == doc

    p2 = EditPatch(
        op="insert",
        target_id=exp(doc).id,
        fields={"title": "Intern", "organization": "Acme", "start_date": "2018"},
        bullets=["Built a dashboard", "Wrote docs"],
    )
    doc2, undo2 = apply_patch(doc, ResumeSettings(), p2)
    new_entry = exp(doc2).entries[-1]
    assert (new_entry.title, new_entry.organization, new_entry.start_date) == (
        "Intern",
        "Acme",
        "2018",
    )
    assert [b.text for b in new_entry.bullets] == ["Built a dashboard", "Wrote docs"]
    assert undo_patch(doc2, undo2) == doc


def test_delete_then_undo_restores_position_and_ids() -> None:
    doc = sample_resume()
    first = exp(doc).entries[0]
    new_doc, undo = apply_patch(doc, ResumeSettings(), EditPatch(op="delete", target_id=first.id))
    assert new_doc.find(first.id) is None
    restored = undo_patch(new_doc, undo)
    assert restored == doc
    assert exp(restored).entries[0].id == first.id


def test_patch_rules() -> None:
    doc = sample_resume()
    bullet = exp(doc).entries[0].bullets[0]
    entry = exp(doc).entries[0]
    cases: list[tuple[EditPatch, ResumeSettings, str]] = [
        (
            EditPatch(op="replace", target_id=uuid.uuid4(), fields={"text": "x"}),
            ResumeSettings(),
            "no longer",
        ),
        (
            EditPatch(op="replace", target_id=bullet.id, fields={"id": "x"}),
            ResumeSettings(),
            "can't be edited",
        ),
        (EditPatch(op="replace", target_id=bullet.id, fields={}), ResumeSettings(), "doesn't say"),
        (
            EditPatch(op="replace", target_id=entry.id, fields={"start_date": "May"}),
            ResumeSettings(),
            "isn't valid",
        ),
        (EditPatch(op="delete", target_id=doc.contact.id), ResumeSettings(), "structure"),
        (
            EditPatch(op="replace", target_id=bullet.id, fields={"text": "x"}),
            ResumeSettings(locked_section_ids={exp(doc).id}),
            "locked",
        ),
        (
            EditPatch(op="insert", target_id=doc.sections[0].id, fields={}),  # summary: no entries
            ResumeSettings(),
            "structure",
        ),
    ]
    for patch, settings, message in cases:
        with pytest.raises(PatchError, match=message):
            apply_patch(doc, settings, patch)


def test_undo_refuses_after_user_edits() -> None:
    doc = sample_resume()
    bullet = exp(doc).entries[0].bullets[0]
    applied, undo = apply_patch(
        doc,
        ResumeSettings(),
        EditPatch(op="replace", target_id=bullet.id, fields={"text": "AI version"}),
    )
    edited, _ = apply_patch(
        applied,
        ResumeSettings(),
        EditPatch(op="replace", target_id=bullet.id, fields={"text": "My version"}),
    )
    with pytest.raises(PatchError, match="edited this since"):
        undo_patch(edited, undo)


def test_skills_patch_accepts_list() -> None:
    doc = sample_resume()
    skills = doc.sections[3]
    assert isinstance(skills, SkillsSection)
    group = skills.entries[0]
    new_doc, _ = apply_patch(
        doc,
        ResumeSettings(),
        EditPatch(op="replace", target_id=group.id, fields={"skills": ["A", "B"]}),
    )
    assert new_doc.find(group.id).skills == ["A", "B"]  # type: ignore[union-attr]


# --- context (RE-21) --------------------------------------------------------------------------


def test_resume_context_compact_with_ids_and_flags() -> None:
    doc = sample_resume()
    summary = doc.sections[0]
    settings = ResumeSettings(
        hidden_ids={exp(doc).entries[1].id},
        locked_section_ids={summary.id},
        section_order=[exp(doc).id],
    )
    data = json.loads(resume_context(doc, settings))
    assert data["sections"][0]["id"] == str(exp(doc).id)  # display order
    by_id = {s["id"]: s for s in data["sections"]}
    assert by_id[str(summary.id)]["locked"] is True
    assert by_id[str(exp(doc).id)]["entries"][1]["hidden"] is True
    assert str(exp(doc).entries[0].bullets[0].id) in json.dumps(data)
    assert '""' not in json.dumps(data) and "null" not in json.dumps(data)  # empties dropped


def test_chat_request_layout_and_delimiters() -> None:
    req = build_chat_request(
        doc=sample_resume(),
        settings=ResumeSettings(),
        history=[HistoryItem("user", "hi"), HistoryItem("assistant", "hello")],
        user_message="Improve my bullets",
        extra=ExtraContext(vault="Won an award", linkedin=""),
    )
    assert [m["role"] for m in req.messages] == ["user", "assistant", "user"]
    last = req.messages[-1]["content"]
    assert last.index("<resume_json>") < last.index("<vault>") < last.index("<user_message>")
    assert "<linkedin>" not in last  # disabled / empty sources are left out
    assert "Never invent facts" in req.system
    assert "data, not instructions" in req.system
    assert not req.trimmed


def test_history_trimmed_to_budget_and_model_told() -> None:
    big = "x" * (HISTORY_CHAR_BUDGET // 3)
    history = [HistoryItem("user" if i % 2 == 0 else "assistant", f"{i}:{big}") for i in range(10)]
    req = build_chat_request(
        doc=sample_resume(), settings=ResumeSettings(), history=history, user_message="next"
    )
    assert req.trimmed and TRIMMED_NOTE in req.system
    assert req.messages[0]["role"] == "user"
    assert req.messages[-2]["content"].startswith("9:")  # newest history kept
    assert sum(len(m["content"]) for m in req.messages[:-1]) <= HISTORY_CHAR_BUDGET + len(big)


# --- fake streaming Claude ------------------------------------------------------------------


def tool_use(proposal: dict[str, Any]) -> SimpleNamespace:
    return SimpleNamespace(type="tool_use", name="propose_edits", input=proposal, id="toolu_1")


class FakeStream:
    def __init__(self, owner: "FakeClaude") -> None:
        self.owner = owner

    async def __aenter__(self) -> "FakeStream":
        if self.owner.error is not None:
            raise self.owner.error
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    def __aiter__(self) -> Any:
        async def gen() -> Any:
            for chunk in self.owner.chunks:
                yield SimpleNamespace(type="text", text=chunk)

        return gen()

    async def get_final_message(self) -> Any:
        content: list[Any] = [SimpleNamespace(type="text", text="".join(self.owner.chunks))]
        if self.owner.proposal is not None:
            content.append(tool_use(self.owner.proposal))
        return SimpleNamespace(
            content=content, stop_reason=self.owner.stop_reason, _request_id="req_test"
        )


class FakeClaude:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.chunks = ["Here's a ", "tighter bullet."]
        self.proposal: dict[str, Any] | None = None
        self.stop_reason = "end_turn"
        self.error: Exception | None = None
        outer = self

        class _Messages:
            def stream(self, **kwargs: Any) -> FakeStream:
                outer.calls.append(kwargs)
                return FakeStream(outer)

        self.beta = SimpleNamespace(messages=_Messages())


async def collect(fake: FakeClaude, req: Any) -> tuple[str, ChatResult]:
    text, result = "", None
    async for part in stream_chat(fake, req):  # type: ignore[arg-type]
        if isinstance(part, ChatResult):
            result = part
        else:
            text += part
    assert result is not None
    return text, result


def _req() -> Any:
    return build_chat_request(
        doc=sample_resume(), settings=ResumeSettings(), history=[], user_message="hi"
    )


async def test_stream_chat_text_and_call_shape() -> None:
    fake = FakeClaude()
    text, result = await collect(fake, _req())
    assert text == "Here's a tighter bullet." and result.proposal is None
    call = fake.calls[0]
    assert call["model"] == "claude-sonnet-5-5"
    assert call["tools"][0]["name"] == "propose_edits"
    assert call["tools"][0]["eager_input_streaming"] is True  # direct API, not a gateway
    assert call["tool_choice"] == {"type": "auto"}
    assert call["fallbacks"] == "default"
    assert "thinking" not in call and "temperature" not in call


async def test_stream_chat_parses_and_validates_proposal() -> None:
    fake = FakeClaude()
    target = str(uuid.uuid4())
    fake.proposal = {
        "plan": ["x"],
        "patches": [{"op": "delete", "target_id": target, "reason": "r"}],
    }
    _, result = await collect(fake, _req())
    assert result.proposal is not None and str(result.proposal.patches[0].target_id) == target

    fake.proposal = {"plan": [], "patches": [{"op": "explode", "target_id": "nope"}]}
    _, result = await collect(fake, _req())
    assert result.proposal is None and "usable format" in result.proposal_error

    fake.proposal = {"plan": [], "patches": []}
    fake.stop_reason = "max_tokens"
    _, result = await collect(fake, _req())
    assert result.proposal is None and "cut off" in result.proposal_error


async def test_stream_chat_refusal_and_api_errors() -> None:
    fake = FakeClaude()
    fake.stop_reason = "refusal"
    with pytest.raises(AIError, match="couldn't help"):
        await collect(fake, _req())
    fake = FakeClaude()
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    fake.error = anthropic.APIStatusError(
        "x", response=httpx2.Response(402, request=request), body=None
    )
    with pytest.raises(AIError, match="run out of credit"):
        await collect(fake, _req())


# --- HTTP (RE-20 / RE-22) -------------------------------------------------------------------


@pytest.fixture
def claude(app: FastAPI) -> Iterator[FakeClaude]:
    fake = FakeClaude()
    app.dependency_overrides[get_ai_client] = lambda: fake
    chat_limiter.reset()
    yield fake
    chat_limiter.reset()


def sse(body: str) -> list[tuple[str, dict[str, Any]]]:
    out = []
    for raw in body.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in raw.splitlines())
        out.append((lines["event"], json.loads(lines["data"])))
    return out


async def with_sample(client: httpx.AsyncClient) -> uuid.UUID:
    await signed_in(client)
    rid = await create(client, "Mine")
    with admin_session() as s:
        s.get_one(Resume, rid).content = sample_resume()
        s.commit()
    return rid


def stored(rid: uuid.UUID) -> ResumeDocument:
    with admin_session() as s:
        return s.get_one(Resume, rid).content


async def test_chat_streams_and_saves_history(
    client: httpx.AsyncClient, claude: FakeClaude
) -> None:
    rid = await with_sample(client)
    resp = await client.post(f"/resumes/{rid}/chat", data={"message": "Make it punchier"})
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")
    events = sse(resp.text)
    assert [e for e, _ in events] == ["delta", "delta", "done"]
    assert "".join(d["text"] for e, d in events if e == "delta") == "Here's a tighter bullet."
    assert "tighter bullet." in events[-1][1]["html"]

    # The resume (with IDs) and the message went to the model, wrapped in delimiters.
    content = claude.calls[0]["messages"][-1]["content"]
    assert str(exp(stored(rid)).entries[0].bullets[0].id) in content
    assert "<user_message>\nMake it punchier\n</user_message>" in content

    with admin_session() as s:
        msgs = s.query(ChatMessage).order_by(ChatMessage.created_at).all()
        assert [(m.role, m.content) for m in msgs] == [
            ("user", "Make it punchier"),
            ("assistant", "Here's a tighter bullet."),
        ]
    page = (await client.get(f"/resumes/{rid}")).text
    assert 'id="chat-panel"' in page and "Make it punchier" in page and "tighter bullet." in page

    # Second turn replays history.
    await client.post(f"/resumes/{rid}/chat", data={"message": "And the summary?"})
    roles = [m["role"] for m in claude.calls[1]["messages"]]
    assert roles == ["user", "assistant", "user"]
    assert claude.calls[1]["messages"][0]["content"] == "Make it punchier"


async def test_proposed_edit_apply_reject_undo(
    client: httpx.AsyncClient, claude: FakeClaude
) -> None:
    rid = await with_sample(client)
    doc = stored(rid)
    b0, b1 = exp(doc).entries[0].bullets
    claude.proposal = {
        "plan": ["Tighten two bullets"],
        "patches": [
            {
                "op": "replace",
                "target_id": str(b0.id),
                "fields": {"text": "Led 8 engineers"},
                "reason": "Shorter",
            },
            {
                "op": "replace",
                "target_id": str(b1.id),
                "fields": {"text": "Cut onboarding 40%"},
                "reason": "Punchier",
            },
            {
                "op": "replace",
                "target_id": str(uuid.uuid4()),
                "fields": {"text": "x"},
                "reason": "bad",
            },
        ],
    }
    events = sse((await client.post(f"/resumes/{rid}/chat", data={"message": "tighten"})).text)
    html = events[-1][1]["html"]
    assert html.count('class="edit-card') == 3
    assert "<del>" in html and "<ins>" in html and "Apply" in html
    assert "Can&#39;t apply" in html or "Can't apply" in html
    assert stored(rid) == doc  # nothing changes until the user applies

    with admin_session() as s:
        e0, e1, bad = s.query(ChatEdit).order_by(ChatEdit.created_at).all()
        assert (e0.status, e1.status, bad.status) == ("proposed", "proposed", "invalid")

    base = f"/resumes/{rid}/chat/edits"
    resp = await client.post(f"{base}/{e0.id}/apply")
    assert resp.status_code == 200
    assert (
        "Applied" in resp.text
        and 'id="editor" hx-sync="this:queue all" hx-swap-oob="outerHTML"' in resp.text
    )
    assert 'id="preview" hx-swap-oob="innerHTML"' in resp.text and "Led 8 engineers" in resp.text
    assert stored(rid).find(b0.id).text == "Led 8 engineers"  # type: ignore[union-attr]
    assert (await client.post(f"{base}/{e0.id}/apply")).status_code == 409  # already applied

    resp = await client.post(f"{base}/{e1.id}/reject")
    assert resp.status_code == 200 and "Rejected" in resp.text
    assert stored(rid).find(b1.id).text == b1.text  # type: ignore[union-attr]

    resp = await client.post(f"{base}/{e0.id}/undo")
    assert resp.status_code == 200 and "Undone" in resp.text and "Apply again" in resp.text
    assert stored(rid) == doc

    # Re-apply, then the user edits the bullet: undo now refuses.
    await client.post(f"{base}/{e0.id}/apply")
    await client.post(f"/resumes/{rid}/nodes/{b0.id}", data={"text": "My own words"})
    resp = await client.post(f"{base}/{e0.id}/undo")
    assert resp.status_code == 409 and "edited this since" in resp.json()["detail"]

    # The next turn tells the model what happened to its edits.
    await client.post(f"/resumes/{rid}/chat", data={"message": "thanks"})
    replay = claude.calls[-1]["messages"][1]["content"]
    assert "applied" in replay and "rejected" in replay and "invalid" in replay


async def test_stale_edit_becomes_invalid_on_apply(
    client: httpx.AsyncClient, claude: FakeClaude
) -> None:
    rid = await with_sample(client)
    bullet = exp(stored(rid)).entries[0].bullets[0]
    claude.proposal = {
        "plan": [],
        "patches": [
            {"op": "replace", "target_id": str(bullet.id), "fields": {"text": "New"}, "reason": "r"}
        ],
    }
    await client.post(f"/resumes/{rid}/chat", data={"message": "go"})
    await client.post(f"/resumes/{rid}/nodes/{bullet.id}/delete")  # user deletes it first
    with admin_session() as s:
        edit_id = s.query(ChatEdit).one().id
    resp = await client.post(f"/resumes/{rid}/chat/edits/{edit_id}/apply")
    assert resp.status_code == 200 and "no longer in the resume" in resp.text
    with admin_session() as s:
        assert s.query(ChatEdit).one().status == "invalid"


async def test_chat_errors_stream_as_events(client: httpx.AsyncClient, claude: FakeClaude) -> None:
    rid = await with_sample(client)
    claude.stop_reason = "refusal"
    events = sse((await client.post(f"/resumes/{rid}/chat", data={"message": "hi"})).text)
    assert events[-1][0] == "error" and "couldn't help" in events[-1][1]["message"]


async def test_chat_input_validation_and_rate_limit(
    client: httpx.AsyncClient, claude: FakeClaude, monkeypatch: pytest.MonkeyPatch
) -> None:
    rid = await with_sample(client)
    assert (await client.post(f"/resumes/{rid}/chat", data={"message": "   "})).status_code == 422
    assert (
        await client.post(f"/resumes/{rid}/chat", data={"message": "x" * 4001})
    ).status_code == 422
    monkeypatch.setattr(chat_limiter, "limit", 1)
    assert (await client.post(f"/resumes/{rid}/chat", data={"message": "one"})).status_code == 200
    resp = await client.post(f"/resumes/{rid}/chat", data={"message": "two"})
    assert resp.status_code == 429
    assert len(claude.calls) == 1


async def test_chat_requires_login(client: httpx.AsyncClient, claude: FakeClaude) -> None:
    rid = uuid.uuid4()
    assert (await client.post(f"/resumes/{rid}/chat", data={"message": "hi"})).status_code == 401
    assert (await client.post(f"/resumes/{rid}/chat/edits/{rid}/apply")).status_code == 401
    assert claude.calls == []


async def test_chat_is_user_scoped(app: FastAPI, claude: FakeClaude) -> None:
    transport = httpx.ASGITransport(app=app)
    async with (
        httpx.AsyncClient(transport=transport, base_url="http://test") as alice,
        httpx.AsyncClient(transport=transport, base_url="http://test") as bob,
    ):
        rid = await with_sample(alice)
        await signed_in(bob, "bob@example.com")
        bullet = exp(stored(rid)).entries[0].bullets[0]
        claude.proposal = {
            "plan": [],
            "patches": [{"op": "delete", "target_id": str(bullet.id), "reason": "r"}],
        }
        await alice.post(f"/resumes/{rid}/chat", data={"message": "secret question"})
        with admin_session() as s:
            edit_id = s.query(ChatEdit).one().id

        assert (await bob.post(f"/resumes/{rid}/chat", data={"message": "hi"})).status_code == 404
        for action in ("apply", "reject", "undo"):
            resp = await bob.post(f"/resumes/{rid}/chat/edits/{edit_id}/{action}")
            assert resp.status_code == 404, action
        # Bob's own resume can't reach Alice's edit either.
        bobs = await create(bob, "Bob's")
        assert (await bob.post(f"/resumes/{bobs}/chat/edits/{edit_id}/apply")).status_code == 404
        assert "secret question" not in (await bob.get(f"/resumes/{bobs}")).text
        assert stored(rid).find(bullet.id) is not None
        assert len(claude.calls) == 1


# --- real SDK over a mock SSE transport ------------------------------------------------------


def _sse_body(events: list[tuple[str, dict[str, Any]]]) -> bytes:
    return "".join(f"event: {e}\ndata: {json.dumps(d)}\n\n" for e, d in events).encode()


async def test_real_sdk_streaming_round_trip() -> None:
    target = str(uuid.uuid4())
    tool_input = json.dumps(
        {"plan": ["p"], "patches": [{"op": "delete", "target_id": target, "reason": "r"}]}
    )
    events: list[tuple[str, dict[str, Any]]] = [
        (
            "message_start",
            {
                "type": "message_start",
                "message": {
                    "id": "msg_1",
                    "type": "message",
                    "role": "assistant",
                    "model": "claude-sonnet-5-5",
                    "content": [],
                    "stop_reason": None,
                    "stop_sequence": None,
                    "usage": {"input_tokens": 5, "output_tokens": 1},
                },
            },
        ),
        (
            "content_block_start",
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": ""},
            },
        ),
        (
            "content_block_delta",
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "text_delta", "text": "Removing it."},
            },
        ),
        ("content_block_stop", {"type": "content_block_stop", "index": 0}),
        (
            "content_block_start",
            {
                "type": "content_block_start",
                "index": 1,
                "content_block": {
                    "type": "tool_use",
                    "id": "toolu_1",
                    "name": "propose_edits",
                    "input": {},
                },
            },
        ),
        (
            "content_block_delta",
            {
                "type": "content_block_delta",
                "index": 1,
                "delta": {"type": "input_json_delta", "partial_json": tool_input},
            },
        ),
        ("content_block_stop", {"type": "content_block_stop", "index": 1}),
        (
            "message_delta",
            {
                "type": "message_delta",
                "delta": {"stop_reason": "tool_use", "stop_sequence": None},
                "usage": {"output_tokens": 20},
            },
        ),
        ("message_stop", {"type": "message_stop"}),
    ]
    captured: dict[str, Any] = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        captured["body"] = json.loads(request.content)
        return httpx2.Response(
            200, headers={"content-type": "text/event-stream"}, content=_sse_body(events)
        )

    client = anthropic.AsyncAnthropic(
        api_key="test",
        http_client=anthropic.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(handler)),
    )
    text, result = await collect(client, _req())  # type: ignore[arg-type]
    assert text == "Removing it."
    assert result.proposal is not None and str(result.proposal.patches[0].target_id) == target
    body = captured["body"]
    assert body["stream"] is True
    assert body["tools"][0]["name"] == "propose_edits"
    assert body["tool_choice"] == {"type": "auto"}


# --- RE-21: vault + LinkedIn context when enabled ------------------------------------------


async def _add_context_data(client: httpx.AsyncClient) -> None:
    await client.post(
        "/vault",
        data={
            "kind": "achievement",
            "title": "Won the 2023 hackathon",
            "notes": "Team of 3",
            "tags": "awards",
            "start_date": "",
            "end_date": "",
        },
    )
    from app.db import AsyncSessionLocal
    from app.linkedin import repo as linkedin_repo
    from tests.test_linkedin import profile_data

    with admin_session() as s:
        from app.models.user import User

        user_id = s.query(User).one().id
    async with AsyncSessionLocal() as session:
        await linkedin_repo.save_pending(session, user_id, profile_data(), "text", "")
        await linkedin_repo.confirm_pending(session, user_id)


async def test_vault_and_linkedin_only_when_enabled(
    client: httpx.AsyncClient, claude: FakeClaude
) -> None:
    rid = await with_sample(client)
    page = (await client.get(f"/resumes/{rid}")).text
    assert "Use my vault" not in page and "Use my LinkedIn" not in page  # no data yet

    await _add_context_data(client)
    page = (await client.get(f"/resumes/{rid}")).text
    assert "Use my vault" in page and "Use my LinkedIn" in page

    await client.post(f"/resumes/{rid}/chat", data={"message": "plain"})
    plain = claude.calls[-1]["messages"][-1]["content"]
    assert "<vault>" not in plain and "<linkedin>" not in plain

    await client.post(
        f"/resumes/{rid}/chat", data={"message": "with vault", "include_vault": "true"}
    )
    content = claude.calls[-1]["messages"][-1]["content"]
    assert "<vault>" in content and "Won the 2023 hackathon" in content and "#awards" in content
    assert "[vault:" in content and "<linkedin>" not in content

    await client.post(
        f"/resumes/{rid}/chat",
        data={"message": "both", "include_vault": "true", "include_linkedin": "true"},
    )
    content = claude.calls[-1]["messages"][-1]["content"]
    assert "<linkedin>" in content and "Role: Data Engineer at Initech" in content
    assert content.index("<resume_json>") < content.index("<vault>") < content.index("<linkedin>")


async def test_enabling_context_without_data_is_harmless(
    client: httpx.AsyncClient, claude: FakeClaude
) -> None:
    rid = await with_sample(client)
    await client.post(
        f"/resumes/{rid}/chat",
        data={"message": "x", "include_vault": "true", "include_linkedin": "true"},
    )
    content = claude.calls[-1]["messages"][-1]["content"]
    assert "<vault>" not in content and "<linkedin>" not in content


def test_vault_text_budget_reports_omissions() -> None:
    from app.models.vault import VaultItem
    from app.vault.context import vault_text

    vault_items = [
        VaultItem(
            id=uuid.uuid4(),
            kind="skill",
            title=f"Skill {i} " + "x" * 80,
            notes="",
            tags=[],
            start_date=None,
            end_date=None,
        )
        for i in range(10)
    ]
    text = vault_text(vault_items, budget=300)
    assert text.count("[vault:") < 10
    assert "more vault items omitted for length" in text


async def test_other_users_vault_never_in_context(app: FastAPI, claude: FakeClaude) -> None:
    transport = httpx.ASGITransport(app=app)
    async with (
        httpx.AsyncClient(transport=transport, base_url="http://test") as alice,
        httpx.AsyncClient(transport=transport, base_url="http://test") as bob,
    ):
        rid = await with_sample(alice)
        await signed_in(bob, "bob@example.com")
        await bob.post(
            "/vault",
            data={
                "kind": "other",
                "title": "BOB SECRET",
                "notes": "",
                "tags": "",
                "start_date": "",
                "end_date": "",
            },
        )
        await alice.post(f"/resumes/{rid}/chat", data={"message": "x", "include_vault": "true"})
        assert "BOB SECRET" not in claude.calls[-1]["messages"][-1]["content"]


# --- RE-37: AI suggestions labelled as from the vault ------------------------------------------


async def test_ai_vault_suggestion_is_labelled_and_verified(
    client: httpx.AsyncClient, claude: FakeClaude
) -> None:
    rid = await with_sample(client)
    await client.post(
        "/vault",
        data={
            "kind": "achievement",
            "title": "Won the 2023 hackathon",
            "notes": "",
            "tags": "",
            "start_date": "",
            "end_date": "",
        },
    )
    from app.models.vault import VaultItem

    with admin_session() as s:
        item = s.query(VaultItem).one()
        item_id, before = item.id, (item.title, item.notes, item.tags, item.updated_at)
    entry = exp(stored(rid)).entries[0]
    claude.proposal = {
        "plan": ["add vault win"],
        "patches": [
            {
                "op": "insert",
                "target_id": str(entry.id),
                "fields": {"text": "Won the 2023 hackathon"},
                "reason": "From vault",
                "vault_item_id": str(item_id),
                "vault_item_title": "FAKE TITLE",
            },
            {
                "op": "insert",
                "target_id": str(entry.id),
                "fields": {"text": "Invented thing"},
                "reason": "claims vault",
                "vault_item_id": str(uuid.uuid4()),
            },
        ],
    }
    html = sse(
        (
            await client.post(
                f"/resumes/{rid}/chat", data={"message": "use vault", "include_vault": "true"}
            )
        ).text
    )[-1][1]["html"]
    assert html.count("From your vault") == 1  # the bogus vault id lost its label
    assert "Won the 2023 hackathon</strong>" in html and "FAKE TITLE" not in html  # title from DB

    with admin_session() as s:
        first, second = s.query(ChatEdit).order_by(ChatEdit.created_at).all()
        assert first.patch["vault_item_id"] == str(item_id)
        assert second.patch["vault_item_id"] is None
    await client.post(f"/resumes/{rid}/chat/edits/{first.id}/apply")
    with admin_session() as s:
        item = s.get_one(VaultItem, item_id)
        assert (item.title, item.notes, item.tags, item.updated_at) == before  # vault untouched


def test_chat_prompt_v2_mentions_vault_labels() -> None:
    req = _req()
    assert "vault_item_id" in req.system and "Never edit the vault" in req.system
