# Copyright 2026 The OpenChoreo Authors
# SPDX-License-Identifier: Apache-2.0

"""Incident memory: Signatures recorded from engineer Outcomes, searched during Investigations.

Needs the optional `memory` extra (`common[memory]`).
"""

from common.memory.embeddings import Embedder
from common.memory.middleware import MemoryMiddleware
from common.memory.models import (
    MemoryScope,
    Note,
    Ref,
    Remediation,
    Signature,
    SignatureDraft,
)
from common.memory.recording import record_outcome
from common.memory.retrieval import (
    HitRemediation,
    SearchHit,
    SymptomQuery,
    SymptomWeights,
    rank_by_symptoms,
    search_by_symptoms,
)
from common.memory.store import MemoryStore

__all__ = [
    "Embedder",
    "HitRemediation",
    "MemoryMiddleware",
    "MemoryScope",
    "MemoryStore",
    "Note",
    "Ref",
    "Remediation",
    "SearchHit",
    "Signature",
    "SignatureDraft",
    "SymptomQuery",
    "SymptomWeights",
    "rank_by_symptoms",
    "record_outcome",
    "search_by_symptoms",
]
