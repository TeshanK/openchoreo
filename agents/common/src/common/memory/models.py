# Copyright 2026 The OpenChoreo Authors
# SPDX-License-Identifier: Apache-2.0

"""Incident memory model: Signatures recorded from engineer Outcomes (ADR 0002)."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

# disputed: the Signature's reports disagree, some confirming its cause, some marking it wrong.
CauseVerdict = Literal["unreviewed", "correct", "incorrect", "disputed"]
RemediationResult = Literal["unknown", "worked", "didnt_work"]
# What an engineer can set a Remediation result to, once the Remediation has had time to work.
SettableRemediationResult = Literal["worked", "didnt_work"]
OutcomeKind = Literal[
    "remediation_applied", "remediation_dismissed", "cause_confirmed", "cause_marked_wrong"
]
CAUSE_OUTCOMES = ("cause_confirmed", "cause_marked_wrong")
REMEDIATION_OUTCOMES = ("remediation_applied", "remediation_dismissed")
ProposalAction = Literal["merge", "stale"]
ProposalStatus = Literal["pending", "approved", "declined"]


class MemoryScope(BaseModel):
    """Project scope: every read, search and change covers exactly one project."""

    namespace: str = Field(min_length=1)
    project: str = Field(min_length=1)


class Remediation(BaseModel):
    action: str  # what was done, in words
    target: dict[str, str]  # structured match key, e.g. target kind + name + changed fields
    decision: Literal["applied", "dismissed"]


class Ref(BaseModel):
    """An alert and RCA report a Signature came from, and the Outcome given on it."""

    source: Literal["alert", "manual"]
    alert_id: str | None  # None for a manual RCA
    report_id: str
    outcome: OutcomeKind
    by: str
    at: datetime
    # What the report's Remediation changes, with its values, in the recording agent's own form.
    # None for a cause Outcome, an action that changes no resource, and Refs from before this
    # field. Kept here, not on the Remediation: other values for the same fields are still the
    # same Remediation, so each report has its own.
    change: dict[str, Any] | None = None
    # Listed on the cause the engineer gave as the right one when marking the report's wrong:
    # its cause_confirmed, and the report's Remediation Outcomes, which go with the right cause.
    correction: bool = False
    # A cause Outcome the report's later one took back, kept only when it was the last report
    # the Signature listed. It counts for no Cause verdict, and such a Signature is no Hint.
    withdrawn: bool = False


class Note(BaseModel):
    author: str
    at: datetime
    text: str


class SignatureDraft(BaseModel):
    """What an agent's converter makes of an RCA report, before it is recorded."""

    agent: str
    kind: str
    namespace: str
    project: str
    origins: list[str]
    # Structured symptom keys: alert_rule (alert-started reports only), alerting_component.
    keys: dict[str, str]
    symptom_text: str
    cause_text: str
    remediation: Remediation | None = None
    # Kind-specific payload. A list of strings under "evidence" (what proved the cause)
    # is returned with each search hit.
    body: dict[str, Any] = Field(default_factory=dict)


class Signature(SignatureDraft):
    """One distinct symptom + root cause + Remediation (or none)."""

    id: str
    symptom_embedding: list[float] | None = None
    cause_embedding: list[float] | None = None
    embedding_model: str | None = None
    cause_verdict: CauseVerdict = "unreviewed"
    remediation_result: RemediationResult = "unknown"
    stale: bool = False
    refs: list[Ref]
    notes: list[Note] = Field(default_factory=list)
    created_at: datetime
    last_seen_at: datetime


class Proposal(BaseModel):
    """A change to memory an agent suggests; an engineer approves or declines it."""

    id: str
    namespace: str
    project: str
    action: ProposalAction
    signature_ids: list[str]  # merge: [keep, *absorb]; stale: [target]
    reason: str
    raised_by_report: str | None
    status: ProposalStatus = "pending"
    created_at: datetime
    decided_by: str | None = None
    decided_at: datetime | None = None


def is_cause_outcome_of(ref: Ref, report_id: str) -> bool:
    return ref.report_id == report_id and ref.outcome in CAUSE_OUTCOMES


def lists_report(signature: Signature) -> bool:
    """Whether any report still backs the Signature: one not withdrawn."""
    return any(not ref.withdrawn for ref in signature.refs)


def cause_verdict_of(refs: list[Ref]) -> CauseVerdict:
    """A Signature's Cause verdict, from the cause Outcomes on its reports, withdrawn ones aside."""
    current = [ref for ref in refs if not ref.withdrawn]
    confirmed = any(ref.outcome == "cause_confirmed" for ref in current)
    marked_wrong = any(ref.outcome == "cause_marked_wrong" for ref in current)
    if confirmed and marked_wrong:
        return "disputed"
    if confirmed:
        return "correct"
    if marked_wrong:
        return "incorrect"
    return "unreviewed"
