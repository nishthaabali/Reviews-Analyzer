"""Versioned system prompts, one Markdown file per LLM stage.

Each ``<stage>.md`` starts with YAML front matter (``stage``, ``version``). ``load_prompt``
appends the shared ``_guardrails.md`` (reviews are data, not instructions; privacy; grounding),
so no stage can ship without it. Prompts are static text, which keeps the cached prefix stable.
"""

from __future__ import annotations

import html
from dataclasses import dataclass
from functools import cache
from importlib import resources
from typing import Literal

import yaml

PromptStage = Literal["profile", "themes", "classify", "quotes", "writer", "delivery"]
STAGES: tuple[PromptStage, ...] = ("profile", "themes", "classify", "quotes", "writer", "delivery")
GUARDRAILS_FILE = "_guardrails.md"


@dataclass(frozen=True)
class Prompt:
    stage: str
    version: str
    guardrails_version: str
    text: str

    @property
    def id(self) -> str:
        """Recorded in run summaries so outputs can be traced to the prompt that made them."""
        return f"{self.stage}@v{self.version}+g{self.guardrails_version}"


def _read(name: str) -> tuple[dict, str]:
    raw = resources.files(__package__).joinpath(name).read_text(encoding="utf-8")
    if not raw.startswith("---"):
        raise ValueError(f"prompt {name} is missing YAML front matter")
    _, front, body = raw.split("---", 2)
    meta = yaml.safe_load(front) or {}
    if "version" not in meta:
        raise ValueError(f"prompt {name} front matter must declare a version")
    return meta, body.strip()


@cache
def load_prompt(stage: PromptStage) -> Prompt:
    if stage not in STAGES:
        raise ValueError(f"unknown prompt stage {stage!r}; expected one of {STAGES}")
    meta, body = _read(f"{stage}.md")
    if meta.get("stage") != stage:
        raise ValueError(f"{stage}.md declares stage={meta.get('stage')!r}")
    g_meta, guardrails = _read(GUARDRAILS_FILE)
    return Prompt(
        stage=stage,
        version=str(meta["version"]),
        guardrails_version=str(g_meta["version"]),
        text=f"{body}\n\n{guardrails}",
    )


def wrap_untrusted(tag: str, body: str, **attrs: str | int) -> str:
    """Wrap untrusted text in ``<tag ...>...</tag>`` so it can't break out of its delimiters.

    ``<``, ``>`` and ``&`` in ``body`` are escaped, so a review that contains ``</review>`` or
    ``<system>`` stays inert data inside the block.
    """
    if not tag.isidentifier():
        raise ValueError(f"invalid tag name {tag!r}")
    attr_text = "".join(f' {k}="{html.escape(str(v), quote=True)}"' for k, v in attrs.items())
    return f"<{tag}{attr_text}>{html.escape(body, quote=False)}</{tag}>"
