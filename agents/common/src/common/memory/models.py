# Copyright 2026 The OpenChoreo Authors
# SPDX-License-Identifier: Apache-2.0

"""Incident memory model: Signatures recorded from engineer Outcomes (ADR 0002)."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

CauseVerdict = Literal["unreviewed", "correct", "incorrect"]
RemediationResult = Literal["unknown", "worked", "didnt_work"]
OutcomeKind = Literal[
    "remediation_applied", "remediation_dismissed", "cause_confirmed", "cause_marked_wrong"
]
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
