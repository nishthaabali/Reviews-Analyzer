"""On-disk cache of the normalised fetch: ``data/raw/<run_week>.jsonl`` + ``.meta.json``.

The cache lets later stages re-run without fetching again, and serves as the "cached raw
fetch" fallback when a forced re-fetch comes back short (EC-ING-03). Files are written
atomically, so an interrupted run never leaves a half-written cache behind.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Generic, TypeVar

from pydantic import BaseModel

from pulse.models import RawReview

ALLOWED_KEYS = frozenset(RawReview.model_fields)
# Identity fields of the sources. None of these may ever appear in a saved file.
IDENTITY_KEYS = frozenset(
    {"userName", "userImage", "replyContent", "repliedAt", "author", "reviewId", "user_name"}
)
_IDENTITY_KEY_RE = re.compile(r'"(' + "|".join(sorted(IDENTITY_KEYS)) + r')"\s*:')


T = TypeVar("T", bound=BaseModel)


class JsonlCache(Generic[T]):
    """``<dir>/<run_week>.jsonl`` of one pydantic model, plus a ``.meta.json`` sidecar."""

    def __init__(self, directory: Path, model: type[T]) -> None:
        self.directory = directory
        self.model = model

    def path(self, run_week: str) -> Path:
        return self.directory / f"{run_week}.jsonl"

    def meta_path(self, run_week: str) -> Path:
        return self.directory / f"{run_week}.meta.json"

    def exists(self, run_week: str) -> bool:
        return self.path(run_week).is_file()

    def save(self, run_week: str, records: list[T], meta: dict[str, Any]) -> Path:
        self.directory.mkdir(parents=True, exist_ok=True)
        body = "".join(r.model_dump_json() + "\n" for r in records)
        _atomic_write(self.path(run_week), body)
        _atomic_write(self.meta_path(run_week), json.dumps(meta, indent=2, default=str) + "\n")
        return self.path(run_week)

    def load(self, run_week: str) -> list[T]:
        with self.path(run_week).open(encoding="utf-8") as fh:
            return [self.model.model_validate_json(line) for line in fh if line.strip()]

    def load_meta(self, run_week: str) -> dict[str, Any]:
        path = self.meta_path(run_week)
        if not path.is_file():
            return {}
        return json.loads(path.read_text(encoding="utf-8"))


class RawCache(JsonlCache[RawReview]):
    """``data/raw/<run_week>.jsonl``: the normalised fetch."""

    def __init__(self, raw_dir: Path) -> None:
        super().__init__(raw_dir, RawReview)


def _atomic_write(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def identity_field_leaks(path: Path, allowed: frozenset[str] = ALLOWED_KEYS) -> list[str]:
    """Problems found in a saved raw file: unexpected keys or source identity fields.

    Used as the P1 exit gate ("no username or image field in any saved file").
    """
    problems: list[str] = []
    with path.open(encoding="utf-8") as fh:
        for n, line in enumerate(fh, start=1):
            if not line.strip():
                continue
            record = json.loads(line)
            extra = set(record) - allowed
            if extra:
                problems.append(f"line {n}: unexpected keys {sorted(extra)}")
            if _IDENTITY_KEY_RE.search(line):
                problems.append(f"line {n}: identity field present")
    return problems
