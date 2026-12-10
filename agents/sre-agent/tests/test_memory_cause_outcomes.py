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
    search_by_symptoms,
)
from common.memory.retrieval import SymptomQuery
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
    applied = await _applied(store)

    marked, corrected = await record_cause_outcome(
        store, _draft(), _ref(outcome="cause_marked_wrong"), correction=POOL_EXHAUSTED
    )

    assert marked.id == applied.id
    assert marked.cause_verdict == "incorrect"
    stored = await store.get(corrected.id)
    assert stored.cause_verdict == "correct"
    assert stored.origins == ["pgbouncer"]
    assert stored.cause_text == "pgbouncer pool exhausted (Origin: pgbouncer)"
    assert stored.symptom_text == "500s from orders-api"
    assert stored.remediation is None
    assert stored.refs == [_ref(outcome="cause_confirmed", correction=True)]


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


async def test_a_corrections_confirmation_is_not_carried_to_the_reports_remediation(store):
    await record_cause_outcome(
        store, _draft(), _ref(outcome="cause_marked_wrong"), correction=POOL_EXHAUSTED
    )

    applied = await _applied(store)

    assert applied.cause_verdict == "incorrect"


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


async def test_a_later_remediation_carries_the_reports_verdict_not_its_corrections(store):
    await _mark_wrong_alike(store)

    applied = await record_outcome(
        store,
        _draft(remediation=RAISE_CONNECTIONS),
        _ref(outcome="remediation_applied"),
        ALIKE,
    )

    assert applied.cause_verdict == "incorrect"


async def test_confirming_after_an_alike_correction_withdraws_it(store):
    marked, corrected = await _mark_wrong_alike(store)

    [confirmed] = await record_cause_outcome(store, _draft(), _ref(), ALIKE)

    assert confirmed.id == marked.id
    assert confirmed.cause_verdict == "correct"
    assert (await store.get(corrected.id)).cause_verdict == "unreviewed"
