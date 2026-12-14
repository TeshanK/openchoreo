# Copyright 2026 The OpenChoreo Authors
# SPDX-License-Identifier: Apache-2.0

"""Incident memory: Signatures recorded from engineer Outcomes, searched during Investigations.

Needs the optional `memory` extra (`common[memory]`).
"""

from common.memory.edits import MemoryEditor, RemediationResultRefused
from common.memory.embeddings import Embedder
from common.memory.middleware import MemoryMiddleware
from common.memory.models import (
    CauseVerdict,
    MemoryScope,
    Note,
    Proposal,
    Ref,
    Remediation,
    SettableRemediationResult,
    Signature,
    SignatureDraft,
)
from common.memory.proposals import ProposalRefused, propose_stale
from common.memory.reads import (
    Authorize,
    KindPermissions,
    MemoryAccessDenied,
    MemoryReader,
    signature_view,
    signatures_view,
)
from common.memory.recording import record_cause_outcome, record_outcome
from common.memory.retrieval import (
    CauseQuery,
    CauseWeights,
    HitChange,
    HitRemediation,
    SearchHit,
    SearchResult,
    SymptomQuery,
    SymptomWeights,
    hints_view,
    rank_by_cause,
    rank_by_symptoms,
    search_by_cause,
    search_by_symptoms,
)
from common.memory.store import MemoryStore

__all__ = [
    "Authorize",
    "CauseQuery",
    "CauseVerdict",
    "CauseWeights",
    "Embedder",
    "HitChange",
    "HitRemediation",
    "KindPermissions",
    "MemoryAccessDenied",
    "MemoryEditor",
    "MemoryMiddleware",
    "MemoryReader",
    "MemoryScope",
    "MemoryStore",
    "Note",
    "Proposal",
    "ProposalRefused",
    "Ref",
    "Remediation",
    "RemediationResultRefused",
    "SearchHit",
    "SearchResult",
    "SettableRemediationResult",
    "Signature",
    "SignatureDraft",
    "SymptomQuery",
    "SymptomWeights",
    "hints_view",
    "propose_stale",
    "rank_by_cause",
    "rank_by_symptoms",
    "record_cause_outcome",
    "record_outcome",
    "search_by_cause",
    "search_by_symptoms",
    "signature_view",
    "signatures_view",
]
