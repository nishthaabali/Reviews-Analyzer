"""MCP client for the remote Docs + Gmail server (architecture.md §4.9, implementation-plan P7b).

* Connects over **Streamable HTTP** with the bearer token from ``PULSE_MCP_TOKEN``. Tests pass
  an in-process ``MCPServer`` instead, so they run through the same SDK client code.
* **Allowlist, fail closed:** only ``mcp.tool_allowlist`` (``create_doc``, ``append_to_doc``,
  ``create_draft``) is ever offered or callable. A missing allowlisted tool is an error, and
  ``send_email`` / ``replace_doc_content`` can't be allowlisted (config validation).
* Only connecting and listing tools is retried. A tool call is never retried blindly: an
  append that timed out may still have landed, and repeating it would duplicate the week.
* The server answers in plain text; :func:`parse_doc_id` and :func:`parse_draft_id` read the
  IDs out of it.
"""

from __future__ import annotations

import logging
import re
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from typing import Any

from pulse import __version__
from pulse.config import Settings

log = logging.getLogger(__name__)

DOC_ID_RE = re.compile(r"/document/d/([A-Za-z0-9_-]{10,})")
BARE_DOC_ID_RE = re.compile(r"[A-Za-z0-9_-]{20,}")
DRAFT_ID_RE = re.compile(r"Draft ID:\s*([A-Za-z0-9_-]+)")


class MCPError(RuntimeError):
    """The MCP server couldn't be reached, or a call failed in transport (outcome unknown)."""


@dataclass(frozen=True)
class ToolResult:
    text: str
    is_error: bool


def doc_url(doc_id: str) -> str:
    return f"https://docs.google.com/document/d/{doc_id}/edit"


def parse_doc_id(text: str) -> str | None:
    """A Doc ID from a docs.google.com URL, or a bare Doc ID."""
    if m := DOC_ID_RE.search(text):
        return m.group(1)
    value = text.strip()
    return value if BARE_DOC_ID_RE.fullmatch(value) else None


def parse_draft_id(text: str) -> str | None:
    m = DRAFT_ID_RE.search(text)
    return m.group(1) if m else None


def to_llm_tool(tool: Any) -> dict[str, Any]:
    """An MCP tool as an OpenAI-style function tool (the format Groq expects)."""
    return {
        "type": "function",
        "function": {
            "name": tool.name,
            "description": tool.description or "",
            "parameters": tool.input_schema or {"type": "object", "properties": {}},
        },
    }


class MCPToolbox:
    """The allowlisted tools of one connected MCP session."""

    def __init__(self, client: Any, allowlist: list[str], timeout: float) -> None:
        self._client = client
        self._allowlist = list(allowlist)
        self._timeout = timeout
        self.tools: dict[str, Any] = {}
        self.server_tools: list[str] = []

    async def load(self) -> None:
        listed = (await self._client.list_tools()).tools
        self.server_tools = sorted(t.name for t in listed)
        by_name = {t.name: t for t in listed}
        missing = [n for n in self._allowlist if n not in by_name]
        if missing:
            raise MCPError(
                f"the MCP server does not offer {missing} (it has {self.server_tools}); "
                "check the server deployment or mcp.tool_allowlist"
            )
        self.tools = {n: by_name[n] for n in self._allowlist}
        hidden = sorted(set(self.server_tools) - set(self._allowlist))
        log.info("mcp: tools offered %s; hidden from delivery %s", list(self.tools), hidden)

    def llm_tools(self) -> list[dict[str, Any]]:
        return [to_llm_tool(t) for t in self.tools.values()]

    async def call(self, name: str, args: dict[str, Any]) -> ToolResult:
        if name not in self.tools:  # second line of defence behind the executor's checks
            raise MCPError(f"tool {name!r} is not on the allowlist")
        try:
            result = await self._client.call_tool(name, args, read_timeout_seconds=self._timeout)
        except Exception as exc:  # transport, timeout or protocol: the outcome is unknown
            raise MCPError(f"{name} failed in transport: {type(exc).__name__}: {exc}") from exc
        text = "\n".join(
            getattr(c, "text", "") for c in (result.content or []) if getattr(c, "text", None)
        )
        return ToolResult(text=text.strip(), is_error=bool(result.is_error))


def _http_transport(settings: Settings, stack: AsyncExitStack) -> Any:
    import httpx2
    from mcp.client.streamable_http import streamable_http_client

    token = settings.mcp_token.get_secret_value() if settings.mcp_token else None
    if not token:
        raise MCPError("no MCP token: set PULSE_MCP_TOKEN in .env")
    cfg = settings.mcp.server
    http = httpx2.AsyncClient(
        headers={"Authorization": f"Bearer {token}"},
        timeout=httpx2.Timeout(cfg.timeout_seconds, connect=min(cfg.timeout_seconds, 20.0)),
    )
    return http, streamable_http_client(cfg.url, http_client=http, terminate_on_close=False)


@asynccontextmanager
async def open_toolbox(
    settings: Settings, *, server: Any | None = None
) -> AsyncIterator[MCPToolbox]:
    """Connect, list tools and yield the allowlisted toolbox.

    ``server`` (tests) is an in-process ``MCPServer``; otherwise ``mcp.server.url`` is used.
    """
    from mcp import Client
    from mcp.types import Implementation

    cfg = settings.mcp.server
    if server is None and cfg.is_placeholder:
        raise MCPError("mcp.server.url is not configured in config.yaml")
    attempts = 1 + (cfg.connect_retries if server is None else 0)
    last: Exception | None = None
    for attempt in range(1, attempts + 1):
        stack = AsyncExitStack()
        try:
            if server is None:
                http, transport = _http_transport(settings, stack)
                await stack.enter_async_context(http)
                target: Any = transport
                mode = "legacy"  # plain initialize handshake; the server is stateless HTTP
            else:
                target, mode = server, "auto"
            client = Client(
                target,
                mode=mode,
                read_timeout_seconds=cfg.timeout_seconds,
                client_info=Implementation(name="groww-pulse", version=__version__),
            )
            await stack.enter_async_context(client)
            toolbox = MCPToolbox(client, settings.mcp.tool_allowlist, cfg.timeout_seconds)
            await toolbox.load()
        except MCPError:
            await stack.aclose()
            raise
        except Exception as exc:  # connection refused, 401, 5xx on a cold start ...
            await stack.aclose()
            last = exc
            log.warning("mcp: connect attempt %d/%d failed: %s", attempt, attempts, exc)
            continue
        try:
            yield toolbox
        finally:
            await stack.aclose()
        return
    raise MCPError(f"could not connect to the MCP server: {type(last).__name__}: {last}")
