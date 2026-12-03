"""The ``delivered`` stage: one master Google Doc + a Gmail draft, via MCP (§4.9, P7).

1. Resolve the master Doc: ``delivery.master_doc`` from config, else the one saved in the
   store, else none yet (the first delivery creates it, exactly once).
2. Decide whether this week still needs appending. A week is ``appended`` only relative to
   the current master Doc. A week left ``pending`` by a crash blocks delivery until someone
   checks the Doc (``--confirm-append`` if the section is there, ``--force`` if it is not).
   ``--force`` on an appended week appends a section marked "revised"; nothing is replaced.
   So does a week whose note was rewritten (``pulse write --force``) after it was appended:
   the Doc must never keep a stale note while the draft carries the new one.
3. Connect to the MCP server and run the agent (or, with ``--no-agent``, the deterministic
   driver). If the agent stops before finishing, the deterministic driver completes the
   remaining steps from the saved state. A transport failure stops delivery instead, because
   its outcome is unknown.

Any failure leaves the run in ``delivery_failed``; ``pulse deliver --week`` retries.

Gmail drafts are never duplicated blindly (deployment-plan §3.3, R2):

* **A recorded draft is reused.** On the full-delivery path, a week whose section is already
  in the Doc (same note) and that has a draft ID gets no new draft: a rerun after a crash
  between Gmail saving the draft and the stage completing touches nothing. ``--force`` or a
  changed note still appends a revised section and drafts again.
* **An unconfirmed draft blocks drafting.** If the week's last draft call ended ``unknown``
  or was left ``pending``, the draft may or may not exist, so no draft call is made until a
  person checks Gmail Drafts: ``--confirm-draft`` (it is there) or ``--retry-draft`` (it is
  not: make one new draft).

:func:`deliver_steps` runs only the Doc step or only the draft step, with the deterministic
driver (the dashboard's report buttons, ``pulse deliver --only doc|draft``). The ``delivered``
stage is marked complete once both the week's section and a draft exist.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import date
from typing import Any

from pulse.analysis.service import ClientFactory, _LazyClient, default_client_factory
from pulse.config import Settings
from pulse.delivery.agent import AgentIncomplete, run_agent
from pulse.delivery.content import ContentError, build_content
from pulse.delivery.executor import (
    ALL_STEPS,
    DeliveryError,
    DeliveryExecutor,
    ToolCapExceeded,
    run_direct,
)
from pulse.delivery.mcp_client import MCPError, doc_url, open_toolbox, parse_doc_id
from pulse.llm import LLMError, load_prompt
from pulse.models import MasterDoc, RunStatus, Stage
from pulse.store import PulseStore, StageOutcome, run_stage

log = logging.getLogger(__name__)

DELIVERY_ERRORS = (DeliveryError, MCPError, ContentError, LLMError)
CONFIRMED_DRAFT_ID = "confirmed-by-operator"
"""The draft ID recorded by ``--confirm-draft``: the draft is in Gmail, its real ID unknown."""


def configured_master(settings: Settings) -> MasterDoc | None:
    ref = settings.delivery.master_doc
    if not ref:
        return None
    doc_id = parse_doc_id(ref)
    if doc_id is None:
        raise DeliveryError(f"delivery.master_doc is not a Google Doc ID or URL: {ref!r}")
    return MasterDoc(doc_id=doc_id, doc_url=doc_url(doc_id))


def resolve_master(settings: Settings, store: PulseStore) -> MasterDoc | None:
    configured = configured_master(settings)
    stored = store.load_master_doc()
    if configured is not None:
        if stored is None or stored.doc_id != configured.doc_id:
            store.save_master_doc(configured)
        return configured
    return stored


def deliver_stage(
    settings: Settings,
    store: PulseStore,
    run_week: str,
    *,
    force: bool = False,
    no_agent: bool = False,
    confirm_append: bool = False,
    reset_master_doc: bool = False,
    confirm_draft: bool = False,
    retry_draft: bool = False,
    server: Any | None = None,
    client_factory: ClientFactory | None = None,
    today: Callable[[], date] = date.today,
) -> StageOutcome[dict[str, Any]]:
    """Run the ``delivered`` stage. ``server`` (tests) is an in-process MCP server.

    ``confirm_draft`` / ``retry_draft`` resolve a draft call that never confirmed; neither
    combines with another flag."""
    if (confirm_draft or retry_draft) and (
        (confirm_draft and retry_draft) or force or confirm_append or reset_master_doc
    ):
        raise DeliveryError(
            "--confirm-draft and --retry-draft can't be combined with each other, --force, "
            "--confirm-append or --reset-master-doc"
        )
    if reset_master_doc:
        old = store.clear_master_doc()
        log.warning(
            "delivery: forgot master Doc %s; the next delivery creates a new one",
            old.doc_id if old else None,
        )
    lazy = _LazyClient(client_factory or default_client_factory(settings))

    def action() -> dict[str, Any]:
        try:
            return _deliver(
                settings,
                store,
                run_week,
                force=force,
                no_agent=no_agent,
                confirm_append=confirm_append,
                confirm_draft=confirm_draft,
                retry_draft=retry_draft,
                server=server,
                lazy=lazy,
                today=today,
            )
        except DELIVERY_ERRORS as exc:
            store.set_status(run_week, RunStatus.DELIVERY_FAILED, f"delivered: {exc}")
            raise

    outcome = run_stage(
        store,
        run_week,
        Stage.DELIVERED,
        action,
        force=force or confirm_append or reset_master_doc or confirm_draft or retry_draft,
        details=lambda d: d,
    )
    return outcome


def deliver_steps(
    settings: Settings,
    store: PulseStore,
    run_week: str,
    steps: frozenset[str],
    *,
    draft_to: str | None = None,
    server: Any | None = None,
    client_factory: ClientFactory | None = None,
    today: Callable[[], date] = date.today,
) -> dict[str, Any]:
    """Only the Doc step (``{"doc"}``) or only the draft step (``{"draft"}``), with direct
    MCP calls. Marks ``delivered`` complete once the week has both its section and a draft.

    ``draft_to`` addresses the draft to these recipients instead of ``delivery.draft_to``
    (see :func:`pulse.delivery.content.parse_recipients`)."""
    unknown = set(steps) - ALL_STEPS
    if not steps or unknown:
        raise DeliveryError(f"steps must be a subset of {sorted(ALL_STEPS)}, got {sorted(steps)}")
    lazy = _LazyClient(client_factory or default_client_factory(settings))
    store.set_status(run_week, RunStatus.DELIVERING)
    try:
        result = _deliver(
            settings,
            store,
            run_week,
            force=False,
            no_agent=True,
            confirm_append=False,
            server=server,
            lazy=lazy,
            today=today,
            steps=frozenset(steps),
            draft_to=draft_to,
        )
    except DELIVERY_ERRORS as exc:
        store.set_status(run_week, RunStatus.DELIVERY_FAILED, f"delivered: {exc}")
        raise
    artifact = store.load_artifact(run_week)
    if artifact and artifact.doc_append_state == "appended" and artifact.draft_id:
        store.complete_stage(run_week, Stage.DELIVERED, result)
    else:
        store.set_status(run_week, RunStatus.PENDING)
    return result


def _deliver(
    settings: Settings,
    store: PulseStore,
    run_week: str,
    *,
    force: bool,
    no_agent: bool,
    confirm_append: bool,
    server: Any | None,
    lazy: _LazyClient,
    today: Callable[[], date],
    steps: frozenset[str] = ALL_STEPS,
    draft_to: str | None = None,
    confirm_draft: bool = False,
    retry_draft: bool = False,
) -> dict[str, Any]:
    if not store.is_complete(run_week, Stage.VALIDATED):
        raise DeliveryError(f"{run_week} has no validated note yet; run `pulse write` first")
    note = store.load_pulse(run_week)
    if note is None:
        raise DeliveryError(f"no saved note for {run_week}; run `pulse write --force`")
    if draft_to is None and "draft" in steps and settings.delivery.draft_to_is_placeholder:
        raise DeliveryError("set delivery.draft_to in config.yaml to your own address or alias")

    master = resolve_master(settings, store)
    artifact = store.load_artifact(run_week)
    same_doc = bool(artifact and master and artifact.doc_id == master.doc_id)
    state = artifact.doc_append_state if (artifact and same_doc) else "none"
    if state == "pending" and confirm_append:
        store.set_append_state(run_week, "appended")
        state = "appended"
        log.info("delivery: %s confirmed as already in the master Doc", run_week)
    if state == "pending" and not force:
        raise DeliveryError(
            f"the last append of {run_week} did not finish cleanly, so it may or may not be in "
            f"the master Doc ({master.doc_url if master else '?'}). Check the Doc, then run "
            f"`pulse deliver --week {run_week} --confirm-append` if the section is there, or "
            "`--force` if it is not."
        )
    current = build_content(settings, run_week, note, draft_to=draft_to)
    note_changed = bool(
        state == "appended"
        and artifact
        and artifact.note_hash
        and artifact.note_hash != current.note_hash
    )
    if note_changed:
        log.info(
            "delivery: the %s note changed since it was appended; appending a revision", run_week
        )
    need_append = state != "appended" or force or note_changed
    revised = state == "appended" and need_append
    content = (
        build_content(settings, run_week, note, revised_on=today(), draft_to=draft_to)
        if revised
        else current
    )
    if "doc" not in steps and need_append:
        raise DeliveryError(
            f"the {run_week} section is not in the master Doc yet; append it first "
            f"(`pulse deliver --week {run_week} --only doc`)"
        )

    # R2: a draft call that never confirmed blocks drafting until a person checks Gmail.
    draft_blocked = "draft" in steps and store.draft_unconfirmed(run_week)
    if (confirm_draft or retry_draft) and not draft_blocked:
        flag = "--confirm-draft" if confirm_draft else "--retry-draft"
        raise DeliveryError(
            f"{flag} is only for a week whose last draft did not confirm; the last draft of "
            f"{run_week} did, so there is nothing to resolve"
        )
    if draft_blocked and confirm_draft:
        event = store.add_delivery_event(run_week, "draft")
        store.finish_delivery_event(event, "succeeded", external_id=CONFIRMED_DRAFT_ID)
        store.record_draft(run_week, CONFIRMED_DRAFT_ID)
        artifact = store.load_artifact(run_week)
        log.info("delivery: the %s draft was confirmed as present in Gmail Drafts", run_week)
    elif draft_blocked and not retry_draft:
        raise DeliveryError(
            f"the last draft of {run_week} did not confirm, so it may or may not be in Gmail "
            f"Drafts. Check Gmail Drafts, then run `pulse deliver --week {run_week} "
            f"--confirm-draft` if the draft is there, or `pulse deliver --week {run_week} "
            "--retry-draft` if it is not."
        )

    # R2: a recorded draft is never re-created on the full path when nothing new is appended.
    reused_draft = (
        artifact.draft_id
        if (steps == ALL_STEPS and not need_append and not retry_draft and artifact)
        else None
    )
    if reused_draft and master is not None:
        log.info(
            "delivery %s: the week is in the master Doc and has draft %s; nothing to do",
            run_week,
            reused_draft,
        )
        return {
            "doc_url": master.doc_url,
            "doc_id": master.doc_id,
            "draft_id": reused_draft,
            "draft_to": content.draft_to,
            "subject": content.subject,
            "created_master_doc": False,
            "appended": False,
            "revised_section": False,
            "note_changed": False,
            "reused_draft": True,
            "draft_confirmed": confirm_draft,
            "driver": "none",
            "steps": sorted(steps),
            "tool_calls": [],
            "usage": lazy.usage_since(lazy.mark()),
        }
    if steps == {"doc"} and master is not None and not need_append:
        log.info("delivery %s: the week is already in the master Doc; nothing to do", run_week)
        return {
            "doc_url": master.doc_url,
            "doc_id": master.doc_id,
            "draft_id": None,
            "appended": False,
            "created_master_doc": False,
            "revised_section": False,
            "note_changed": False,
            "driver": "direct",
            "steps": sorted(steps),
            "tool_calls": [],
            "usage": lazy.usage_since(lazy.mark()),
        }
    mark = lazy.mark()

    async def go() -> dict[str, Any]:
        async with open_toolbox(settings, server=server) as toolbox:
            executor = DeliveryExecutor(
                store=store,
                toolbox=toolbox,
                content=content,
                master=master,
                need_append=need_append,
                max_calls=settings.delivery.max_tool_calls,
                steps=steps,
            )
            driver, fallback, agent_info = "direct", None, {}
            if not no_agent:
                driver = "agent"
                try:
                    report = await run_agent(lazy.get(), executor, toolbox, settings)
                    agent_info = {"turns": report.turns, "mismatches": report.mismatches}
                except (AgentIncomplete, ToolCapExceeded, LLMError) as exc:
                    fallback = f"{type(exc).__name__}: {exc}"
                    log.warning(
                        "delivery: agent stopped early (%s); finishing with direct MCP calls",
                        fallback,
                    )
                    executor.calls = 0  # fresh cap for the deterministic steps
            if not executor.done:
                await run_direct(executor)
            assert executor.master is not None
            return {
                "doc_url": executor.master.doc_url,
                "doc_id": executor.master.doc_id,
                "draft_id": executor.draft_id,
                "draft_to": content.draft_to,
                "subject": content.subject,
                "created_master_doc": executor.created_master,
                "appended": executor.appended,
                "revised_section": content.revised and executor.appended,
                "note_changed": note_changed,
                "reused_draft": False,
                "draft_confirmed": False,
                "driver": driver,
                "agent": agent_info,
                "agent_fallback": fallback,
                "steps": sorted(steps),
                "tool_calls": executor.log,
                "server_tools": toolbox.server_tools,
                "offered_tools": list(toolbox.tools),
            }

    result = asyncio.run(go())
    result["prompt"] = load_prompt("delivery").id
    result["usage"] = lazy.usage_since(mark)
    log.info(
        "delivery %s: draft %s, doc %s (appended=%s, new doc=%s)",
        run_week,
        result["draft_id"],
        result["doc_url"],
        result["appended"],
        result["created_master_doc"],
    )
    return result
