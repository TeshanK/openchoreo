# Copyright 2026 The OpenChoreo Authors
# SPDX-License-Identifier: Apache-2.0

"""Applying an engineer Outcome to memory."""

import uuid
from collections.abc import Collection

from common.memory.embeddings import Embedder, embed_all_or_none
from common.memory.matching import matches
from common.memory.models import (
    Proposal,
    Ref,
    Signature,
    SignatureDraft,
    cause_verdict_of,
    is_cause_outcome_of,
)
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

    The report's cause Outcome, if it was given one, comes along: the
    Signature lists it too, so its Cause verdict counts that report. A new
    Signature otherwise starts with Cause verdict unreviewed; its Remediation
    result starts unknown. Its symptom and cause texts are embedded when an
    embedder is given; if that fails, the Signature is stored without
    embeddings and is still found by structured keys.
    """
    signature = await _signature(draft, ref, embedder)
    carried = [
        listed
        for own in _own(await store.by_report(ref.report_id), ref.report_id)
        for listed in own.refs
        if is_cause_outcome_of(listed, ref.report_id)
    ]
    if carried:
        signature.refs.append(max(carried, key=lambda listed: listed.at))
        signature.cause_verdict = cause_verdict_of(signature.refs)
    return await _record(store, signature)


def _own(listed: list[Signature], report_id: str) -> list[Signature]:
    """The Signatures of the report's own cause: those listing it other than for a correction."""
    return [
        signature
        for signature in listed
        if any(
            ref.report_id == report_id and not ref.correction and not ref.withdrawn
            for ref in signature.refs
        )
    ]


async def _record(
    store: MemoryStore, signature: Signature, exclude: Collection[str] = ()
) -> Signature:
    """Add the report's Refs to the Signature it matches, or record it as a new one."""
    ref = signature.refs[0]
    found = await matches(store, signature, exclude)
    if not found:
        await store.add(signature)
        return signature
    best, *others = found
    attached = await store.attach(best.id, *signature.refs)
    if others:
        await store.raise_proposal(
            Proposal(
                id=uuid.uuid4().hex,
                namespace=signature.namespace,
                project=signature.project,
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


async def record_cause_outcome(
    store: MemoryStore,
    draft: SignatureDraft,
    ref: Ref,
    embedder: Embedder | None = None,
    *,
    correction: SignatureDraft | None = None,
) -> list[Signature]:
    """Record a cause Outcome on the Signatures with the report's cause."""
    reported = await _signature(draft, ref, embedder)
    listed = await store.by_report(ref.report_id)
    own = _own(listed, ref.report_id)
    if own:
        recorded = [await store.attach(signature.id, ref) for signature in own]
    else:
        recorded = [await _record(store, reported)]
    if correction is not None:
        confirmed = ref.model_copy(update={"outcome": "cause_confirmed", "correction": True})
        # Never the report's own cause, however alike: the engineer said it was wrong.
        own_ids = {signature.id for signature in recorded}
        recorded.append(
            await _record(store, await _signature(correction, confirmed, embedder), own_ids)
        )
    kept = {signature.id for signature in recorded}
    for signature in listed:
        if signature.id not in kept:
            await store.withdraw_cause_outcome(signature.id, ref.report_id)
    return recorded


async def _signature(draft: SignatureDraft, ref: Ref, embedder: Embedder | None) -> Signature:
    """The Signature the Outcome would record, with its texts embedded when possible."""
    symptom_embedding, cause_embedding = await embed_all_or_none(
        embedder, [draft.symptom_text, draft.cause_text]
    )
    embedded = symptom_embedding is not None or cause_embedding is not None
    return Signature(
        **draft.model_dump(),
        id=uuid.uuid4().hex,
        symptom_embedding=symptom_embedding,
        cause_embedding=cause_embedding,
        embedding_model=embedder.model if embedded else None,
        cause_verdict=cause_verdict_of([ref]),
        refs=[ref],
        created_at=ref.at,
        last_seen_at=ref.at,
    )
