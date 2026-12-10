# Copyright 2026 The OpenChoreo Authors
# SPDX-License-Identifier: Apache-2.0

"""Applying an engineer Outcome to memory."""

import uuid

from common.memory.embeddings import Embedder, embed_all_or_none
from common.memory.matching import matches
from common.memory.models import Proposal, Ref, Signature, SignatureDraft
from common.memory.store import MemoryStore


async def record_outcome(
    store: MemoryStore,
    draft: SignatureDraft,
    ref: Ref,
    embedder: Embedder | None = None,
) -> Signature:
    """Record a Remediation Outcome: add the report to the Signature it matches, or a new one.

    When it matches several, it is added to the best and a merge Proposal is
    raised for the others.

    A new Signature starts with Cause verdict unreviewed and Remediation result
    unknown. Its symptom and cause texts are embedded when an embedder is given;
    if that fails, the Signature is stored without embeddings and is still found
    by structured keys.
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
    found = await matches(store, signature)
    if not found:
        await store.add(signature)
        return signature
    best, *others = found
    attached = await store.attach(best.id, ref)
    if others:
        await store.raise_proposal(
            Proposal(
                id=uuid.uuid4().hex,
                namespace=draft.namespace,
                project=draft.project,
                action="merge",
                signature_ids=[best.id, *(other.id for other in others)],
                reason=(
                    f"Report {ref.report_id} matched {len(found)} Signatures: "
                    "the same symptoms, root cause and Remediation."
                ),
                raised_by_report=ref.report_id,
                created_at=ref.at,
            )
        )
    return attached
