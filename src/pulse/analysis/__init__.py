"""Theme discovery, classification, aggregation and quote selection (Phases 4-5).

Phase 4: ``cluster`` (local embeddings + k-means), ``themes`` (per-cluster profiles + merge
into <= 5 themes), ``classify`` (per-review labels) and ``service`` (the resumable
``themed`` / ``classified`` stages, refinement and diagnostics).
"""
