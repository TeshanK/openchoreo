# Copyright 2026 The OpenChoreo Authors
# SPDX-License-Identifier: Apache-2.0

"""Which existing Signatures an Outcome's draft is the same symptom, cause and Remediation as."""

from collections.abc import Collection
from datetime import datetime

from common.memory.embeddings import cosine
from common.memory.models import MemoryScope, Remediation, Signature
from common.memory.retrieval import ALERT_RULE_KEY, SEMANTIC_FLOOR, normalized, same_cause
from common.memory.store import MemoryStore


async def matches(
    store: MemoryStore,
    draft: Signature,
    exclude: Collection[str] = (),
    confirmed_hints: Collection[str] = (),
) -> list[Signature]:
    """Signatures in the draft's project the draft matches, best first, none of `exclude`.

    `draft` is the Signature the Outcome would record, with its embeddings. The
    same cause is decided as search_by_cause groups causes (see same_cause).
    `confirmed_hints` are the Signatures the report's Investigation confirmed
    as Hints: the agent judged that their cause holds here, so each has the
    same symptoms and cause as the draft however its cause is worded, and
    they come first. A cause engineers confirmed and one they marked wrong are
    never the same cause, however alike. A Signature whose cause engineers
    marked wrong matches an unreviewed draft only when no other Signature
    does: a cause alike to it and to one not marked wrong, such as the
    correction engineers gave for it, goes with the latter.
    """
    scope = MemoryScope(namespace=draft.namespace, project=draft.project)
    candidates = await store.candidates(scope, draft.kind, include_stale=True)
    found = [
        candidate
        for candidate in candidates
        if candidate.id not in exclude
        and set(draft.origins) & set(candidate.origins)
        and not _opposite_verdicts(draft, candidate)
        and same_remediation(draft.remediation, candidate.remediation)
        and (
            candidate.id in confirmed_hints
            or (_same_symptoms(draft, candidate) and same_cause(draft, candidate))
        )
    ]
    not_marked_wrong = [candidate for candidate in found if candidate.cause_verdict != "incorrect"]
    return sorted(
        not_marked_wrong or found,
        key=lambda candidate: (candidate.id in confirmed_hints, _closeness(draft, candidate)),
        reverse=True,
    )


def _opposite_verdicts(a: Signature, b: Signature) -> bool:
    """One's cause confirmed and the other's marked wrong."""
    return {a.cause_verdict, b.cause_verdict} == {"correct", "incorrect"}


def _closeness(draft: Signature, candidate: Signature) -> tuple[float, float, datetime]:
    """Most alike cause, then symptoms, then the newest."""
    cause = _similarity(draft, candidate, draft.cause_embedding, candidate.cause_embedding)
    symptoms = _similarity(draft, candidate, draft.symptom_embedding, candidate.symptom_embedding)
    return (
        -1.0 if cause is None else cause,
        -1.0 if symptoms is None else symptoms,
        candidate.last_seen_at,
    )


def same_remediation(a: Remediation | None, b: Remediation | None) -> bool:
    """The same decision on the same target, or both without a Remediation.

    Applied and dismissed stay apart, so a Signature's decision, and the
    Remediation result set on it later, hold for every report it lists. An
    action that changes no resource has no target: it needs the same action
    text, ignoring case and spacing.
    """
    if a is None or b is None:
        return a is b
    if a.decision != b.decision or a.target != b.target:
        return False
    return bool(a.target) or normalized(a.action) == normalized(b.action)


def _same_symptoms(a: Signature, b: Signature) -> bool:
    """The same alert rule, or symptom similarity at least SEMANTIC_FLOOR.

    Without comparable embeddings, the same symptom text ignoring case and
    spacing; two empty texts are not the same symptoms.
    """
    rule = a.keys.get(ALERT_RULE_KEY)
    if rule is not None and rule == b.keys.get(ALERT_RULE_KEY):
        return True
    similarity = _similarity(a, b, a.symptom_embedding, b.symptom_embedding)
    if similarity is not None:
        return similarity >= SEMANTIC_FLOOR
    text = normalized(a.symptom_text)
    return bool(text) and text == normalized(b.symptom_text)


def _similarity(
    a: Signature, b: Signature, left: list[float] | None, right: list[float] | None
) -> float | None:
    if a.embedding_model is None or a.embedding_model != b.embedding_model:
        return None
    return cosine(left, right)
