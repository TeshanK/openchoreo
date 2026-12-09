# Copyright 2026 The OpenChoreo Authors
# SPDX-License-Identifier: Apache-2.0

"""Searching memory during an Investigation: scope filter, score, minimum, top-k."""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from pydantic import BaseModel

from common.memory.models import CauseVerdict, MemoryScope, Signature
from common.memory.store import MemoryStore

ALERT_RULE_KEY = "alert_rule"  # set only for alert-started reports
ALERTING_COMPONENT_KEY = "alerting_component"

_RESULT_LABELS = {"unknown": "result unknown", "worked": "worked", "didnt_work": "didn't work"}


@dataclass(frozen=True)
class SymptomWeights:
    """Starting weights; to be tuned on real data."""

    origin: float = 0.10
    alerting_component: float = 0.05
    same_alert: float = 0.05
    cause_correct: float = 0.05
    remediation_worked: float = 0.05


class SymptomQuery(BaseModel):
    symptoms: str = ""
    component: str | None = None
    alert: str | None = None  # alert rule name


class HitRemediation(BaseModel):
    action: str
    decision: Literal["applied", "dismissed"]
    result: Literal["result unknown", "worked", "didn't work"]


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
    report_ids: list[str]


async def search_by_symptoms(
    store: MemoryStore,
    scope: MemoryScope,
    kind: str,
    query: SymptomQuery,
    top_k: int = 3,
    weights: SymptomWeights = SymptomWeights(),
) -> list[SearchHit]:
    """Signatures in one project whose symptoms resemble the query, best first.

    Ranked by structured boosts only. A Signature is returned only when at least
    one query key matches it (Origin, alerting component or same alert); a correct
    cause or a Remediation that worked adds to the score but never qualifies a hit
    on its own. Ties go to the newest.
    """
    scored = [
        (score, signature)
        for signature in await store.candidates(scope, kind)
        if (score := _symptom_score(signature, query, weights)) is not None
    ]
    scored.sort(key=lambda pair: (pair[0], pair[1].last_seen_at), reverse=True)
    return [_hit(signature, score) for score, signature in scored[:top_k]]


def _symptom_score(
    signature: Signature, query: SymptomQuery, weights: SymptomWeights
) -> float | None:
    key_score = 0.0
    if query.component and query.component in signature.origins:
        key_score += weights.origin
    if query.component and query.component == signature.keys.get(ALERTING_COMPONENT_KEY):
        key_score += weights.alerting_component
    if query.alert and query.alert == signature.keys.get(ALERT_RULE_KEY):
        key_score += weights.same_alert
    if key_score == 0.0:
        return None

    score = key_score
    if signature.cause_verdict == "correct":
        score += weights.cause_correct
    if signature.remediation_result == "worked":
        score += weights.remediation_worked
    return score


def _hit(signature: Signature, score: float) -> SearchHit:
    return SearchHit(
        signature_ids=[signature.id],
        score=round(score, 4),
        cause_verdict=signature.cause_verdict,
        reports={
            "alert": sum(ref.source == "alert" for ref in signature.refs),
            "manual": sum(ref.source == "manual" for ref in signature.refs),
        },
        last_seen_at=signature.last_seen_at,
        symptoms=signature.symptom_text,
        root_cause=signature.cause_text,
        origins=signature.origins,
        remediations=(
            [
                HitRemediation(
                    action=signature.remediation.action,
                    decision=signature.remediation.decision,
                    result=_RESULT_LABELS[signature.remediation_result],
                )
            ]
            if signature.remediation
            else []
        ),
        report_ids=[ref.report_id for ref in signature.refs],
    )
