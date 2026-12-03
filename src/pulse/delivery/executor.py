"""Guarded execution of delivery tool calls (architecture.md §4.9, implementation-plan P7c).

Both drivers go through :class:`DeliveryExecutor`: the LLM agent and the deterministic
``--no-agent`` path. Every call is checked in code before it reaches the MCP server, and
state is saved right after each step, so a crash or a misbehaving model can't duplicate the
Doc or the week's section.

Checks:

* ``create_doc``: only when no master Doc is known, at most once, with the configured title.
* ``append_to_doc``: only to the master Doc, only with the code-built week section, and only
  if the week isn't already appended to it. State goes ``pending`` -> ``appended``. A server
  error resets it to ``none`` (nothing was written); a transport failure leaves it
  ``pending`` (unknown outcome) and stops delivery for a manual check.
* ``create_draft``: only after the week's section is in the Doc, exactly to the delivery's
  recipients (``delivery.draft_to``, or the addresses typed on the dashboard's Reports page),
  no CC, with the configured subject and the code-built body, at most once per run.

Content is never typed by the model: it passes the placeholders below and the executor
substitutes the exact text.

Every MCP call is also recorded as a ``delivery_event`` (P15): ``pending`` right before the
call, then ``succeeded`` with the Doc or Draft ID, ``failed`` with the server's error, or
``unknown`` when the transport failed or the reply can't be read (it may have landed).

``steps`` limits a delivery to the Doc (``{"doc"}``: create the master Doc if needed and
append the week) or the draft (``{"draft"}``), for the dashboard's report buttons.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from pulse.delivery.content import DeliveryContent
from pulse.delivery.mcp_client import (
    MCPError,
    MCPToolbox,
    doc_url,
    parse_doc_id,
    parse_draft_id,
)
from pulse.models import MasterDoc
from pulse.store import PulseStore

log = logging.getLogger(__name__)

ALL_STEPS: frozenset[str] = frozenset({"doc", "draft"})
SECTION = "<<WEEK_SECTION>>"
INTRO = "<<DOC_INTRO>>"
BODY = "<<EMAIL_BODY>>"


class DeliveryError(RuntimeError):
    """Delivery can't continue safely. The message says what to do next."""


class ToolCapExceeded(DeliveryError):
    pass


@dataclass
class DeliveryExecutor:
    store: PulseStore
    toolbox: MCPToolbox
    content: DeliveryContent
    master: MasterDoc | None
    need_append: bool
    max_calls: int
    steps: frozenset[str] = ALL_STEPS
    calls: int = 0
    created_master: bool = False
    appended: bool = False
    draft_id: str | None = None
    log: list[dict[str, Any]] = field(default_factory=list)

    # -- state ----------------------------------------------------------------

    @property
    def doc_done(self) -> bool:
        return self.master is not None and not self.need_append

    @property
    def done(self) -> bool:
        doc_ok = "doc" not in self.steps or self.doc_done
        draft_ok = "draft" not in self.steps or self.draft_id is not None
        return doc_ok and draft_ok

    def remaining_steps(self) -> list[str]:
        steps = []
        if "doc" in self.steps:
            if self.master is None:
                steps.append("create_doc")
            if self.need_append:
                steps.append("append_to_doc")
        if "draft" in self.steps and self.draft_id is None:
            steps.append("create_draft")
        return steps

    # -- entry point ----------------------------------------------------------

    async def execute(self, name: str, args: dict[str, Any]) -> str:
        """Run one tool call. Returns the text for the tool message; it starts with
        ``ERROR:`` when the call was refused or the server reported an error."""
        self.calls += 1
        if self.calls > self.max_calls:
            raise ToolCapExceeded(
                f"delivery stopped after {self.max_calls} tool calls; still to do: "
                f"{self.remaining_steps()}"
            )
        handler = {
            "create_doc": self._create_doc,
            "append_to_doc": self._append,
            "create_draft": self._draft,
        }.get(name)
        if handler is None:
            return self._refuse(name, f"tool {name!r} is not available for delivery")
        args = args if isinstance(args, dict) else {}
        return await handler(args)

    def _refuse(self, name: str, reason: str) -> str:
        self.log.append({"tool": name, "outcome": "refused", "reason": reason})
        log.warning("delivery: refused %s: %s", name, reason)
        return f"ERROR: refused by the pipeline: {reason}"

    def _server_error(self, name: str, text: str) -> str:
        self.log.append({"tool": name, "outcome": "server_error", "message": text[:300]})
        return f"ERROR: {text or 'the tool reported an error'}"

    # -- tools ----------------------------------------------------------------

    async def _create_doc(self, args: dict[str, Any]) -> str:
        name = "create_doc"
        if self.master is not None:
            return self._refuse(
                name, f"the master Doc already exists ({self.master.doc_id}); append to it"
            )
        if args.get("title") != self.content.doc_title:
            return self._refuse(name, f"title must be exactly {self.content.doc_title!r}")
        if args.get("text") not in (None, "", INTRO, self.content.doc_intro):
            return self._refuse(name, f"text must be the placeholder {INTRO}")

        event = self.store.add_delivery_event(self.content.run_week, "create_doc")
        try:
            result = await self.toolbox.call(
                name, {"title": self.content.doc_title, "text": self.content.doc_intro}
            )
        except MCPError as exc:
            self.store.finish_delivery_event(event, "unknown", error=str(exc))
            raise
        if result.is_error:
            self.store.finish_delivery_event(event, "failed", error=result.text)
            return self._server_error(name, result.text)
        doc_id = parse_doc_id(result.text)
        if doc_id is None:
            self.store.finish_delivery_event(event, "unknown", error="no Doc URL in the reply")
            raise DeliveryError(
                f"create_doc succeeded but returned no Doc URL ({result.text[:200]!r}). If a "
                "Doc was created, set delivery.master_doc to it before re-running."
            )
        self.store.finish_delivery_event(event, "succeeded", external_id=doc_id)
        self.master = MasterDoc(doc_id=doc_id, doc_url=doc_url(doc_id))
        self.store.save_master_doc(self.master)  # saved at once: never create a second one
        self.created_master = True
        self.log.append({"tool": name, "outcome": "ok", "doc_id": doc_id})
        log.info("delivery: created master Doc %s", doc_id)
        return f"Created the master Doc. doc_id: {doc_id} url: {self.master.doc_url}"

    async def _append(self, args: dict[str, Any]) -> str:
        name = "append_to_doc"
        if self.master is None:
            return self._refuse(name, "there is no master Doc yet; call create_doc first")
        if not self.need_append:
            return self._refuse(name, "this week's section is already in the Doc; do not append")
        target = parse_doc_id(str(args.get("document", "")))
        if target != self.master.doc_id:
            return self._refuse(name, f"document must be the master Doc {self.master.doc_id}")
        if args.get("text") not in (SECTION, self.content.section):
            return self._refuse(name, f"text must be the placeholder {SECTION}")
        if args.get("add_timestamp"):
            return self._refuse(name, "add_timestamp must be false; the section has its heading")

        run_week = self.content.run_week
        before = self.store.load_artifact(run_week)
        self.store.set_append_state(
            run_week, "pending", doc_id=self.master.doc_id, doc_url=self.master.doc_url
        )
        event = self.store.add_delivery_event(run_week, "append", target=self.master.doc_id)
        try:
            result = await self.toolbox.call(
                name, {"document": self.master.doc_id, "text": self.content.section}
            )
        except MCPError as exc:
            self.store.finish_delivery_event(event, "unknown", error=str(exc))
            raise DeliveryError(
                f"{exc}. The append may or may not have landed, so {run_week} is left "
                f"'pending'. Check the master Doc ({self.master.doc_url}) for the {run_week} "
                f"section, then run `pulse deliver --week {run_week} --confirm-append` if it "
                f"is there, or `pulse deliver --week {run_week} --force` if it is not."
            ) from exc
        if result.is_error:  # the server refused before writing: nothing was appended
            self.store.set_append_state(run_week, before.doc_append_state if before else "none")
            self.store.finish_delivery_event(event, "failed", error=result.text)
            return self._server_error(name, result.text)
        if not result.text.startswith("Appended"):
            self.store.finish_delivery_event(
                event, "unknown", error=f"unexpected reply: {result.text[:200]}"
            )
            raise DeliveryError(
                f"append_to_doc returned an unexpected reply ({result.text[:200]!r}); "
                f"{run_week} is left 'pending'. Check the master Doc, then use "
                "--confirm-append or --force."
            )
        self.store.set_append_state(run_week, "appended", note_hash=self.content.note_hash)
        self.store.finish_delivery_event(event, "succeeded", external_id=self.master.doc_id)
        self.need_append = False
        self.appended = True
        self.log.append({"tool": name, "outcome": "ok", "revised": self.content.revised})
        return f"Appended this week's section to the master Doc ({self.master.doc_url})."

    async def _draft(self, args: dict[str, Any]) -> str:
        name = "create_draft"
        if self.master is None or self.need_append:
            return self._refuse(name, "append this week's section to the master Doc first")
        if self.draft_id is not None:
            return self._refuse(name, f"the draft was already created ({self.draft_id})")
        to = str(args.get("to", "")).strip()
        if to.casefold() != self.content.draft_to.casefold():
            return self._refuse(name, f"to must be exactly {self.content.draft_to}")
        if str(args.get("cc") or "").strip():
            return self._refuse(name, "cc must be empty")
        if args.get("subject") != self.content.subject:
            return self._refuse(name, f"subject must be exactly {self.content.subject!r}")
        body = self.content.email_body(self.master.doc_url)
        if args.get("body") not in (BODY, body):
            return self._refuse(name, f"body must be the placeholder {BODY}")

        event = self.store.add_delivery_event(self.content.run_week, "draft")
        try:
            result = await self.toolbox.call(
                name, {"to": self.content.draft_to, "subject": self.content.subject, "body": body}
            )
        except MCPError as exc:
            self.store.finish_delivery_event(event, "unknown", error=str(exc))
            raise
        if result.is_error:
            self.store.finish_delivery_event(event, "failed", error=result.text)
            return self._server_error(name, result.text)
        draft_id = parse_draft_id(result.text)
        if draft_id is None:
            self.store.finish_delivery_event(event, "unknown", error="no draft ID in the reply")
            raise DeliveryError(f"create_draft returned no draft ID ({result.text[:200]!r})")
        self.store.finish_delivery_event(event, "succeeded", external_id=draft_id)
        self.draft_id = draft_id
        self.store.record_draft(self.content.run_week, draft_id)
        self.log.append({"tool": name, "outcome": "ok", "draft_id": draft_id})
        return f"Draft saved (not sent). draft_id: {draft_id}"


async def run_direct(executor: DeliveryExecutor) -> None:
    """The deterministic driver (``--no-agent``): the same guarded calls, in fixed order."""

    async def step(name: str, args: dict[str, Any]) -> None:
        reply = await executor.execute(name, args)
        if reply.startswith("ERROR"):
            raise DeliveryError(f"{name}: {reply}")

    content = executor.content
    if "doc" in executor.steps:
        if executor.master is None:
            await step("create_doc", {"title": content.doc_title, "text": INTRO})
        if executor.need_append:
            assert executor.master is not None
            await step("append_to_doc", {"document": executor.master.doc_id, "text": SECTION})
    if "draft" in executor.steps and executor.draft_id is None:
        await step(
            "create_draft", {"to": content.draft_to, "subject": content.subject, "body": BODY}
        )
