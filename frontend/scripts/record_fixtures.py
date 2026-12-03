"""Record the frontend's test fixtures from the real API (implementation-plan.md F7: MSW
fixtures recorded from the real W48 API). In-process, read-only, no server needed.

Run from the repository root, after an API change or a new analysis:

    .venv\\Scripts\\python.exe frontend\\scripts\\record_fixtures.py

Only dashboard routes are recorded. Review text is not copied into the repository: every
review's `text` (and an action's quote) is replaced by a placeholder of the same shape, so the
numbers, IDs, dates, themes and sentiments stay real.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from pulse.api import create_app
from pulse.config import load_settings

WEEK = "2026-W48"
API = "/api/v1"
OUT = Path(__file__).resolve().parents[1] / "src" / "test" / "fixtures"
ROUTES = {
    "status": f"{API}/status",
    "analyses": f"{API}/analyses?page_size=100",
    "analysis": f"{API}/analyses/{WEEK}",
    "overview": f"{API}/analyses/{WEEK}/overview",
    "themes": f"{API}/analyses/{WEEK}/themes",
    "theme-T2": f"{API}/analyses/{WEEK}/themes/T2",
    "theme-OTHER": f"{API}/analyses/{WEEK}/themes/OTHER",
    "analytics": f"{API}/analyses/{WEEK}/analytics",
    "analytics-rating-1": f"{API}/analyses/{WEEK}/analytics?rating=1",
    "analytics-theme-T2": f"{API}/analyses/{WEEK}/analytics?theme=T2",
    "reviews": f"{API}/analyses/{WEEK}/reviews?page_size=25",
    "weeks": f"{API}/analyses/{WEEK}/weeks",
    "week-W47": f"{API}/analyses/{WEEK}/weeks/2026-W47",
    "report": f"{API}/analyses/{WEEK}/report",
    "email": f"{API}/analyses/{WEEK}/report/email",
}
# The note as a file: recorded as text, served by the test server with its headers.
EXPORTS = {"md": f"{API}/analyses/{WEEK}/report/export?format=md"}


def scrub(value: Any) -> Any:
    """Replace review text with a placeholder, recursively."""
    if isinstance(value, list):
        return [scrub(v) for v in value]
    if not isinstance(value, dict):
        return value
    out = {k: scrub(v) for k, v in value.items()}
    if "review_id" in out and isinstance(out.get("text"), str):
        out["text"] = f"Review {out['review_id'][:8]}: {out['rating']}★ {out.get('sentiment')}."
    if isinstance(out.get("quote"), dict) and "text" in out["quote"]:
        out["quote"] = {**out["quote"], "text": f"Quote for {out.get('theme_id')}."}
    return out


def main() -> None:
    client = TestClient(create_app(load_settings(), require_token=False))
    OUT.mkdir(parents=True, exist_ok=True)
    for name, path in ROUTES.items():
        r = client.get(path)
        r.raise_for_status()
        body = scrub(r.json())
        (OUT / f"{name}.json").write_text(
            json.dumps(body, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n"
        )
        print(f"{name}.json  <- {path}")
    for fmt, path in EXPORTS.items():
        r = client.get(path)
        r.raise_for_status()
        (OUT / f"note.{fmt}").write_text(r.text, encoding="utf-8", newline="\n")
        print(f"note.{fmt}  <- {path}")


if __name__ == "__main__":
    main()
