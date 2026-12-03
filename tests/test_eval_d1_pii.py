"""Eval gate D1 (eval.md, P2): PII recall, precision and hard-negative false positives."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import pytest

from pulse.clean.pii import scan_pii

D1 = Path(__file__).resolve().parents[1] / "evals" / "datasets" / "D1_pii.jsonl"
CORE_KINDS = {"EMAIL", "PHONE", "PAN", "AADHAAR", "UPI"}


def _cases() -> list[dict]:
    return [json.loads(line) for line in D1.read_text(encoding="utf-8").splitlines() if line]


def _overlaps(a: tuple[int, int], b: tuple[int, int]) -> bool:
    return a[0] < b[1] and b[0] < a[1]


@pytest.fixture(scope="module")
def scored() -> dict:
    planted = detected_planted = 0
    missed: Counter[str] = Counter()
    planted_by_kind: Counter[str] = Counter()
    detections = true_detections = 0
    neg_total = neg_flagged = 0
    for case in _cases():
        matches = scan_pii(case["text"])
        spans = [(s["start"], s["end"]) for s in case["spans"]]
        detections += len(matches)
        true_detections += sum(
            1 for m in matches if any(_overlaps((m.start, m.end), s) for s in spans)
        )
        for s in case["spans"]:
            planted += 1
            planted_by_kind[s["kind"]] += 1
            if any(_overlaps((m.start, m.end), (s["start"], s["end"])) for m in matches):
                detected_planted += 1
            else:
                missed[s["kind"]] += 1
        if not spans:
            neg_total += 1
            neg_flagged += bool(matches)
    return {
        "recall": detected_planted / planted,
        "precision": true_detections / detections,
        "neg_fp": neg_flagged / neg_total,
        "missed": missed,
        "planted_by_kind": planted_by_kind,
        "neg_total": neg_total,
        "pos_total": planted,
    }


def test_dataset_shape(scored: dict) -> None:
    assert scored["pos_total"] >= 150 and scored["neg_total"] >= 150


def test_recall_gate(scored: dict) -> None:
    assert scored["recall"] >= 0.99, scored["missed"]


def test_core_kinds_have_full_recall(scored: dict) -> None:
    assert not (set(scored["missed"]) & CORE_KINDS), scored["missed"]


def test_precision(scored: dict) -> None:
    assert scored["precision"] >= 0.95


def test_hard_negative_false_positives(scored: dict) -> None:
    assert scored["neg_fp"] <= 0.02
