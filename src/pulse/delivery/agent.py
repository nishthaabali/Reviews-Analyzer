"""The delivery agent: an LLM tool-use loop over the allowlisted MCP tools (§4.9, P7c).

The model decides the calls (create the master Doc if needed, append the week, create the
draft). Every call goes through :class:`DeliveryExecutor`, which checks it, swaps in the
code-built content and saves state. The model's final ``{doc_url, draft_id}`` is compared with
what the executor recorded; the recorded values are the source of truth.

Groq can't combine tool calls with strict JSON output in one request, so the final answer is
parsed and checked in code. The loop speaks the OpenAI tool format, so it needs
``llm.provider: groq``; ``--no-agent`` works with any provider.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from typing import Any

from pulse.config import Settings
from pulse.delivery.executor import BODY, INTRO, SECTION, DeliveryError, DeliveryExecutor
from pulse.delivery.mcp_client import MCPToolbox
from pulse.llm import LLMClient, load_prompt

log = logging.getLogger(__name__)


class AgentIncomplete(DeliveryError):
    """The agent stopped before every step was done (the deterministic driver can finish)."""


@dataclass
class AgentReport:
    turns: int = 0
    final: dict[str, Any] = field(default_factory=dict)
    mismatches: list[str] = field(default_factory=list)


def agent_input(executor: DeliveryExecutor) -> str:
    c, m = executor.content, executor.master
    steps = executor.remaining_steps()
    facts = {
        "run_week": c.run_week,
        "master_doc": {"doc_id": m.doc_id, "url": m.doc_url} if m else None,
        "master_doc_title": c.doc_title,
        "week_already_in_doc": not executor.need_append,
        "draft_recipient": c.draft_to,
        "draft_subject": c.subject,
        "placeholders": {
            "create_doc.text": INTRO,
            "append_to_doc.text": SECTION,
            "create_draft.body": BODY,
        },
    }
    return (
        f"Delivery facts:\n{json.dumps(facts, indent=2, ensure_ascii=False)}\n\n"
        f"Steps still to do, in order: {', '.join(steps) if steps else 'none'}."
    )


def _final_json(text: str | None) -> dict[str, Any]:
    if not text:
        return {}
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return {}
    try:
        value = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}


def _tool_args(raw: str | None) -> dict[str, Any] | str:
    try:
        value = json.loads(raw or "{}")
    except json.JSONDecodeError as exc:
        return f"ERROR: arguments are not valid JSON ({exc.msg}); send a JSON object"
    return value if isinstance(value, dict) else "ERROR: arguments must be a JSON object"


async def run_agent(
    llm: LLMClient, executor: DeliveryExecutor, toolbox: MCPToolbox, settings: Settings
) -> AgentReport:
    if settings.llm.provider != "groq":
        raise AgentIncomplete("the delivery agent's tool loop needs llm.provider: groq")
    system = load_prompt("delivery").text
    tools = toolbox.llm_tools()
    messages: list[dict[str, Any]] = [{"role": "user", "content": agent_input(executor)}]
    report = AgentReport()

    # Every turn either calls tools (bounded by the executor's call cap) or answers.
    for _ in range(settings.delivery.max_tool_calls + 2):
        report.turns += 1
        data = await asyncio.to_thread(
            llm.create,
            stage="delivery",
            system=system,
            messages=messages,
            tools=tools,
            max_tokens=settings.delivery.agent_max_tokens,
        )
        choice = (data.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        calls = message.get("tool_calls") or []
        if choice.get("finish_reason") == "length":
            raise AgentIncomplete("the agent's reply was cut off at agent_max_tokens")
        if not calls:
            report.final = _final_json(message.get("content"))
            break
        messages.append(
            {"role": "assistant", "content": message.get("content") or "", "tool_calls": calls}
        )
        for call in calls:
            fn = call.get("function") or {}
            args = _tool_args(fn.get("arguments"))
            if isinstance(args, str):
                reply = args
            else:
                reply = await executor.execute(str(fn.get("name")), args)
            log.info("delivery.agent %s -> %s", fn.get("name"), reply[:160])
            messages.append({"role": "tool", "tool_call_id": call.get("id"), "content": reply})

    if not executor.done:
        reason = report.final.get("error") or "it stopped answering"
        raise AgentIncomplete(f"the agent finished without {executor.remaining_steps()} ({reason})")
    assert executor.master is not None
    claimed_url, claimed_draft = report.final.get("doc_url"), report.final.get("draft_id")
    if claimed_url and claimed_url != executor.master.doc_url:
        report.mismatches.append(f"doc_url {claimed_url!r} != {executor.master.doc_url!r}")
    if claimed_draft and claimed_draft != executor.draft_id:
        report.mismatches.append(f"draft_id {claimed_draft!r} != {executor.draft_id!r}")
    if report.mismatches:
        log.warning(
            "delivery.agent: final answer disagrees with the tool results: %s", report.mismatches
        )
    return report
