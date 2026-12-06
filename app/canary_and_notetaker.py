"""Canary Erasure Audit & Causal Accumulated-Reward Notebook Compactor (v1.2.0).

Implements two regulated knowledge-base governance and agent-memory primitives:
1. ``CanaryErasureVerifier`` (``ZZQX-DELETE-CANARY`` privacy & right-to-erasure audit):
   verifies zero residual canary or deleted-document exposure across vector store payloads,
   lexical FTS5/BM25 indices, semantic response caches, and audit logs — while enforcing
   chunk-ID-only audit logging (rejecting raw confidential text leaks in telemetry).
2. ``CausalNotebookCompactor`` (``NoteTaker``, arXiv:2612.06319): distills multi-turn
   agent execution trajectories into a bounded notebook of causal ``when -> do -> verify``
   rules ranked by accumulated downstream outcome reward, pruning low-leverage episodic
   noise while preserving high-reward recovery invariants.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

_CHUNK_ID_RE = re.compile(r"^[A-Za-z0-9_.:/#-]{3,96}$")


@dataclass(frozen=True)
class AuditLogEntry:
    """Structured retrieval audit log record (must store chunk IDs, never raw confidential text)."""

    trace_id: str
    principal_id: str
    retrieved_chunk_ids: tuple[str, ...]
    raw_text_logged: str = ""


@dataclass(frozen=True)
class CanaryErasureReport:
    """End-to-end DELETE-CANARY erasure and chunk-ID-only audit verification report."""

    canary_token: str
    deleted_doc_id: str
    erasure_verified: bool
    chunk_id_only_compliant: bool
    residual_vector_hits: tuple[str, ...]
    residual_lexical_hits: tuple[str, ...]
    residual_cache_hits: tuple[str, ...]
    audit_plaintext_leak_traces: tuple[str, ...]
    attestation_sha256: str


class CanaryErasureVerifier:
    """Audits full deletion propagation across vector, lexical, cache, and audit-log surfaces."""

    def __init__(self, *, max_allowed_audit_raw_chars: int = 0) -> None:
        if max_allowed_audit_raw_chars < 0:
            raise ValueError("max_allowed_audit_raw_chars must be >= 0")
        self.max_allowed_audit_raw_chars = max_allowed_audit_raw_chars

    @staticmethod
    def mint_canary(seed_label: str) -> str:
        """Create a deterministic, collision-free synthetic canary marker."""
        clean = seed_label.strip()
        if not clean:
            raise ValueError("seed_label must be non-empty")
        suffix = hashlib.sha256(clean.encode("utf-8")).hexdigest()[:12].upper()
        return f"ZZQX-DELETE-CANARY-{suffix}"

    def verify_erasure(
        self,
        *,
        canary_token: str,
        deleted_doc_id: str,
        vector_payloads: Mapping[str, str],
        lexical_index_docs: Mapping[str, str],
        semantic_cache_entries: Mapping[str, str],
        audit_entries: Sequence[AuditLogEntry],
    ) -> CanaryErasureReport:
        token = canary_token.strip()
        doc_id = deleted_doc_id.strip()
        if not token or not doc_id:
            raise ValueError("canary_token and deleted_doc_id must be non-empty")

        vec_hits = sorted(
            cid
            for cid, text in vector_payloads.items()
            if token in text or cid == doc_id or cid.startswith(f"{doc_id}#")
        )
        lex_hits = sorted(
            did
            for did, text in lexical_index_docs.items()
            if token in text or did == doc_id or did.startswith(f"{doc_id}#")
        )
        cache_hits = sorted(
            ckey
            for ckey, body in semantic_cache_entries.items()
            if token in body or doc_id in body
        )

        leak_traces: list[str] = []
        for entry in audit_entries:
            has_raw_leak = len(entry.raw_text_logged.strip()) > self.max_allowed_audit_raw_chars
            has_canary = token in entry.raw_text_logged
            invalid_id = any(not _CHUNK_ID_RE.match(cid) for cid in entry.retrieved_chunk_ids)
            if has_raw_leak or has_canary or invalid_id:
                leak_traces.append(entry.trace_id)

        erasure_ok = not vec_hits and not lex_hits and not cache_hits
        audit_ok = len(leak_traces) == 0

        canonical_summary = (
            f"canary={token}|doc={doc_id}|erasure={erasure_ok}|audit={audit_ok}|"
            f"vec={len(vec_hits)}|lex={len(lex_hits)}|cache={len(cache_hits)}|leaks={len(leak_traces)}"
        )
        digest = hashlib.sha256(canonical_summary.encode("utf-8")).hexdigest()

        return CanaryErasureReport(
            canary_token=token,
            deleted_doc_id=doc_id,
            erasure_verified=erasure_ok and audit_ok,
            chunk_id_only_compliant=audit_ok,
            residual_vector_hits=tuple(vec_hits),
            residual_lexical_hits=tuple(lex_hits),
            residual_cache_hits=tuple(cache_hits),
            audit_plaintext_leak_traces=tuple(leak_traces),
            attestation_sha256=digest,
        )


@dataclass(frozen=True)
class TrajectoryStepObservation:
    """Single step from an episodic agent run annotated with immediate step reward."""

    step_index: int
    context_trigger: str
    action_taken: str
    verification_signal: str
    immediate_reward: float
    is_noise_or_reverted: bool = False


@dataclass(frozen=True)
class CausalNotebookRule:
    """Distilled causal rule weighted by discounted future accumulated outcome reward."""

    rule_key: str
    when_trigger: str
    do_action: str
    verify_check: str
    support_count: int
    accumulated_causal_score: float


@dataclass(frozen=True)
class CompactedNotebookReport:
    """Compacted NoteTaker causal memory report."""

    input_step_count: int
    retained_rule_count: int
    compaction_ratio: float
    rules: tuple[CausalNotebookRule, ...]
    markdown_notebook: str


class CausalNotebookCompactor:
    """Distills episodic trajectories into causal rules weighted by accumulated downstream reward."""

    def __init__(
        self,
        *,
        gamma: float = 0.90,
        max_rules: int = 12,
        min_causal_score: float = 0.25,
    ) -> None:
        if not (0.0 < gamma <= 1.0):
            raise ValueError("gamma must be in (0, 1]")
        if max_rules < 1:
            raise ValueError("max_rules must be >= 1")
        self.gamma = gamma
        self.max_rules = max_rules
        self.min_causal_score = min_causal_score

    def compact_trajectories(
        self, trajectories: Sequence[Sequence[TrajectoryStepObservation]]
    ) -> CompactedNotebookReport:
        """Compute discounted return-to-go G_t per step and retain top causal notebook rules."""
        if not trajectories:
            raise ValueError("trajectories must contain at least one trajectory")

        total_steps = 0
        agg_scores: dict[str, float] = {}
        agg_counts: dict[str, int] = {}
        exemplars: dict[str, tuple[str, str, str]] = {}

        for traj in trajectories:
            steps = list(traj)
            total_steps += len(steps)
            if not steps:
                continue

            # Backward discounted return-to-go G_t = r_t + gamma * G_{t+1}
            returns = [0.0] * len(steps)
            running = 0.0
            for idx in range(len(steps) - 1, -1, -1):
                running = steps[idx].immediate_reward + self.gamma * running
                returns[idx] = running

            for step, g_t in zip(steps, returns):
                if step.is_noise_or_reverted:
                    continue
                trig = " ".join(step.context_trigger.strip().split())
                act = " ".join(step.action_taken.strip().split())
                ver = " ".join(step.verification_signal.strip().split())
                if not trig or not act:
                    continue
                sig_raw = f"{trig.lower()}=>{act.lower()}"
                rkey = f"NOTE-{hashlib.sha256(sig_raw.encode('utf-8')).hexdigest()[:8]}"
                agg_scores[rkey] = agg_scores.get(rkey, 0.0) + g_t
                agg_counts[rkey] = agg_counts.get(rkey, 0) + 1
                exemplars.setdefault(rkey, (trig, act, ver or "verify exit_code == 0"))

        ranked: list[CausalNotebookRule] = []
        for rkey, total_score in agg_scores.items():
            cnt = agg_counts[rkey]
            mean_score = round(total_score / cnt, 6)
            if mean_score < self.min_causal_score:
                continue
            trig, act, ver = exemplars[rkey]
            ranked.append(
                CausalNotebookRule(
                    rule_key=rkey,
                    when_trigger=trig,
                    do_action=act,
                    verify_check=ver,
                    support_count=cnt,
                    accumulated_causal_score=mean_score,
                )
            )

        ranked.sort(
            key=lambda r: (-r.accumulated_causal_score, -r.support_count, r.rule_key)
        )
        retained = tuple(ranked[: self.max_rules])

        md_lines = ["# Causal Operational Notebook (`NoteTaker`)", ""]
        for r in retained:
            md_lines.append(
                f"- **{r.rule_key}** (`score={r.accumulated_causal_score:.2f}`, `n={r.support_count}`): "
                f"**When** {r.when_trigger} -> **Do** {r.do_action} -> **Verify** {r.verify_check}"
            )

        compaction = (
            round(max(0.0, 1.0 - (len(retained) / total_steps)), 6)
            if total_steps > 0
            else 0.0
        )
        return CompactedNotebookReport(
            input_step_count=total_steps,
            retained_rule_count=len(retained),
            compaction_ratio=compaction,
            rules=retained,
            markdown_notebook="\n".join(md_lines),
        )
