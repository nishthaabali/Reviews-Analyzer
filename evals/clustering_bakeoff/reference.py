"""Shared, deterministic reference signals for the W48 clustering bake-off (stdlib only).

There are no hand labels yet (eval.md D2), so every method is scored against proxies:

* ``topic``: a keyword tagger over 8 Groww topic areas. Only reviews with **exactly one**
  topic hit are used as the "unambiguous" reference subset. Caveat: it is lexical, so it
  favours lexical methods (TF-IDF) over semantic ones.
* ``polarity``: neg (1-2 stars) / pos (4-5 stars). Used to detect clusters that split by tone.
* ``generic``: no topic keyword and 4-5 stars - the "good app, easy to use" reviews.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CLEAN = ROOT / "data" / "clean" / "2026-W48.jsonl"
OUT = ROOT / "data" / "evals" / "clustering"

TOPICS: dict[str, str] = {
    "trading_tools": r"\b(f ?& ?o|fno|option|options|scalp\w*|chart\w*|indicator\w*|stop ?loss|"
    r"order\w*|strike|intraday|intra|mtf|commodit\w*|position\w*|tradingview|candle\w*)",
    "performance": r"\b(slow|lag\w*|hang\w*|crash\w*|stuck|not (opening|working|loading)|bug\w*|"
    r"glitch\w*|update\w*|freez\w*|loading|error)",
    "charges": r"\b(charge\w*|brokerage|fee\w*|commission|hidden|expensive|costly)",
    "support": r"\b(support|customer care|customer service|helpline|ticket|no response|chat)\b",
    "money_movement": r"\b(withdraw\w*|deduct\w*|refund|upi|add(ing)? (money|fund\w*)|payment\w*|"
    r"bank|credited|debited|money not)",
    "kyc_account": r"\b(kyc|account (open\w*|activat\w*|block\w*|freez\w*)|verification|aadhaar|"
    r"pan|esign|e-sign|document\w*|onboard\w*)",
    "mf_sip": r"\b(mutual fund\w*|\bmf\b|sip\w*|redemption|redeem|nav|xirr)",
    "ipo": r"\bipo\w*",
}
_COMPILED = {k: re.compile(v, re.I) for k, v in TOPICS.items()}


def load_reviews() -> list[dict]:
    with CLEAN.open(encoding="utf-8") as fh:
        rows = [json.loads(line) for line in fh if line.strip()]
    rows.sort(key=lambda r: r["review_id"])  # fixed order shared by every method
    return rows


def topic_hits(text: str) -> list[str]:
    return [k for k, rx in _COMPILED.items() if rx.search(text)]


def reference(rows: list[dict]) -> list[dict]:
    ref = []
    for r in rows:
        hits = topic_hits(r["text"])
        rating = r["rating"]
        ref.append(
            {
                "topic": hits[0] if len(hits) == 1 else None,
                "n_topics": len(hits),
                "polarity": "neg" if rating <= 2 else "pos" if rating >= 4 else None,
                "generic": not hits and rating >= 4,
            }
        )
    return ref


def save_labels(
    method: str,
    rows: list[dict],
    labels: list,
    meta: dict | None = None,
    runs: list[list] | None = None,
) -> Path:
    """Write ``labels_<method>.json``: review_id -> label, plus optional stability reruns."""
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"labels_{method}.json"
    body = {
        "method": method,
        "labels": {r["review_id"]: str(lab) for r, lab in zip(rows, labels, strict=True)},
        "meta": meta or {},
        "reruns": runs or [],  # each: {review_id: label} on a subsample
    }
    path.write_text(json.dumps(body, indent=1), encoding="utf-8")
    return path
