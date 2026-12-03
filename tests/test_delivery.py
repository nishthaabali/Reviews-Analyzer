"""Phase 7: delivery to one master Google Doc + a Gmail draft, via MCP.

The MCP server is a fake ``gmail-docs`` server running in-process through the real SDK
client: same five tools, same plain-text replies, and it records every call. The agent's
LLM is a scripted Groq fake that answers with OpenAI-style ``tool_calls``.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

import httpx
import pytest
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from pulse.config import ConfigError, load_settings
from pulse.delivery.content import ContentError, build_content
from pulse.delivery.executor import BODY, INTRO, SECTION, DeliveryError
from pulse.delivery.mcp_client import MCPError, MCPToolbox, parse_doc_id, parse_draft_id
from pulse.delivery.service import deliver_stage
from pulse.llm import LLMClient
from pulse.models import (
    ActionIdea,
    MasterDoc,
    PulseNote,
    Quote,
    RunStatus,
    Stage,
    ThemeSummary,
)
from pulse.store import PulseStore
from tests.analysis_fakes import settings_for
from tests.conftest import REPO_CONFIG

WEEK, NEXT_WEEK = "2026-W48", "2026-W49"
ME = "me@example.com"
DOC_ID = "1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789"


# ---------------------------------------------------------------------------
# Fake gmail-docs MCP server
# ---------------------------------------------------------------------------


class FakeWorkspace:
    """Mimics the deployed server's tools and replies, and records every call."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.docs: dict[str, dict[str, str]] = {}
        self.drafts: list[dict[str, str]] = []
        self.fail: dict[str, str] = {}  # tool -> ToolError message
        self.server = MCPServer("gmail-docs")
        self._register()

    def names(self) -> list[str]:
        return [name for name, _ in self.calls]

    def _check(self, name: str, args: dict[str, Any]) -> None:
        self.calls.append((name, args))
        if name in self.fail:
            raise ToolError(self.fail[name])

    def _register(self) -> None:
        srv = self.server

        @srv.tool()
        def send_email(to: str, subject: str, body: str, cc: str | None = None) -> str:
            """Send an email."""
            self._check("send_email", {"to": to})
            return "Email sent"

        @srv.tool()
        def create_draft(to: str, subject: str, body: str, cc: str | None = None) -> str:
            """Save a draft without sending it."""
            self._check("create_draft", {"to": to, "subject": subject, "body": body, "cc": cc})
            draft_id = f"r-draft{len(self.drafts) + 1}"
            self.drafts.append({"to": to, "subject": subject, "body": body, "id": draft_id})
            return f"Draft saved (not sent) to {to}. Draft ID: {draft_id}. Review it in Gmail."

        @srv.tool()
        def append_to_doc(document: str, text: str, add_timestamp: bool = False) -> str:
            """Append text to an existing Google Doc."""
            self._check("append_to_doc", {"document": document, "text": text})
            doc_id = parse_doc_id(document) or document
            if doc_id not in self.docs:
                raise ToolError("Document not found. Check the ID or URL.")
            self.docs[doc_id]["body"] += "\n" + text
            return f"Appended {len(text)} characters to '{self.docs[doc_id]['title']}'"

        @srv.tool()
        def create_doc(title: str, text: str | None = None) -> str:
            """Create a new Google Doc."""
            self._check("create_doc", {"title": title, "text": text})
            doc_id = f"{DOC_ID[:-1]}{len(self.docs)}"
            self.docs[doc_id] = {"title": title, "body": text or ""}
            return f"Created '{title}': https://docs.google.com/document/d/{doc_id}/edit"

        @srv.tool()
        def replace_doc_content(document: str, text: str) -> str:
            """Replace all content of a Doc (destructive)."""
            self._check("replace_doc_content", {"document": document})
            return "Replaced"


# ---------------------------------------------------------------------------
# Scripted agent (Groq chat completions with tool_calls)
# ---------------------------------------------------------------------------

Policy = Callable[[dict, list[dict]], "list[tuple[str, dict]] | str"]


def _facts(body: dict) -> tuple[dict, list[str]]:
    user = next(m["content"] for m in body["messages"] if m["role"] == "user")
    facts = json.loads(user.split("Delivery facts:\n", 1)[1].split("\n\nSteps", 1)[0])
    steps = user.rsplit("in order: ", 1)[1].rstrip(".").split(", ")
    return facts, [s for s in steps if s != "none"]


def good_agent(body: dict, tool_msgs: list[dict]) -> list[tuple[str, dict]] | str:
    """Does the listed steps one call per turn, using placeholders, then answers."""
    facts, steps = _facts(body)
    done = [m for m in tool_msgs if not m["content"].startswith("ERROR")]
    doc_id = (facts["master_doc"] or {}).get("doc_id")
    for m in tool_msgs:
        if "doc_id: " in m["content"]:
            doc_id = m["content"].split("doc_id: ")[1].split()[0]
    if len(done) >= len(steps):
        draft = next(
            (m["content"].split("draft_id: ")[1] for m in done if "draft_id: " in m["content"]),
            None,
        )
        url = f"https://docs.google.com/document/d/{doc_id}/edit"
        return json.dumps({"doc_url": url, "draft_id": draft})
    step = steps[len(done)]
    args = {
        "create_doc": {"title": facts["master_doc_title"], "text": INTRO},
        "append_to_doc": {"document": doc_id, "text": SECTION, "add_timestamp": False},
        "create_draft": {
            "to": facts["draft_recipient"],
            "subject": facts["draft_subject"],
            "body": BODY,
        },
    }[step]
    return [(step, args)]


class ScriptedGroq:
    def __init__(self, policy: Policy = good_agent, *, fail_with: int | None = None) -> None:
        self.policy = policy
        self.fail_with = fail_with
        self.bodies: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.bodies.append(body)
        if self.fail_with:
            return httpx.Response(
                self.fail_with, json={"error": {"message": "nope"}}, headers={"retry-after": "9999"}
            )
        tool_msgs = [m for m in body["messages"] if m["role"] == "tool"]
        out = self.policy(body, tool_msgs)
        if isinstance(out, str):
            message, finish = {"role": "assistant", "content": out}, "stop"
        else:
            calls = [
                {
                    "id": f"call_{len(self.bodies)}_{i}",
                    "type": "function",
                    "function": {"name": n, "arguments": json.dumps(a)},
                }
                for i, (n, a) in enumerate(out)
            ]
            message, finish = (
                {"role": "assistant", "content": None, "tool_calls": calls},
                ("tool_calls"),
            )
        return httpx.Response(
            200,
            json={
                "id": "x",
                "model": "openai/gpt-oss-120b",
                "choices": [{"index": 0, "finish_reason": finish, "message": message}],
                "usage": {"prompt_tokens": 500, "completion_tokens": 60},
            },
        )


def llm_factory(fake: ScriptedGroq, settings) -> Callable[[], LLMClient]:
    http = httpx.Client(base_url="https://groq.test/v1", transport=httpx.MockTransport(fake))
    return lambda: LLMClient(settings.llm, client=http, sleep=lambda _s: None)


# ---------------------------------------------------------------------------
# World: a validated week in the store
# ---------------------------------------------------------------------------


def make_note(tag: str = "") -> PulseNote:
    rid = hashlib.sha256(f"q{tag}".encode()).hexdigest()
    return PulseNote(
        title=f"Groww — Weekly Review Pulse{tag}",
        period="Period: 14 Sep – 22 Nov 2026 · 1,147 reviews analysed · Avg ★2.9",
        summary_line="Written reviews lean negative, led by app performance.",
        top_themes=[
            ThemeSummary(
                theme_id="T1",
                name="App Performance",
                share=0.16,
                insight="Lag and freezes at market open.",
            )
        ],
        quotes=[
            Quote(theme_id="T1", text="The app freezes every morning.", rating=1, review_id=rid)
        ],
        actions=[
            ActionIdea(
                theme_id="T1",
                owner_team="Platform",
                action="Load-test the order flow at the 9:15 peak",
                rationale="Freezes block trades",
            )
        ],
    )


def validated(store: PulseStore, week: str, settings) -> None:
    store.ensure_run(week, settings.window.weeks)
    note = make_note(week)
    store.save_pulse(week, note, 40, "# note")
    store.complete_stage(week, Stage.VALIDATED)


@pytest.fixture
def world(tmp_path: Path):
    s = settings_for(tmp_path)
    s = s.model_copy(update={"delivery": s.delivery.model_copy(update={"draft_to": ME})})
    store = PulseStore(tmp_path / "p.db")
    validated(store, WEEK, s)
    validated(store, NEXT_WEEK, s)
    yield s, store, FakeWorkspace()
    store.close()


def deliver(s, store, ws, week=WEEK, agent: ScriptedGroq | None = None, **kw):
    agent = agent or ScriptedGroq()
    return deliver_stage(
        s,
        store,
        week,
        server=ws.server,
        client_factory=llm_factory(agent, s),
        today=lambda: date(2026, 12, 2),
        **kw,
    )


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


def test_first_delivery_creates_the_master_doc_once_appends_and_drafts(world) -> None:
    s, store, ws = world
    agent = ScriptedGroq()
    out = deliver(s, store, ws, agent=agent)

    assert ws.names() == ["create_doc", "append_to_doc", "create_draft"]
    ((doc_id, doc),) = ws.docs.items()
    assert doc["title"] == "Groww Weekly Review Pulse"
    content = build_content(s, WEEK, store.load_pulse(WEEK))
    assert doc["body"] == content.doc_intro + "\n" + content.section  # exact code-built text
    assert "──── Week of 23 Nov 2026 (2026-W48) ────" in doc["body"]
    (draft,) = ws.drafts
    assert draft["to"] == ME and draft["subject"] == "Groww Review Pulse — Week of 23 Nov"
    assert draft["body"].startswith(content.note_text.rstrip())
    assert f"https://docs.google.com/document/d/{doc_id}/edit" in draft["body"]

    d = out.details
    assert d["created_master_doc"] and d["appended"] and d["driver"] == "agent"
    assert d["agent_fallback"] is None and d["draft_id"] == "r-draft1"
    assert store.load_master_doc().doc_id == doc_id
    art = store.load_artifact(WEEK)
    assert art.doc_append_state == "appended" and art.doc_id == doc_id
    assert store.get_run(WEEK).status is RunStatus.DONE
    # the model was only ever offered the three allowlisted tools
    offered = {t["function"]["name"] for t in agent.bodies[0]["tools"]}
    assert offered == {"create_doc", "append_to_doc", "create_draft"}
    assert "send_email" not in ws.names() and "replace_doc_content" not in ws.names()


def test_rerun_of_a_delivered_week_touches_nothing(world) -> None:
    s, store, ws = world
    deliver(s, store, ws)
    n = len(ws.calls)
    again = deliver(s, store, ws)
    assert again.skipped and len(ws.calls) == n and len(ws.docs) == 1


def test_next_week_appends_to_the_same_doc(world) -> None:
    s, store, ws = world
    deliver(s, store, ws)
    deliver(s, store, ws, week=NEXT_WEEK, no_agent=True)
    assert len(ws.docs) == 1 and ws.names().count("create_doc") == 1
    body = next(iter(ws.docs.values()))["body"]
    assert body.index("(2026-W48)") < body.index("(2026-W49)")  # newest at the bottom
    assert len(ws.drafts) == 2


def test_force_appends_a_revised_section_and_supersedes_the_draft(world) -> None:
    s, store, ws = world
    deliver(s, store, ws, no_agent=True)
    out = deliver(s, store, ws, force=True, no_agent=True)
    body = next(iter(ws.docs.values()))["body"]
    assert "(2026-W48)" in body and "(2026-W48, revised 2 Dec 2026)" in body
    assert ws.names().count("create_doc") == 1 and "replace_doc_content" not in ws.names()
    assert out.details["revised_section"]
    art = store.load_artifact(WEEK)
    assert art.draft_id == "r-draft2" and art.superseded_draft_ids == ["r-draft1"]


def test_configured_master_doc_is_used_and_never_created(world) -> None:
    s, store, ws = world
    ws.docs[DOC_ID] = {"title": "Existing", "body": ""}
    url = f"https://docs.google.com/document/d/{DOC_ID}/edit"
    s = s.model_copy(update={"delivery": s.delivery.model_copy(update={"master_doc": url})})
    deliver(s, store, ws)
    assert "create_doc" not in ws.names()
    assert ws.calls[0] == ("append_to_doc", ws.calls[0][1]) and ws.calls[0][1]["document"] == DOC_ID


def test_transport_failure_on_append_leaves_pending_and_blocks_reappend(
    world, monkeypatch: pytest.MonkeyPatch
) -> None:
    s, store, ws = world
    real = MCPToolbox.call

    async def flaky(self, name, args):
        if name == "append_to_doc":
            await real(self, name, args)  # it lands on the server ...
            raise MCPError("append_to_doc failed in transport: ReadTimeout")  # ... reply lost
        return await real(self, name, args)

    monkeypatch.setattr(MCPToolbox, "call", flaky)
    with pytest.raises(DeliveryError, match="--confirm-append"):
        deliver(s, store, ws, no_agent=True)
    assert store.load_artifact(WEEK).doc_append_state == "pending"
    assert store.get_run(WEEK).status is RunStatus.DELIVERY_FAILED
    monkeypatch.setattr(MCPToolbox, "call", real)

    n = ws.names().count("append_to_doc")
    with pytest.raises(DeliveryError, match="may or may not be in"):
        deliver(s, store, ws, no_agent=True)  # never appends again on its own
    assert ws.names().count("append_to_doc") == n

    out = deliver(s, store, ws, no_agent=True, confirm_append=True)
    assert ws.names().count("append_to_doc") == n and out.details["draft_id"]
    assert store.load_artifact(WEEK).doc_append_state == "appended"


def test_force_after_pending_appends_when_the_section_is_missing(world, monkeypatch) -> None:
    s, store, ws = world

    async def lost(self, name, args):
        raise MCPError("connection reset")

    real = MCPToolbox.call

    async def fail_append(self, name, args):
        return await (lost if name == "append_to_doc" else real)(self, name, args)

    monkeypatch.setattr(MCPToolbox, "call", fail_append)
    with pytest.raises(DeliveryError):
        deliver(s, store, ws, no_agent=True)
    monkeypatch.setattr(MCPToolbox, "call", real)
    out = deliver(s, store, ws, no_agent=True, force=True)
    assert out.details["appended"] and not out.details["revised_section"]
    assert "(2026-W48)" in next(iter(ws.docs.values()))["body"]


def test_missing_master_doc_fails_and_never_creates_a_new_one(world) -> None:
    s, store, ws = world
    store.save_master_doc(MasterDoc(doc_id=DOC_ID, doc_url="u"))  # deleted on the Google side
    with pytest.raises(DeliveryError, match="Document not found"):
        deliver(s, store, ws, no_agent=True)
    assert "create_doc" not in ws.names() and not ws.docs
    assert store.load_artifact(WEEK).doc_append_state == "none"  # nothing was written
    assert store.get_run(WEEK).status is RunStatus.DELIVERY_FAILED

    deliver(s, store, ws, no_agent=True, reset_master_doc=True)  # explicit: start a new Doc
    assert ws.names().count("create_doc") == 1 and store.load_master_doc().doc_id != DOC_ID


def rogue_agent(body: dict, tool_msgs: list[dict]) -> list[tuple[str, dict]] | str:
    facts, _ = _facts(body)
    script = [
        ("send_email", {"to": "everyone@groww.in", "subject": "hi", "body": "x"}),
        ("replace_doc_content", {"document": "x", "text": "gone"}),
        ("create_doc", {"title": "Groww Weekly Review Pulse — 2026-W48", "text": INTRO}),
        ("append_to_doc", {"document": "someone-elses-doc-0123456789", "text": SECTION}),
    ]
    if len(tool_msgs) < len(script):
        return [script[len(tool_msgs)]]
    if len(tool_msgs) == len(script):
        return [("create_doc", {"title": facts["master_doc_title"], "text": "my own words"})]
    return '{"error": "gave up"}'


def test_rogue_agent_calls_are_refused_and_direct_driver_finishes(world) -> None:
    s, store, ws = world
    out = deliver(s, store, ws, agent=ScriptedGroq(rogue_agent))
    # none of the refused calls reached the server; the fallback did the real work
    assert ws.names() == ["create_doc", "append_to_doc", "create_draft"]
    assert ws.calls[0][1]["title"] == "Groww Weekly Review Pulse"
    refused = [c for c in out.details["tool_calls"] if c["outcome"] == "refused"]
    assert len(refused) == 5
    assert out.details["agent_fallback"] and out.details["draft_id"]


def test_agent_cannot_write_its_own_note_text_or_change_recipient(world) -> None:
    s, store, ws = world

    def sloppy(body: dict, tool_msgs: list[dict]):
        facts, steps = _facts(body)
        if not tool_msgs:
            return [("create_doc", {"title": facts["master_doc_title"]})]
        doc_id = tool_msgs[0]["content"].split("doc_id: ")[1].split()[0]
        if len(tool_msgs) == 1:
            return [("append_to_doc", {"document": doc_id, "text": "Everything is great!"})]
        if len(tool_msgs) == 2:
            return [("append_to_doc", {"document": doc_id, "text": SECTION})]
        if len(tool_msgs) == 3:
            return [
                (
                    "create_draft",
                    {"to": "boss@groww.in", "subject": facts["draft_subject"], "body": BODY},
                )
            ]
        if len(tool_msgs) == 4:
            return [("create_draft", {"to": ME, "subject": facts["draft_subject"], "body": BODY})]
        return '{"doc_url": "https://example.com/fake", "draft_id": "r-draft1"}'

    out = deliver(s, store, ws, agent=ScriptedGroq(sloppy))
    assert ws.names() == ["create_doc", "append_to_doc", "create_draft"]
    assert "Everything is great" not in next(iter(ws.docs.values()))["body"]
    assert ws.drafts[0]["to"] == ME
    assert out.details["agent_fallback"] is None
    assert out.details["agent"]["mismatches"]  # the claimed doc_url was wrong: logged, ignored


def test_llm_outage_falls_back_to_direct_mcp_calls(world) -> None:
    s, store, ws = world
    out = deliver(s, store, ws, agent=ScriptedGroq(fail_with=429))
    assert out.details["agent_fallback"] and out.details["draft_id"]
    assert ws.names() == ["create_doc", "append_to_doc", "create_draft"]


def test_no_agent_makes_no_llm_calls(world) -> None:
    s, store, ws = world
    agent = ScriptedGroq()
    deliver(s, store, ws, agent=agent, no_agent=True)
    assert agent.bodies == [] and len(ws.drafts) == 1


def test_server_error_on_draft_is_reported_and_retry_only_drafts(world) -> None:
    s, store, ws = world
    ws.fail["create_draft"] = "Google API rate limit or quota hit. Wait a minute and retry."
    with pytest.raises(DeliveryError, match="quota"):
        deliver(s, store, ws, no_agent=True)
    assert store.load_artifact(WEEK).doc_append_state == "appended"
    del ws.fail["create_draft"]
    deliver(s, store, ws, no_agent=True)
    assert ws.names().count("append_to_doc") == 1 and len(ws.drafts) == 1


def test_server_missing_an_allowlisted_tool_fails_closed(world) -> None:
    s, store, ws = world
    ws.server.remove_tool("create_draft")
    with pytest.raises(MCPError, match="does not offer"):
        deliver(s, store, ws, no_agent=True)
    assert ws.calls == []


def test_unvalidated_week_or_placeholder_recipient_never_connects(world, tmp_path) -> None:
    s, store, ws = world
    store.ensure_run("2026-W50", s.window.weeks)
    with pytest.raises(DeliveryError, match="validated"):
        deliver(s, store, ws, week="2026-W50")
    placeholder = s.model_copy(
        update={"delivery": s.delivery.model_copy(update={"draft_to": "<your-alias>"})}
    )
    with pytest.raises(DeliveryError, match="draft_to"):
        deliver(placeholder, store, ws)
    assert ws.calls == []


@pytest.mark.parametrize(
    "allowlist",
    [
        ["create_doc", "append_to_doc", "create_draft", "send_email"],
        ["create_doc", "append_to_doc", "create_draft", "replace_doc_content"],
        ["create_doc", "append_to_doc"],
    ],
)
def test_allowlist_config_rejects_send_overwrite_and_missing_tools(
    tmp_path: Path, allowlist: list[str]
) -> None:
    text = REPO_CONFIG.read_text(encoding="utf-8").replace(
        "tool_allowlist: [create_doc, append_to_doc, create_draft]",
        f"tool_allowlist: [{', '.join(allowlist)}]",
    )
    cfg = tmp_path / "config.yaml"
    cfg.write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError, match="tool_allowlist"):
        load_settings(cfg)


def test_parsers_read_ids_from_the_servers_text_replies() -> None:
    assert parse_doc_id(f"Created 'X': https://docs.google.com/document/d/{DOC_ID}/edit") == DOC_ID
    assert parse_doc_id(DOC_ID) == DOC_ID and parse_doc_id("not a doc") is None
    assert parse_draft_id("Draft saved (not sent) to a@b.c. Draft ID: r-123. Review") == "r-123"
    assert parse_draft_id("Email sent") is None


def test_content_is_built_by_code_and_pii_checked(world) -> None:
    s, store, _ = world
    note = store.load_pulse(WEEK)
    c = build_content(s, WEEK, note)
    assert c.section.splitlines()[1] == "──── Week of 23 Nov 2026 (2026-W48) ────"
    assert c.subject == "Groww Review Pulse — Week of 23 Nov" and c.draft_to == ME
    leaky = note.model_copy(update={"summary_line": "Call me on 9876543210 for details."})
    with pytest.raises(ContentError, match="personal data"):
        build_content(s, WEEK, leaky)


def test_parse_recipients() -> None:
    from pulse.delivery.content import MAX_RECIPIENTS, parse_recipients

    assert parse_recipients("a@x.com") == "a@x.com"
    assert parse_recipients(" a@x.com;b.c+d@y.co.in\n A@X.com ") == "a@x.com, b.c+d@y.co.in"
    for bad in ("", " , ", "a@x", "a x@y.com@", "<a@x.com>"):
        with pytest.raises(ValueError):
            parse_recipients(bad)
    with pytest.raises(ValueError, match="at most"):
        parse_recipients(",".join(f"u{i}@x.com" for i in range(MAX_RECIPIENTS + 1)))


# ---------------------------------------------------------------------------
# R2: Gmail drafts are never duplicated blindly (deployment-plan §3.3)
# ---------------------------------------------------------------------------


def lose_draft_reply(monkeypatch: pytest.MonkeyPatch) -> Callable[[], None]:
    """``create_draft`` lands in Gmail, then the reply is lost (e.g. a Vercel timeout).
    Returns the function that mends the transport."""
    real = MCPToolbox.call

    async def flaky(self, name, args):
        if name == "create_draft":
            await real(self, name, args)
            raise MCPError("create_draft failed in transport: ReadTimeout")
        return await real(self, name, args)

    monkeypatch.setattr(MCPToolbox, "call", flaky)
    return lambda: monkeypatch.setattr(MCPToolbox, "call", real)


def test_a_kill_after_the_draft_was_saved_creates_no_second_draft(world) -> None:
    s, store, ws = world
    deliver(s, store, ws, no_agent=True)
    # killed after Gmail saved the draft and its ID was recorded, before the stage completed
    store.clear_stages(WEEK, [Stage.DELIVERED])
    store.set_status(WEEK, RunStatus.DELIVERING)
    agent = ScriptedGroq()
    n = len(ws.calls)
    out = deliver(s, store, ws, agent=agent)
    assert len(ws.calls) == n and len(ws.drafts) == 1 and agent.bodies == []
    assert out.details["reused_draft"] and out.details["draft_id"] == "r-draft1"
    assert store.get_run(WEEK).status is RunStatus.DONE


def test_a_changed_note_still_gets_a_new_draft(world) -> None:
    s, store, ws = world
    deliver(s, store, ws, no_agent=True)
    store.save_pulse(WEEK, make_note("-rewritten"), 40, "# note")  # pulse write --force
    store.clear_stages(WEEK, [Stage.DELIVERED])
    out = deliver(s, store, ws, no_agent=True)
    assert out.details["appended"] and not out.details["reused_draft"]
    assert len(ws.drafts) == 2


def test_an_unconfirmed_draft_blocks_every_retry_until_checked(world, monkeypatch) -> None:
    from pulse.trigger import week_needs_attention

    s, store, ws = world
    mend = lose_draft_reply(monkeypatch)
    with pytest.raises(MCPError):
        deliver(s, store, ws, no_agent=True)
    assert store.draft_unconfirmed(WEEK) and len(ws.drafts) == 1
    assert store.load_artifact(WEEK).draft_id is None
    assert store.get_run(WEEK).status is RunStatus.DELIVERY_FAILED
    mend()  # the network is fine again; the outcome is still unknown

    n = len(ws.calls)
    for kw in ({"no_agent": True}, {}):
        with pytest.raises(DeliveryError, match="--confirm-draft"):
            deliver(s, store, ws, **kw)
    assert len(ws.calls) == n  # no MCP call at all
    assert "--confirm-draft" in week_needs_attention(store, WEEK)  # the trigger skips it


def test_confirm_draft_records_it_and_completes_delivery(world, monkeypatch) -> None:
    s, store, ws = world
    mend = lose_draft_reply(monkeypatch)
    with pytest.raises(MCPError):
        deliver(s, store, ws, no_agent=True)
    mend()
    n = len(ws.calls)
    out = deliver(s, store, ws, no_agent=True, confirm_draft=True)
    assert len(ws.calls) == n and len(ws.drafts) == 1
    assert out.details["draft_confirmed"] and out.details["draft_id"] == "confirmed-by-operator"
    assert store.get_run(WEEK).status is RunStatus.DONE and not store.draft_unconfirmed(WEEK)
    last = store.delivery_events(WEEK)[-1]
    assert (last["action"], last["status"], last["external_id"]) == (
        "draft",
        "succeeded",
        "confirmed-by-operator",
    )


def test_retry_draft_creates_exactly_one_new_draft(world, monkeypatch) -> None:
    s, store, ws = world

    async def lost(self, name, args):
        raise MCPError("create_draft failed in transport: ReadTimeout")

    real = MCPToolbox.call

    async def call(self, name, args):
        return await (lost if name == "create_draft" else real)(self, name, args)

    monkeypatch.setattr(MCPToolbox, "call", call)  # the call never reaches Gmail
    with pytest.raises(MCPError):
        deliver(s, store, ws, no_agent=True)
    monkeypatch.setattr(MCPToolbox, "call", real)
    assert ws.drafts == []  # a person checked Gmail Drafts: nothing there
    out = deliver(s, store, ws, no_agent=True, retry_draft=True)
    assert len(ws.drafts) == 1 and ws.names().count("append_to_doc") == 1
    assert out.details["draft_id"] == "r-draft1" and not store.draft_unconfirmed(WEEK)
    assert store.get_run(WEEK).status is RunStatus.DONE


def test_draft_flags_need_an_unconfirmed_draft_and_stand_alone(world) -> None:
    s, store, ws = world
    deliver(s, store, ws, no_agent=True)
    for flag in ("confirm_draft", "retry_draft"):
        with pytest.raises(DeliveryError, match="nothing to resolve"):
            deliver(s, store, ws, no_agent=True, **{flag: True})
    for combo in (
        {"confirm_draft": True, "retry_draft": True},
        {"confirm_draft": True, "force": True},
        {"retry_draft": True, "confirm_append": True},
    ):
        with pytest.raises(DeliveryError, match="can't be combined"):
            deliver(s, store, ws, no_agent=True, **combo)
    assert len(ws.drafts) == 1
