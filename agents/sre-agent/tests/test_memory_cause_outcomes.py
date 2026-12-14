# Copyright 2026 The OpenChoreo Authors
# SPDX-License-Identifier: Apache-2.0

"""Recording a cause Outcome: an engineer confirms a report's root cause or marks it wrong."""

from datetime import UTC, datetime, timedelta

import pytest

from common.memory import (
    MemoryScope,
    Ref,
    Remediation,
    SignatureDraft,
    record_cause_outcome,
    record_outcome,
    search_by_cause,
    search_by_symptoms,
)
from common.memory.retrieval import CauseQuery, SymptomQuery
from tests.factories import FakeEmbedder

AT = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)


def _draft(**overrides) -> SignatureDraft:
    defaults = {
        "agent": "sre-agent",
        "kind": "incident",
        "namespace": "ns",
        "project": "shop",
        "origins": ["orders-db"],
        "keys": {"alert_rule": "High error rate", "alerting_component": "orders-api"},
        "symptom_text": "500s from orders-api",
        "cause_text": "orders-db connection limit reached (Origin: orders-db)",
    }
    defaults.update(overrides)
    return SignatureDraft(**defaults)


RAISE_CONNECTIONS = Remediation(
    action="Raise max_connections",
    target={"target_kind": "ResourceReleaseBinding", "name": "orders-db-dev"},
    decision="applied",
)


def _ref(report_id: str = "report-1", outcome: str = "cause_confirmed", **overrides) -> Ref:
    defaults = {
        "source": "alert",
        "alert_id": f"alert-{report_id}",
        "report_id": report_id,
        "outcome": outcome,
        "by": "alice",
        "at": AT,
    }
    defaults.update(overrides)
    return Ref(**defaults)


@pytest.fixture
def store(memory_store):
    return memory_store


async def _applied(store, report_id: str = "report-1", **overrides):
    """The report's Remediation Outcome: a Signature with the report's cause and a Remediation."""
    return await record_outcome(
        store,
        _draft(remediation=RAISE_CONNECTIONS, **overrides),
        _ref(report_id, "remediation_applied"),
    )


async def test_confirming_a_cause_sets_its_signatures_verdict_correct(store):
    applied = await _applied(store)

    [confirmed] = await record_cause_outcome(store, _draft(), _ref())

    assert confirmed.id == applied.id
    assert confirmed.cause_verdict == "correct"
    assert (await store.get(applied.id)).cause_verdict == "correct"


async def test_marking_a_cause_wrong_sets_its_signatures_verdict_incorrect(store):
    applied = await _applied(store)

    [marked] = await record_cause_outcome(store, _draft(), _ref(outcome="cause_marked_wrong"))

    assert marked.id == applied.id
    assert (await store.get(applied.id)).cause_verdict == "incorrect"


async def test_a_report_without_signatures_records_its_cause_without_a_remediation(store):
    [recorded] = await record_cause_outcome(store, _draft(), _ref())

    stored = await store.get(recorded.id)
    assert stored.remediation is None
    assert stored.cause_verdict == "correct"
    assert stored.remediation_result == "unknown"
    assert stored.refs == [_ref()]


async def test_reports_that_disagree_on_a_signatures_cause_make_it_disputed(store):
    applied = await _applied(store, "report-1")
    await _applied(store, "report-2")

    await record_cause_outcome(store, _draft(), _ref("report-1"))
    await record_cause_outcome(store, _draft(), _ref("report-2", "cause_marked_wrong"))

    assert (await store.get(applied.id)).cause_verdict == "disputed"


async def test_a_report_that_changes_its_mind_replaces_its_own_cause_outcome(store):
    applied = await _applied(store)
    later = AT + timedelta(hours=1)

    await record_cause_outcome(store, _draft(), _ref())
    await record_cause_outcome(
        store, _draft(), _ref(outcome="cause_marked_wrong", by="bob", at=later)
    )

    stored = await store.get(applied.id)
    assert stored.cause_verdict == "incorrect"
    assert [(r.outcome, r.by, r.at) for r in stored.refs] == [
        ("remediation_applied", "alice", AT),
        ("cause_marked_wrong", "bob", later),
    ]


POOL_EXHAUSTED = _draft(
    origins=["pgbouncer"], cause_text="pgbouncer pool exhausted (Origin: pgbouncer)"
)


async def test_a_correction_records_the_corrected_cause_as_correct(store):
    marked, corrected = await record_cause_outcome(
        store, _draft(), _ref(outcome="cause_marked_wrong"), correction=POOL_EXHAUSTED
    )

    assert marked.cause_verdict == "incorrect"
    stored = await store.get(corrected.id)
    assert stored.cause_verdict == "correct"
    assert stored.origins == ["pgbouncer"]
    assert stored.cause_text == "pgbouncer pool exhausted (Origin: pgbouncer)"
    assert stored.symptom_text == "500s from orders-api"
    assert stored.remediation is None
    assert stored.refs == [_ref(outcome="cause_confirmed", correction=True)]


async def test_a_correction_takes_the_reports_remediation_off_the_cause_marked_wrong(store):
    applied = await _applied(store)

    marked, corrected = await record_cause_outcome(
        store, _draft(), _ref(outcome="cause_marked_wrong"), correction=POOL_EXHAUSTED
    )

    assert marked.id == applied.id
    assert marked.cause_verdict == "incorrect"
    assert marked.remediation is None
    assert marked.refs == [_ref(outcome="cause_marked_wrong")]
    assert corrected.cause_verdict == "correct"
    assert corrected.remediation == RAISE_CONNECTIONS
    assert corrected.refs == [
        _ref(outcome="remediation_applied", correction=True),
        _ref(outcome="cause_confirmed", correction=True),
    ]


async def test_a_correction_takes_the_values_the_report_applied_with_its_remediation(store):
    change = {"release_binding": "orders-db-dev", "fields": [{"json_pointer": "/n", "value": 200}]}
    await record_outcome(
        store,
        _draft(remediation=RAISE_CONNECTIONS),
        _ref("report-1", "remediation_applied", change=change),
    )

    _, corrected = await record_cause_outcome(
        store,
        _draft(),
        _ref(outcome="cause_marked_wrong"),
        correction=_draft(cause_text="orders-db disk full (Origin: orders-db)"),
    )

    assert [(ref.outcome, ref.change) for ref in corrected.refs] == [
        ("remediation_applied", change),
        ("cause_confirmed", None),
    ]


async def test_confirming_after_a_correction_withdraws_the_correction(store):
    applied = await _applied(store)
    _, corrected = await record_cause_outcome(
        store, _draft(), _ref(outcome="cause_marked_wrong"), correction=POOL_EXHAUSTED
    )

    [confirmed] = await record_cause_outcome(store, _draft(), _ref())

    assert confirmed.id == applied.id
    assert confirmed.cause_verdict == "correct"
    withdrawn = await store.get(corrected.id)
    assert withdrawn.cause_verdict == "unreviewed"
    assert [(r.report_id, r.withdrawn) for r in withdrawn.refs] == [("report-1", True)]


async def test_confirming_after_a_correction_brings_the_remediation_and_its_result_back(store):
    applied = await _applied(store)
    _, corrected = await record_cause_outcome(
        store, _draft(), _ref(outcome="cause_marked_wrong"), correction=POOL_EXHAUSTED
    )
    await store.set_remediation_result(corrected.id, "worked")

    [confirmed] = await record_cause_outcome(store, _draft(), _ref())

    assert confirmed.id == applied.id
    assert confirmed.remediation == RAISE_CONNECTIONS
    assert confirmed.remediation_result == "worked"
    assert confirmed.refs == [_ref(outcome="remediation_applied"), _ref()]
    assert (await store.get(corrected.id)).remediation is None


async def test_a_signature_whose_only_report_was_withdrawn_is_never_a_hint(store):
    _, corrected = await record_cause_outcome(
        store, _draft(), _ref(outcome="cause_marked_wrong"), correction=POOL_EXHAUSTED
    )
    await record_cause_outcome(store, _draft(), _ref())

    result = await search_by_symptoms(store, SHOP, "incident", SymptomQuery(component="pgbouncer"))

    assert result.hints == [] and result.ruled_out == []


async def test_a_new_outcome_on_a_withdrawn_signature_replaces_its_withdrawn_report(store):
    _, corrected = await record_cause_outcome(
        store, _draft(), _ref(outcome="cause_marked_wrong"), correction=POOL_EXHAUSTED
    )
    await record_cause_outcome(store, _draft(), _ref())

    [again] = await record_cause_outcome(store, POOL_EXHAUSTED, _ref("report-2"))

    assert again.id == corrected.id
    assert again.refs == [_ref("report-2")]
    assert again.cause_verdict == "correct"


async def test_a_withdrawn_correction_leaves_other_reports_outcomes_on_its_signature(store):
    _, corrected = await record_cause_outcome(
        store, _draft(), _ref(outcome="cause_marked_wrong"), correction=POOL_EXHAUSTED
    )
    await record_cause_outcome(store, POOL_EXHAUSTED, _ref("report-2"))

    await record_cause_outcome(store, _draft(), _ref())

    stored = await store.get(corrected.id)
    assert stored.refs == [_ref("report-2")]
    assert stored.cause_verdict == "correct"


async def test_a_later_remediation_outcome_carries_the_reports_cause_outcome(store):
    await record_cause_outcome(store, _draft(), _ref(outcome="cause_marked_wrong"))

    applied = await _applied(store)

    assert applied.cause_verdict == "incorrect"
    assert [r.outcome for r in (await store.get(applied.id)).refs] == [
        "remediation_applied",
        "cause_marked_wrong",
    ]


async def test_a_remediation_after_the_reports_cause_fills_in_its_cause_only_signature(store):
    [cause_only] = await record_cause_outcome(store, _draft(), _ref())

    applied = await _applied(store)

    assert applied.id == cause_only.id
    assert applied.remediation == RAISE_CONNECTIONS
    assert applied.cause_verdict == "correct"
    assert applied.refs == [_ref(outcome="remediation_applied"), _ref()]


async def test_a_remediation_applied_after_a_correction_fills_in_the_corrected_cause(store):
    marked, corrected = await record_cause_outcome(
        store, _draft(), _ref(outcome="cause_marked_wrong"), correction=POOL_EXHAUSTED
    )

    applied = await _applied(store)

    assert applied.id == corrected.id
    assert applied.cause_text == "pgbouncer pool exhausted (Origin: pgbouncer)"
    assert applied.origins == ["pgbouncer"]
    assert applied.remediation == RAISE_CONNECTIONS
    assert applied.cause_verdict == "correct"
    assert applied.refs == [
        _ref(outcome="remediation_applied", correction=True),
        _ref(outcome="cause_confirmed", correction=True),
    ]
    assert (await store.get(marked.id)).remediation is None


# ------------------------------------------------------------------ a correction alike by embedding

SHOP = MemoryScope(namespace="ns", project="shop")

# The report's cause and its correction share an Origin and are 0.96 alike: one cause by
# the same-cause rule, though the engineer said the first was wrong.
ALIKE = FakeEmbedder(
    {"500s": [1.0, 0.0], "connection limit": [0.8, 0.6], "pool exhausted": [0.6, 0.8]}
)
ALIKE_CORRECTION = _draft(cause_text="orders-db pool exhausted (Origin: orders-db)")


async def _mark_wrong_alike(store) -> tuple:
    return await record_cause_outcome(
        store,
        _draft(),
        _ref(outcome="cause_marked_wrong"),
        ALIKE,
        correction=ALIKE_CORRECTION,
    )


async def test_a_correction_alike_to_the_reports_cause_is_still_its_own_signature(store):
    marked, corrected = await _mark_wrong_alike(store)

    assert corrected.id != marked.id
    assert (await store.get(marked.id)).cause_verdict == "incorrect"
    assert (await store.get(corrected.id)).cause_verdict == "correct"


async def test_a_later_remediation_goes_with_the_correction_not_the_alike_cause_marked_wrong(store):
    marked, corrected = await _mark_wrong_alike(store)

    applied = await record_outcome(
        store,
        _draft(remediation=RAISE_CONNECTIONS),
        _ref(outcome="remediation_applied"),
        ALIKE,
    )

    assert applied.id != marked.id
    assert applied.cause_text == ALIKE_CORRECTION.cause_text
    assert applied.cause_verdict == "correct"
    assert (await store.get(marked.id)).cause_verdict == "incorrect"


async def test_confirming_after_an_alike_correction_withdraws_it(store):
    marked, corrected = await _mark_wrong_alike(store)

    [confirmed] = await record_cause_outcome(store, _draft(), _ref(), ALIKE)

    assert confirmed.id == marked.id
    assert confirmed.cause_verdict == "correct"
    assert (await store.get(corrected.id)).cause_verdict == "unreviewed"


# ------------------------------------------------------------ a correction takes the report's Remediation

POOL_QUERY = CauseQuery(cause="pgbouncer pool exhausted", origin="pgbouncer")


async def test_a_correction_takes_the_remediation_that_worked_to_the_corrected_cause(store):
    applied = await _applied(store)
    await store.set_remediation_result(applied.id, "worked")

    await record_cause_outcome(
        store, _draft(), _ref(outcome="cause_marked_wrong"), correction=POOL_EXHAUSTED
    )

    [hit] = (await search_by_cause(store, SHOP, "incident", POOL_QUERY)).hints
    assert hit.root_cause == "pgbouncer pool exhausted (Origin: pgbouncer)"
    assert [(r.action, r.decision, r.result) for r in hit.remediations] == [
        ("Raise max_connections", "applied", "worked")
    ]


# The cause a later report gives is alike to both the report's cause and its correction.
SATURATED = FakeEmbedder({**ALIKE.vectors, "pool saturated": [0.7, 0.7]})
LATER = _draft(cause_text="orders-db pool saturated (Origin: orders-db)")


async def test_a_later_report_with_the_same_remediation_joins_the_correction(store):
    await record_outcome(
        store, _draft(remediation=RAISE_CONNECTIONS), _ref(outcome="remediation_applied"), SATURATED
    )
    marked, corrected = await record_cause_outcome(
        store, _draft(), _ref(outcome="cause_marked_wrong"), SATURATED, correction=ALIKE_CORRECTION
    )

    joined = await record_outcome(
        store,
        LATER.model_copy(update={"remediation": RAISE_CONNECTIONS}),
        _ref("report-2", "remediation_applied"),
        SATURATED,
    )
    [confirmed] = await record_cause_outcome(store, LATER, _ref("report-2"), SATURATED)

    assert joined.id == confirmed.id == corrected.id
    assert confirmed.cause_verdict == "correct"
    assert (await store.get(marked.id)).cause_verdict == "incorrect"


async def test_a_later_remediation_prefers_the_correction_to_a_cause_marked_wrong_that_kept_it(
    store,
):
    # Report 0 applied the Remediation under the same wrong cause, so that Signature keeps it.
    for report_id in ("report-0", "report-1"):
        await record_outcome(
            store,
            _draft(remediation=RAISE_CONNECTIONS),
            _ref(report_id, "remediation_applied"),
            SATURATED,
        )
    marked, corrected = await record_cause_outcome(
        store, _draft(), _ref(outcome="cause_marked_wrong"), SATURATED, correction=ALIKE_CORRECTION
    )
    assert marked.remediation == RAISE_CONNECTIONS

    joined = await record_outcome(
        store,
        LATER.model_copy(update={"remediation": RAISE_CONNECTIONS}),
        _ref("report-2", "remediation_applied"),
        SATURATED,
    )

    assert joined.id == corrected.id
    assert (await store.get(marked.id)).cause_verdict == "incorrect"
    assert await store.pending_proposals(SHOP) == []


async def test_a_later_cause_confirmed_before_its_remediation_never_joins_the_cause_marked_wrong(
    store,
):
    await record_outcome(
        store, _draft(remediation=RAISE_CONNECTIONS), _ref(outcome="remediation_applied"), SATURATED
    )
    marked, corrected = await record_cause_outcome(
        store, _draft(), _ref(outcome="cause_marked_wrong"), SATURATED, correction=ALIKE_CORRECTION
    )

    [confirmed] = await record_cause_outcome(store, LATER, _ref("report-2"), SATURATED)
    joined = await record_outcome(
        store,
        LATER.model_copy(update={"remediation": RAISE_CONNECTIONS}),
        _ref("report-2", "remediation_applied"),
        SATURATED,
    )

    assert confirmed.id != marked.id
    assert joined.id == corrected.id
    assert (await store.get(marked.id)).cause_verdict == "incorrect"


# ------------------------------------------------------------------ the agent confirmed the correction

# As in the e2e run (2026-12-11): the later report's cause is worded unlike the engineer's
# correction (0.51) but like the cause marked wrong (0.76), so only the Hint the agent
# confirmed says it is the correction's cause.
WORDED_APART = FakeEmbedder(
    {
        "500s": [1.0, 0.0, 0.0, 0.0],
        "connection limit": [0.0, 1.0, 0.0, 0.0],
        "pool exhausted": [0.0, 0.67, 0.0, 0.742],
        "crash-looping": [0.0, 0.76, 0.65, 0.0],
    }
)
CRASH_LOOPING = _draft(cause_text="orders-db crash-looping (Origin: orders-db)")


async def _corrected_after_remediation(store) -> tuple:
    await record_outcome(
        store,
        _draft(remediation=RAISE_CONNECTIONS),
        _ref(outcome="remediation_applied"),
        WORDED_APART,
    )
    return await record_cause_outcome(
        store,
        _draft(),
        _ref(outcome="cause_marked_wrong"),
        WORDED_APART,
        correction=ALIKE_CORRECTION,
    )


async def _later_remediation(store, corrected) -> object:
    return await record_outcome(
        store,
        CRASH_LOOPING.model_copy(update={"remediation": RAISE_CONNECTIONS}),
        _ref("report-2", "remediation_applied"),
        WORDED_APART,
        confirmed_hints=[corrected.id],
    )


async def _later_confirmed(store, corrected) -> list:
    return await record_cause_outcome(
        store,
        CRASH_LOOPING,
        _ref("report-2"),
        WORDED_APART,
        confirmed_hints=[corrected.id],
    )


async def test_a_later_remediation_joins_the_correction_its_investigation_confirmed(store):
    marked, corrected = await _corrected_after_remediation(store)

    joined = await _later_remediation(store, corrected)
    [confirmed] = await _later_confirmed(store, corrected)

    assert joined.id == confirmed.id == corrected.id
    assert confirmed.cause_verdict == "correct"
    assert (await store.get(marked.id)).cause_verdict == "incorrect"


async def test_a_later_cause_confirmed_first_ends_on_the_correction_its_investigation_confirmed(
    store,
):
    marked, corrected = await _corrected_after_remediation(store)

    await _later_confirmed(store, corrected)
    joined = await _later_remediation(store, corrected)

    assert joined.id == corrected.id
    assert [
        signature.id
        for signature in await store.by_report("report-2")
        if any(ref.report_id == "report-2" and not ref.withdrawn for ref in signature.refs)
    ] == [corrected.id]
    assert (await store.get(marked.id)).cause_verdict == "incorrect"
