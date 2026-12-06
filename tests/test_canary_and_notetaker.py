"""Tests for CanaryErasureVerifier and CausalNotebookCompactor (v1.2.0)."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.canary_and_notetaker import (
    AuditLogEntry,
    CanaryErasureVerifier,
    CausalNotebookCompactor,
    TrajectoryStepObservation,
)
from app.main import app


def test_canary_erasure_verifier_catches_residual_hits_and_audit_leaks() -> None:
    with pytest.raises(ValueError, match="max_allowed_audit_raw_chars"):
        CanaryErasureVerifier(max_allowed_audit_raw_chars=-1)
    with pytest.raises(ValueError, match="seed_label"):
        CanaryErasureVerifier.mint_canary("  ")

    canary = CanaryErasureVerifier.mint_canary("2026-12-monthly-gdpr-audit")
    assert canary.startswith("ZZQX-DELETE-CANARY-")

    verifier = CanaryErasureVerifier()
    with pytest.raises(ValueError, match="non-empty"):
        verifier.verify_erasure(
            canary_token="",
            deleted_doc_id="DOC-77",
            vector_payloads={},
            lexical_index_docs={},
            semantic_cache_entries={},
            audit_entries=[],
        )

    clean = verifier.verify_erasure(
        canary_token=canary,
        deleted_doc_id="DOC-77",
        vector_payloads={"DOC-88#c1": "governed public summary"},
        lexical_index_docs={"DOC-88": "governed public summary"},
        semantic_cache_entries={"q1": "answer from DOC-88"},
        audit_entries=[
            AuditLogEntry(
                trace_id="tr-101",
                principal_id="analyst-1",
                retrieved_chunk_ids=("DOC-88#c1", "DOC-88#c2"),
                raw_text_logged="",
            )
        ],
    )
    assert clean.erasure_verified is True
    assert clean.chunk_id_only_compliant is True
    assert len(clean.attestation_sha256) == 64

    leaked = verifier.verify_erasure(
        canary_token=canary,
        deleted_doc_id="DOC-77",
        vector_payloads={"DOC-77#c0": f"secret {canary}"},
        lexical_index_docs={"DOC-77": "stale fts5 row"},
        semantic_cache_entries={"q_cached": f"cached {canary}"},
        audit_entries=[
            AuditLogEntry(
                trace_id="tr-leak",
                principal_id="analyst-1",
                retrieved_chunk_ids=("DOC-77#c0",),
                raw_text_logged="confidential clause plaintext logged in telemetry",
            )
        ],
    )
    assert leaked.erasure_verified is False
    assert leaked.chunk_id_only_compliant is False
    assert leaked.residual_vector_hits == ("DOC-77#c0",)
    assert leaked.residual_lexical_hits == ("DOC-77",)
    assert leaked.residual_cache_hits == ("q_cached",)
    assert leaked.audit_plaintext_leak_traces == ("tr-leak",)


def test_causal_notebook_compactor_ranks_by_discounted_return_to_go() -> None:
    with pytest.raises(ValueError, match="gamma"):
        CausalNotebookCompactor(gamma=0.0)
    with pytest.raises(ValueError, match="max_rules"):
        CausalNotebookCompactor(max_rules=0)

    compactor = CausalNotebookCompactor(gamma=0.9, max_rules=5, min_causal_score=0.30)
    with pytest.raises(ValueError, match="at least one"):
        compactor.compact_trajectories([])

    traj_1 = [
        TrajectoryStepObservation(
            step_index=0,
            context_trigger="SQLite FTS5 lock busy during concurrent ingest",
            action_taken="Enable WAL journal mode and busy_timeout=5000ms",
            verification_signal="PRAGMA journal_mode == wal and 0 OperationalError",
            immediate_reward=0.2,
        ),
        TrajectoryStepObservation(
            step_index=1,
            context_trigger="Verbose exploratory ls listing",
            action_taken="ls -la",
            verification_signal="stdout",
            immediate_reward=0.0,
            is_noise_or_reverted=True,
        ),
        TrajectoryStepObservation(
            step_index=2,
            context_trigger="Re-run batch index update after WAL switch",
            action_taken="Commit batch transaction in 250-doc chunks",
            verification_signal="all 1000 docs searchable",
            immediate_reward=1.0,
        ),
    ]
    traj_2 = [
        TrajectoryStepObservation(
            step_index=0,
            context_trigger="Unhelpful dead-end retry",
            action_taken="sleep 1",
            verification_signal="still failing",
            immediate_reward=-0.5,
        ),
        TrajectoryStepObservation(
            step_index=1,
            context_trigger="",
            action_taken="",
            verification_signal="",
            immediate_reward=0.0,
        ),
    ]

    rep = compactor.compact_trajectories([traj_1, traj_2, []])
    assert rep.input_step_count == 5
    assert rep.retained_rule_count == 2
    assert rep.compaction_ratio == 0.6
    assert "WAL journal mode" in rep.markdown_notebook
    assert "sleep 1" not in rep.markdown_notebook


def test_fastapi_canary_and_notebook_endpoints() -> None:
    client = TestClient(app)
    canary = CanaryErasureVerifier.mint_canary("api-check")
    r_can = client.post(
        "/api/privacy/verify-canary",
        json={
            "canary_token": canary,
            "deleted_doc_id": "DOC-9",
            "vector_payloads": {},
            "lexical_index_docs": {},
            "semantic_cache_entries": {},
            "audit_entries": [{"trace_id": "t1", "retrieved_chunk_ids": ["DOC-1#c0"]}],
        },
    )
    assert r_can.status_code == 200
    assert r_can.json()["erasure_verified"] is True

    assert client.post("/api/privacy/verify-canary", json={"canary_token": ""}).status_code == 400

    r_nb = client.post(
        "/api/notebook/compact",
        json={
            "gamma": 0.9,
            "trajectories": [
                [
                    {
                        "step_index": 0,
                        "context_trigger": "Zero retrieval hits above threshold",
                        "action_taken": "Abstain in code without calling LLM",
                        "verification_signal": "0 fabricated citations",
                        "immediate_reward": 1.0,
                    }
                ]
            ],
        },
    )
    assert r_nb.status_code == 200
    assert r_nb.json()["retained_rule_count"] == 1
    assert client.post("/api/notebook/compact", json={"trajectories": []}).status_code == 400
