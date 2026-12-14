# Copyright 2026 The OpenChoreo Authors
# SPDX-License-Identifier: Apache-2.0

"""Searching memory during an Investigation: scope filter, score, minimum, top-k."""

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, Field

from common.memory.embeddings import Embedder, cosine, embed_or_none
from common.memory.models import (
    REMEDIATION_OUTCOMES,
    CauseVerdict,
    MemoryScope,
    Ref,
    Signature,
)
from common.memory.store import MemoryStore

ALERT_RULE_KEY = "alert_rule"  # set only for alert-started reports
ALERTING_COMPONENT_KEY = "alerting_component"

# Least similarity (cosine) for a Signature compared by embedding, symptom or cause; to be tuned.
SEMANTIC_FLOOR = 0.35
# Least cause similarity (cosine) for two Signatures to count as the same cause. Differently
# worded reports of one cause scored 0.78-0.85 with text-embedding-3-small, unrelated ones
# at most 0.59 (6 Signatures, 2026-12-09); to be tuned.
SAME_CAUSE_SIMILARITY = 0.75

HINTS_NOTE = (
    "Hints are past Signatures from this project: hypotheses to check, never evidence. "
    "The same symptoms can have a different Origin. Hints under ruled_out are causes "
    "engineers marked wrong for these symptoms: don't conclude one without new evidence. "
    "A Remediation that didn't work is a negative Hint: don't recommend it again without "
    "saying why it would work now. A Remediation's changes are the values it was applied or "
    "dismissed with, newest first, null where they weren't kept; with several, its result "
    "doesn't say which one worked."
)

# The portal's entity-link tags, which the model also writes into structured fields and tool
# arguments. Origins and the alerting component are stored without them.
_ENTITY_TAG = re.compile(r"^<(?:comp|proj|env|ns|resource):([^<>]+)>$")

_RESULT_LABELS = {"unknown": "result unknown", "worked": "worked", "didnt_work": "didn't work"}


@dataclass(frozen=True)
class SymptomWeights:
    """Starting weights; to be tuned on real data."""

    origin: float = 0.10
    alerting_component: float = 0.05
    same_alert: float = 0.05
    cause_correct: float = 0.05
    remediation_worked: float = 0.05


@dataclass(frozen=True)
class CauseWeights:
    """Starting weights; to be tuned on real data."""

    origin: float = 0.10


def entity_name(value: str) -> str:
    """`orders-api` from `<comp:orders-api>`; an untagged name as it is."""
    match = _ENTITY_TAG.match(value.strip())
    return match.group(1) if match else value


EntityName = Annotated[str, AfterValidator(entity_name)]


class SymptomQuery(BaseModel):
    symptoms: str = ""
    component: EntityName | None = None
    alert: str | None = None  # alert rule name


class CauseQuery(BaseModel):
    cause: str = ""
    origin: EntityName | None = None  # component or Resource suspected to hold the cause


class HitChange(BaseModel):
    """A change a Remediation was applied or dismissed with, its values included."""

    change: dict[str, Any] | None  # None: Outcomes recorded without their change
    last_at: datetime  # the last report's Outcome with this change


class HitRemediation(BaseModel):
    action: str
    decision: Literal["applied", "dismissed"]
    result: Literal["result unknown", "worked", "didn't work"]
    # Newest first, each different change once. Left out when no report kept one: Outcomes
    # recorded before Refs had a change, or an action that changes no resource.
    changes: list[HitChange] = Field(default_factory=list, exclude_if=lambda changes: not changes)


class SearchHit(BaseModel):
    """A Hint: a hypothesis to check, never evidence."""

    signature_ids: list[str]
    score: float
    cause_verdict: CauseVerdict
    reports: dict[Literal["alert", "manual"], int]  # how many reports, by how they started
    last_seen_at: datetime
    symptoms: str
    root_cause: str
    origins: list[str]
    remediations: list[HitRemediation]
    # How many reports confirmed the cause and how many marked it wrong (both when disputed).
    cause_outcomes: dict[Literal["confirmed", "marked_wrong"], int]
    report_ids: list[str]
    evidence: list[str]  # what proved the cause: the best Signature's body["evidence"]


class SearchResult(BaseModel):
    """Candidates, and apart from them the causes engineers marked wrong."""

    hints: list[SearchHit]  # best first; a disputed cause is still a candidate
    ruled_out: list[SearchHit]  # Cause verdict incorrect: negative Hints, never candidates


def hints_view(result: SearchResult) -> dict[str, Any]:
    """A search result as an agent or reader sees it, with the note that its hits are Hints."""
    return {"note": HINTS_NOTE, **result.model_dump(mode="json")}


async def search_by_symptoms(
    store: MemoryStore,
    scope: MemoryScope,
    kind: str,
    query: SymptomQuery,
    top_k: int = 3,
    weights: SymptomWeights = SymptomWeights(),
    embedder: Embedder | None = None,
) -> SearchResult:
    """Signatures in one project whose symptoms resemble the query, best first.

    The query's symptom text is embedded when an embedder is given; if that fails,
    or there is no text, the search falls back to structured ranking.
    """
    query_vector = await embed_or_none(embedder, query.symptoms)
    candidates = await store.symptom_similarities(
        scope, kind, query_vector, embedder.model if query_vector is not None else None
    )
    return rank_by_symptoms(candidates, query, top_k=top_k, weights=weights)


def rank_by_symptoms(
    candidates: list[tuple[Signature, float | None]],
    query: SymptomQuery,
    *,
    top_k: int,
    weights: SymptomWeights = SymptomWeights(),
    semantic_floor: float = SEMANTIC_FLOOR,
) -> SearchResult:
    """Rank Signatures given with their raw symptom similarities; shared by every store.

    A Signature with a similarity scores it plus the boosts, and is returned only
    at or above the semantic floor. One without (no embedding, or another model)
    scores the boosts alone, and is returned only when at least one query key
    matches it (Origin, alerting component or same alert): a correct cause or a
    Remediation that worked adds to a score but never qualifies a hit on its own.
    Ties go to the newest. Signatures whose cause was marked wrong are ranked
    apart, as ruled out; k applies to each list.
    """
    scored = [
        (score, signature)
        for signature, similarity in candidates
        if (score := _symptom_score(signature, similarity, query, weights, semantic_floor))
        is not None
    ]
    hints, ruled_out = _split(scored)
    return SearchResult(
        hints=[_hit([member]) for member in hints[:top_k]],
        ruled_out=[_hit([member]) for member in ruled_out[:top_k]],
    )


def _split(
    scored: list[tuple[float, Signature]],
) -> tuple[list[tuple[float, Signature]], list[tuple[float, Signature]]]:
    """Candidates and ruled-out Signatures, each best first, ties to the newest."""
    scored = sorted(scored, key=lambda pair: (pair[0], pair[1].last_seen_at), reverse=True)
    return (
        [pair for pair in scored if pair[1].cause_verdict != "incorrect"],
        [pair for pair in scored if pair[1].cause_verdict == "incorrect"],
    )


def _symptom_score(
    signature: Signature,
    similarity: float | None,
    query: SymptomQuery,
    weights: SymptomWeights,
    semantic_floor: float,
) -> float | None:
    key_score = 0.0
    if query.component and query.component in signature.origins:
        key_score += weights.origin
    if query.component and query.component == signature.keys.get(ALERTING_COMPONENT_KEY):
        key_score += weights.alerting_component
    if query.alert and query.alert == signature.keys.get(ALERT_RULE_KEY):
        key_score += weights.same_alert

    if similarity is not None:
        if similarity < semantic_floor:
            return None
        score = similarity + key_score
    elif key_score == 0.0:
        return None
    else:
        score = key_score

    if signature.cause_verdict == "correct":
        score += weights.cause_correct
    if signature.remediation_result == "worked":
        score += weights.remediation_worked
    return score


def _hit(members: list[tuple[float, Signature]]) -> SearchHit:
    """One hit for Signatures with the same cause, best first.

    The best gives the score, Cause verdict and texts; the hit lists every
    Signature's Remediation, and each report once.
    """
    score, best = members[0]
    signatures = [signature for _, signature in members]
    refs = list({ref.report_id: ref for s in signatures for ref in s.refs}.values())
    cause_refs = {(ref.report_id, ref.outcome) for s in signatures for ref in s.refs}
    return SearchHit(
        signature_ids=[s.id for s in signatures],
        score=round(score, 4),
        cause_verdict=best.cause_verdict,
        reports={
            "alert": sum(ref.source == "alert" for ref in refs),
            "manual": sum(ref.source == "manual" for ref in refs),
        },
        last_seen_at=max(s.last_seen_at for s in signatures),
        symptoms=best.symptom_text,
        root_cause=best.cause_text,
        origins=list(dict.fromkeys(origin for s in signatures for origin in s.origins)),
        remediations=[
            HitRemediation(
                action=s.remediation.action,
                decision=s.remediation.decision,
                result=_RESULT_LABELS[s.remediation_result],
                changes=_changes(s.refs),
            )
            for s in signatures
            if s.remediation
        ],
        cause_outcomes={
            "confirmed": sum(outcome == "cause_confirmed" for _, outcome in cause_refs),
            "marked_wrong": sum(outcome == "cause_marked_wrong" for _, outcome in cause_refs),
        },
        report_ids=[ref.report_id for ref in refs],
        evidence=list(best.body.get("evidence", [])),
    )


def _changes(refs: list[Ref]) -> list[HitChange]:
    """Each different change among the Remediation Outcomes, with its last time, newest first.

    Outcomes recorded without their change are one entry of their own beside those with one:
    the Remediation result may be about them. Empty when none has a change.
    """
    changes: list[HitChange] = []
    for ref in sorted(refs, key=lambda ref: ref.at, reverse=True):
        if (
            ref.outcome in REMEDIATION_OUTCOMES
            and not ref.withdrawn
            and all(ref.change != listed.change for listed in changes)
        ):
            changes.append(HitChange(change=ref.change, last_at=ref.at))
    return changes if any(listed.change is not None for listed in changes) else []


async def search_by_cause(
    store: MemoryStore,
    scope: MemoryScope,
    kind: str,
    query: CauseQuery,
    top_k: int = 3,
    weights: CauseWeights = CauseWeights(),
    embedder: Embedder | None = None,
) -> SearchResult:
    """Signatures in one project whose root cause resembles the query, best first.

    The query's cause text is embedded when an embedder is given; if that fails,
    or there is no text, the search falls back to the Origin boost.
    """
    query_vector = await embed_or_none(embedder, query.cause)
    candidates = await store.cause_similarities(
        scope, kind, query_vector, embedder.model if query_vector is not None else None
    )
    return rank_by_cause(candidates, query, top_k=top_k, weights=weights)


def rank_by_cause(
    candidates: list[tuple[Signature, float | None]],
    query: CauseQuery,
    *,
    top_k: int,
    weights: CauseWeights = CauseWeights(),
    semantic_floor: float = SEMANTIC_FLOOR,
) -> SearchResult:
    """Rank Signatures given with their raw cause similarities; shared by every store.

    As rank_by_symptoms, with the Origin boost as the only key. Signatures with
    the same cause (see same_cause) are one hit, scored as its best Signature,
    listing each one's Remediation; k counts hits. Signatures whose cause was
    marked wrong are grouped and ranked apart, as ruled out.
    """
    scored = [
        (score, signature)
        for signature, similarity in candidates
        if (score := _cause_score(signature, similarity, query, weights, semantic_floor))
        is not None
    ]
    hints, ruled_out = _split(scored)
    return SearchResult(
        hints=[_hit(group) for group in _by_cause(hints)[:top_k]],
        ruled_out=[_hit(group) for group in _by_cause(ruled_out)[:top_k]],
    )


def _by_cause(scored: list[tuple[float, Signature]]) -> list[list[tuple[float, Signature]]]:
    """Ranked Signatures grouped by cause (see same_cause), in rank order."""
    groups: list[list[tuple[float, Signature]]] = []
    for member in scored:
        group = next((g for g in groups if same_cause(g[0][1], member[1])), None)
        if group is None:
            groups.append([member])
        else:
            group.append(member)
    return groups


def same_cause(a: Signature, b: Signature) -> bool:
    """Cause embeddings of one model at least SAME_CAUSE_SIMILARITY alike; without them,
    the same cause text, ignoring case and spacing."""
    if a.embedding_model is not None and a.embedding_model == b.embedding_model:
        similarity = cosine(a.cause_embedding, b.cause_embedding)
        if similarity is not None:
            return similarity >= SAME_CAUSE_SIMILARITY
    return normalized(a.cause_text) == normalized(b.cause_text)


def normalized(text: str) -> str:
    return " ".join(text.split()).casefold()


def _cause_score(
    signature: Signature,
    similarity: float | None,
    query: CauseQuery,
    weights: CauseWeights,
    semantic_floor: float,
) -> float | None:
    key_score = weights.origin if query.origin and query.origin in signature.origins else 0.0
    if similarity is not None:
        return None if similarity < semantic_floor else similarity + key_score
    return key_score or None
