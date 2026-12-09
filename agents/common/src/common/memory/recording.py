# Copyright 2026 The OpenChoreo Authors
# SPDX-License-Identifier: Apache-2.0

"""Applying an engineer Outcome to memory."""

import uuid

from common.memory.embeddings import Embedder, embed_all_or_none
from common.memory.models import Ref, Signature, SignatureDraft
from common.memory.store import MemoryStore


async def record_outcome(
    store: MemoryStore, draft: SignatureDraft, ref: Ref, embedder: Embedder | None = None
) -> Signature:
    """Record a Remediation Outcome as a new Signature.

    No matching yet: every Outcome starts its own Signature, with Cause verdict
    unreviewed and Remediation result unknown. Its symptom and cause texts are
    embedded when an embedder is given; if that fails, the Signature is stored
    without embeddings and is still found by structured keys.
    """
    symptom_embedding, cause_embedding = await embed_all_or_none(
        embedder, [draft.symptom_text, draft.cause_text]
    )
    embedded = symptom_embedding is not None or cause_embedding is not None
    signature = Signature(
        **draft.model_dump(),
        id=uuid.uuid4().hex,
        symptom_embedding=symptom_embedding,
        cause_embedding=cause_embedding,
        embedding_model=embedder.model if embedded else None,
        refs=[ref],
        created_at=ref.at,
        last_seen_at=ref.at,
    )
    await store.add(signature)
    return signature
