# Copyright 2026 The OpenChoreo Authors
# SPDX-License-Identifier: Apache-2.0

"""search_by_symptoms ranked by structured boosts (no embeddings yet)."""

from datetime import UTC, datetime, timedelta

import pytest

from common.memory import (
    MemoryScope,
    Ref,
    Remediation,
    Signature,
    SymptomQuery,
    search_by_symptoms,
)

AT = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
SHOP = MemoryScope(namespace="ns", project="shop")


def _ref(report_id: str, *, source: str = "alert", at: datetime = AT) -> Ref:
    return Ref(
        source=source,
        alert_id="alert-1" if source == "alert" else None,
        report_id=report_id,
        outcome="remediation_applied",
        by="alice",
        at=at,
    )


def _signature(sig_id: str, **overrides) -> Signature:
    defaults = {
        "id": sig_id,
        "agent": "sre-agent",
        "kind": "incident",
        "namespace": "ns",
        "project": "shop",
        "origins": ["unrelated-origin"],
        "keys": {"alert_rule": "unrelated-rule", "alerting_component": "unrelated-component"},
        "symptom_text": f"symptoms of {sig_id}",
        "cause_text": f"cause of {sig_id}",
        "remediation": Remediation(
            action=f"remediation of {sig_id}", target={"name": "x"}, decision="applied"
        ),
        "refs": [_ref(f"report-{sig_id}")],
        "created_at": AT,
        "last_seen_at": AT,
    }
    defaults.update(overrides)
    return Signature(**defaults)


@pytest.fixture
def store(memory_store):
    return memory_store


async def _ids(store, query: SymptomQuery, scope: MemoryScope = SHOP) -> list[str]:
    hits = await search_by_symptoms(store, scope, "incident", query)
    return [sig_id for hit in hits for sig_id in hit.signature_ids]


async def test_a_signature_whose_origin_is_the_query_component_is_returned(store):
    await store.add(_signature("db", origins=["orders-db"]))

    assert await _ids(store, SymptomQuery(symptoms="timeouts", component="orders-db")) == ["db"]


async def test_nothing_is_returned_unless_a_boost_key_matches(store):
    await store.add(
        _signature("correct-and-worked", cause_verdict="correct", remediation_result="worked")
    )

    assert await _ids(store, SymptomQuery(symptoms="timeouts", component="orders-api")) == []
    assert await _ids(store, SymptomQuery(symptoms="timeouts")) == []


async def test_origin_outranks_the_alerting_component(store):
    newer = AT + timedelta(hours=1)
    await store.add(
        _signature(
            "alerting",
            keys={"alert_rule": "x", "alerting_component": "orders-api"},
            last_seen_at=newer,
        )
    )
    await store.add(_signature("origin", origins=["orders-api"]))

    assert await _ids(store, SymptomQuery(component="orders-api")) == ["origin", "alerting"]


async def test_the_same_alert_lifts_a_hit(store):
    newer = AT + timedelta(hours=1)
    await store.add(
        _signature(
            "other-alert",
            keys={"alert_rule": "x", "alerting_component": "orders-api"},
            last_seen_at=newer,
        )
    )
    await store.add(
        _signature(
            "same-alert",
            keys={"alert_rule": "High error rate", "alerting_component": "orders-api"},
        )
    )

    query = SymptomQuery(component="orders-api", alert="High error rate")

    assert await _ids(store, query) == ["same-alert", "other-alert"]


async def test_a_correct_cause_and_a_remediation_that_worked_lift_a_hit(store):
    newer = AT + timedelta(hours=1)
    await store.add(_signature("plain", origins=["orders-db"], last_seen_at=newer))
    await store.add(_signature("correct", origins=["orders-db"], cause_verdict="correct"))
    await store.add(
        _signature(
            "correct-and-worked",
            origins=["orders-db"],
            cause_verdict="correct",
            remediation_result="worked",
        )
    )

    assert await _ids(store, SymptomQuery(component="orders-db")) == [
        "correct-and-worked",
        "correct",
        "plain",
    ]


async def test_same_alert_does_not_match_manual_signatures(store):
    await store.add(
        _signature(
            "manual", keys={"alerting_component": "orders-api"}, refs=[_ref("r", source="manual")]
        )
    )

    assert await _ids(store, SymptomQuery(alert="manual-rca-trigger")) == []


async def test_top_three_with_ties_going_to_the_newest(store):
    for hours in range(4):
        await store.add(
            _signature(f"h{hours}", origins=["orders-db"], last_seen_at=AT + timedelta(hours=hours))
        )

    assert await _ids(store, SymptomQuery(component="orders-db")) == ["h3", "h2", "h1"]


async def test_another_projects_signatures_never_return(store):
    await store.add(_signature("other", project="billing", origins=["orders-db"]))
    await store.add(_signature("other-ns", namespace="ns2", origins=["orders-db"]))

    assert await _ids(store, SymptomQuery(component="orders-db")) == []
    assert await _ids(
        store, SymptomQuery(component="orders-db"), MemoryScope(namespace="ns", project="billing")
    ) == ["other"]


async def test_stale_signatures_are_never_returned(store):
    await store.add(_signature("stale", origins=["orders-db"], stale=True))

    assert await _ids(store, SymptomQuery(component="orders-db")) == []


async def test_hit_format(store):
    await store.add(
        _signature(
            "db",
            origins=["orders-db"],
            symptom_text="500s from orders-api: connection refused",
            cause_text="orders-db connection limit reached (orders-db)",
            remediation=Remediation(
                action="Raise max_connections", target={"name": "x"}, decision="dismissed"
            ),
            refs=[
                _ref("report-1", at=AT),
                _ref("report-2", source="manual", at=AT + timedelta(days=2)),
            ],
            last_seen_at=AT + timedelta(days=2),
        )
    )

    [hit] = await search_by_symptoms(store, SHOP, "incident", SymptomQuery(component="orders-db"))

    assert hit.model_dump(mode="json") == {
        "signature_ids": ["db"],
        "score": 0.1,
        "cause_verdict": "unreviewed",
        "reports": {"alert": 1, "manual": 1},
        "last_seen_at": "2026-12-03T10:00:00Z",
        "symptoms": "500s from orders-api: connection refused",
        "root_cause": "orders-db connection limit reached (orders-db)",
        "origins": ["orders-db"],
        "remediations": [
            {"action": "Raise max_connections", "decision": "dismissed", "result": "result unknown"}
        ],
        "report_ids": ["report-1", "report-2"],
    }
