# Copyright 2026 The OpenChoreo Authors
# SPDX-License-Identifier: Apache-2.0

"""Applying an engineer Outcome to memory."""

import uuid
from collections.abc import Collection
from dataclasses import dataclass

from common.memory.embeddings import Embedder, embed_all_or_none
from common.memory.matching import matches, same_remediation
from common.memory.models import (
    REMEDIATION_OUTCOMES,
    Proposal,
    Ref,
    Remediation,
    RemediationResult,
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
    *,
    confirmed_hints: Collection[str] = (),
) -> Signature:
    """Record a Remediation Outcome: add the report to the Signature it matches, or a new one.

    When it matches several, it is added to the best and a merge Proposal is
    raised for the others.

    The report's cause Outcome, if it was given one, comes along: the
    Signature lists it too, so its Cause verdict counts that report. If the
    engineer marked the report's cause wrong with a correction, the
    Remediation goes with the corrected cause instead, as record_cause_outcome
    moves it: it fills in the correction's cause-only Signature when no other
    report backs that one. A new Signature otherwise starts with Cause verdict
    unreviewed; its Remediation result starts unknown. Its symptom and cause
    texts are embedded when an embedder is given; if that fails, the
    Signature is stored without embeddings and is still found by structured
    keys.

    `confirmed_hints` are the Signatures the report's Investigation confirmed
    as Hints; they match as the same cause (see matches). When the report's
    only Signature is its cause-only one and the Remediation matches none, it
    is filled in; when the Remediation joins another Signature, which then
    lists the report's cause Outcome, the cause-only one is withdrawn.
    """
    listed = await store.by_report(ref.report_id)
    corrected = _correction(listed, ref.report_id)
    if corrected is not None and draft.remediation is not None:
        confirmed, corrections = corrected
        refs = _listed_for_correction([ref], correction=True)
        filled = await _fill_in(store, corrections, ref.report_id, draft.remediation, refs)
        if filled is not None:
            return filled
        own_ids = {signature.id for signature in _own(listed, ref.report_id)}
        signature = _with_remediation(corrections[0], draft.remediation, [*refs, confirmed])
        return await _record(store, signature, own_ids)
    signature = await _signature(draft, ref, embedder)
    own = _own(listed, ref.report_id)
    carried = [
        listed
        for signature_of_cause in own
        for listed in signature_of_cause.refs
        if is_cause_outcome_of(listed, ref.report_id)
    ]
    if not carried:
        return await _record(store, signature, confirmed_hints=confirmed_hints)
    signature.refs.append(max(carried, key=lambda listed: listed.at))
    signature.cause_verdict = cause_verdict_of(signature.refs)
    cause_only = [
        candidate
        for candidate in own
        if candidate.remediation is None
        and all(listed.report_id == ref.report_id for listed in candidate.refs)
    ]
    if cause_only and draft.remediation is not None and len(own) == 1:
        if not await matches(store, signature, confirmed_hints=confirmed_hints):
            filled = await _fill_in(store, cause_only, ref.report_id, draft.remediation, [ref])
            if filled is not None:
                return filled
    recorded = await _record(store, signature, confirmed_hints=confirmed_hints)
    for candidate in cause_only:
        if candidate.id != recorded.id:
            await store.withdraw_cause_outcome(candidate.id, ref.report_id)
    return recorded


def _correction(listed: list[Signature], report_id: str) -> tuple[Ref, list[Signature]] | None:
    """The cause_confirmed the engineer gave as the report's right cause, and the Signatures
    listing it; None if the report has no correction."""
    corrections = [
        (signature, ref)
        for signature in listed
        for ref in signature.refs
        if ref.report_id == report_id
        and ref.correction
        and ref.outcome == "cause_confirmed"
        and not ref.withdrawn
    ]
    if not corrections:
        return None
    return corrections[0][1], [signature for signature, _ in corrections]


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
    store: MemoryStore,
    signature: Signature,
    exclude: Collection[str] = (),
    *,
    confirmed_hints: Collection[str] = (),
) -> Signature:
    """Add the report's Refs to the Signature it matches, or record it as a new one."""
    ref = signature.refs[0]
    found = await matches(store, signature, exclude, confirmed_hints)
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
    confirmed_hints: Collection[str] = (),
) -> list[Signature]:
    """Record a cause Outcome on the Signatures with the report's cause.

    The report's Remediation Outcomes go with the cause the engineer holds
    right. With a correction, each is recorded with the corrected cause and
    taken off the report's own Signature; without one, any on an earlier
    correction come back to the report's own cause. A Signature they leave
    that then lists no Remediation Outcome is cause-only from then on: its
    Remediation, and its Remediation result, go with them. A Signature other
    reports applied or dismissed the same Remediation on keeps it, and its
    result. A correction without a Remediation Outcome is cause-only.

    `confirmed_hints` are the Signatures the report's Investigation confirmed
    as Hints: they match the report's own cause, never the correction.
    """
    reported = await _signature(draft, ref, embedder)
    listed = await store.by_report(ref.report_id)
    own = _own(listed, ref.report_id)
    remediations = _report_remediations(listed, ref.report_id)
    returned = []
    if correction is None:
        own_ids = {signature.id for signature in own}
        for moved in remediations:
            if moved.signature.id not in own_ids:
                back = await _back_on_own_cause(store, reported, moved, own, confirmed_hints)
                returned.append(await _move_remediation(store, moved, back))
    recorded = [await store.attach(signature.id, ref) for signature in own]
    recorded += returned
    if not recorded:
        recorded = [await _record(store, reported, confirmed_hints=confirmed_hints)]
    if correction is not None:
        confirmed = ref.model_copy(update={"outcome": "cause_confirmed", "correction": True})
        # Never the report's own cause, however alike: the engineer said it was wrong.
        own_ids = {signature.id for signature in recorded}
        corrected = await _signature(correction, confirmed, embedder)
        for moved in remediations:
            signature = _with_remediation(
                corrected,
                moved.remediation,
                [*_listed_for_correction(moved.refs, correction=True), confirmed],
            )
            to = await _record(store, signature, own_ids)
            recorded.append(await _move_remediation(store, moved, to))
        if not remediations:
            recorded.append(await _record(store, corrected, own_ids))
    kept = list(dict.fromkeys(signature.id for signature in recorded))
    for signature in listed:
        if signature.id not in kept:
            await store.withdraw_cause_outcome(signature.id, ref.report_id)
    return [await store.get(signature_id) for signature_id in kept]


@dataclass(frozen=True)
class _ReportRemediation:
    """A report's Remediation Outcomes on one Signature, that Signature and its Remediation."""

    signature: Signature
    remediation: Remediation
    refs: list[Ref]


def _report_remediations(listed: list[Signature], report_id: str) -> list[_ReportRemediation]:
    """The report's Remediation Outcomes, by the Signature that lists them."""
    return [
        _ReportRemediation(signature, signature.remediation, refs)
        for signature in listed
        if signature.remediation is not None
        and (
            refs := [
                ref
                for ref in signature.refs
                if ref.report_id == report_id
                and ref.outcome in REMEDIATION_OUTCOMES
                and not ref.withdrawn
            ]
        )
    ]


def _listed_for_correction(refs: list[Ref], *, correction: bool) -> list[Ref]:
    """The Refs, listed for the report's correction or for its own cause."""
    return [ref.model_copy(update={"correction": correction}) for ref in refs]


def _with_remediation(
    cause: Signature, remediation: Remediation | None, refs: list[Ref]
) -> Signature:
    """A new Signature of the cause's symptoms and cause, with this Remediation and Refs."""
    return cause.model_copy(
        update={
            "id": uuid.uuid4().hex,
            "remediation": remediation,
            "cause_verdict": cause_verdict_of(refs),
            "remediation_result": "unknown",
            "stale": False,
            "refs": refs,
            "notes": [],
            "created_at": min(ref.at for ref in refs),
            "last_seen_at": max(ref.at for ref in refs),
        }
    )


async def _fill_in(
    store: MemoryStore,
    candidates: list[Signature],
    report_id: str,
    remediation: Remediation,
    refs: list[Ref],
) -> Signature | None:
    """Give the first cause-only candidate that only this report backs the Remediation
    and its Refs; None if there is none."""
    for candidate in candidates:
        if candidate.remediation is None and all(
            listed.report_id == report_id for listed in candidate.refs
        ):

            def fill(cause_only: Signature) -> None:
                cause_only.remediation = remediation
                cause_only.refs = [*refs, *cause_only.refs]
                cause_only.last_seen_at = max(cause_only.last_seen_at, *(ref.at for ref in refs))

            filled = await store.update(candidate.id, fill)
            if filled is not None:
                return filled
    return None


async def _move_remediation(
    store: MemoryStore, moved: _ReportRemediation, to: Signature
) -> Signature:
    """Take the report's Remediation Outcomes off their Signature, now that `to` lists them.

    A Signature left with no Remediation Outcome loses its Remediation, and
    its Remediation result goes to `to` unless `to` has one.
    """
    if to.id == moved.signature.id:
        return to
    result: RemediationResult = "unknown"

    def take(signature: Signature) -> None:
        nonlocal result
        signature.refs = [ref for ref in signature.refs if ref not in moved.refs]
        if not signature.refs:
            signature.refs = [moved.refs[-1].model_copy(update={"withdrawn": True})]
        if not any(
            ref.outcome in REMEDIATION_OUTCOMES and not ref.withdrawn for ref in signature.refs
        ):
            result = signature.remediation_result
            signature.remediation = None
            signature.remediation_result = "unknown"

    await store.update(moved.signature.id, take)
    if result != "unknown" and to.remediation_result == "unknown":
        return await store.set_remediation_result(to.id, result) or to
    return to


async def _back_on_own_cause(
    store: MemoryStore,
    reported: Signature,
    moved: _ReportRemediation,
    own: list[Signature],
    confirmed_hints: Collection[str],
) -> Signature:
    """Where the report's Remediation Outcomes on a correction go on its own cause.

    The report's own Signature with that Remediation; else its cause-only one
    that only this report backs, filled in; else the Signature they match, or
    a new one. `own` is kept current.
    """
    refs = _listed_for_correction(moved.refs, correction=False)
    remediation = moved.remediation
    for index, signature in enumerate(own):
        if signature.remediation is not None and same_remediation(
            signature.remediation, remediation
        ):
            own[index] = await store.attach(signature.id, *refs)
            return own[index]
    filled = await _fill_in(store, own, moved.refs[0].report_id, remediation, refs)
    if filled is not None:
        own[:] = [filled if signature.id == filled.id else signature for signature in own]
        return filled
    signature = _with_remediation(reported, remediation, [*refs, *reported.refs])
    return await _record(store, signature, {moved.signature.id}, confirmed_hints=confirmed_hints)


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
