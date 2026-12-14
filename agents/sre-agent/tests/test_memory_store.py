# Copyright 2026 The OpenChoreo Authors
# SPDX-License-Identifier: Apache-2.0

"""MemoryStore, on each backend."""

import json
from datetime import UTC, datetime

import pytest
from sqlalchemy import text

from common.memory import MemoryScope, MemoryStore, Ref, Remediation, Signature

AT = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)


def _signature(**overrides) -> Signature:
    defaults = {
        "id": "sig-1",
        "agent": "sre-agent",
        "kind": "incident",
        "namespace": "ns",
        "project": "shop",
        "origins": ["orders-db"],
        "keys": {"alert_rule": "High error rate", "alerting_component": "orders-api"},
        "symptom_text": "500s from orders-api: connection refused",
        "cause_text": "orders-db connection limit reached (orders-db)",
        "remediation": Remediation(
            action="Raise max_connections",
            target={"target_kind": "ResourceReleaseBinding", "name": "orders-db-dev"},
            decision="applied",
        ),
        "refs": [
            Ref(
                source="alert",
                alert_id="alert-1",
                report_id="report-1",
                outcome="remediation_applied",
                by="alice",
                at=AT,
            )
        ],
        "body": {"root_cause": {"summary": "Connection limit reached"}},
        "created_at": AT,
        "last_seen_at": AT,
    }
    defaults.update(overrides)
    return Signature(**defaults)


@pytest.fixture
def store(memory_store):
    return memory_store


async def test_signature_round_trips(store):
    signature = _signature()

    await store.add(signature)

    assert await store.get("sig-1") == signature


async def test_a_signature_stored_before_outcomes_kept_their_change_still_loads(store):
    await store.add(_signature())
    stored_then = {
        "source": "alert",
        "alert_id": "alert-1",
        "report_id": "report-1",
        "outcome": "remediation_applied",
        "by": "alice",
        "at": "2026-12-01T10:00:00Z",
        "correction": False,
        "withdrawn": False,
    }
    async with store.engine.begin() as conn:
        await conn.execute(
            text("UPDATE memory_signatures SET refs = :refs"), {"refs": json.dumps([stored_then])}
        )

    assert await store.get("sig-1") == _signature()


async def test_get_returns_none_for_unknown_id(store):
    assert await store.get("missing") is None


async def test_signatures_are_found_by_report_id(store):
    await store.add(_signature(id="sig-1"))
    await store.add(
        _signature(
            id="sig-2",
            refs=[
                Ref(
                    source="manual",
                    alert_id=None,
                    report_id="report-2",
                    outcome="remediation_dismissed",
                    by="bob",
                    at=AT,
                )
            ],
        )
    )

    found = await store.by_report("report-2")

    assert [s.id for s in found] == ["sig-2"]


async def test_symptom_similarities_are_cosine_against_same_model_embeddings(store):
    await store.add(_signature(id="same", symptom_embedding=[0.8, 0.6], embedding_model="model-a"))
    await store.add(
        _signature(id="other-model", symptom_embedding=[1.0, 0.0], embedding_model="model-b")
    )
    await store.add(_signature(id="no-embedding"))
    await store.add(
        _signature(id="other-size", symptom_embedding=[1.0, 0.0, 0.0], embedding_model="model-a")
    )

    similarities = await store.symptom_similarities(
        MemoryScope(namespace="ns", project="shop"), "incident", [1.0, 0.0], "model-a"
    )

    assert {s.id: sim for s, sim in similarities} == {
        "same": pytest.approx(0.8),
        "other-model": None,
        "no-embedding": None,
        "other-size": None,
    }


async def test_symptom_similarities_without_a_query_vector_are_all_none(store):
    await store.add(_signature(id="sig", symptom_embedding=[1.0, 0.0], embedding_model="m"))

    similarities = await store.symptom_similarities(
        MemoryScope(namespace="ns", project="shop"), "incident", None, None
    )

    assert [(s.id, sim) for s, sim in similarities] == [("sig", None)]


async def test_symptom_similarities_cover_only_current_signatures_in_the_project(store):
    for sig_id, overrides in {
        "here": {},
        "other-project": {"project": "billing"},
        "stale": {"stale": True},
        "other-kind": {"kind": "build"},
    }.items():
        await store.add(
            _signature(id=sig_id, symptom_embedding=[1.0, 0.0], embedding_model="m", **overrides)
        )

    similarities = await store.symptom_similarities(
        MemoryScope(namespace="ns", project="shop"), "incident", [1.0, 0.0], "m"
    )

    assert [(s.id, sim) for s, sim in similarities] == [("here", pytest.approx(1.0))]


async def test_similarities_keep_the_50_most_alike_and_every_signature_not_compared(store):
    # sig-00 is the least like the query, sig-59 the most.
    for i in range(60):
        await store.add(
            _signature(id=f"sig-{i:02}", symptom_embedding=[1.0, 6.0 - i / 10], embedding_model="m")
        )
    withdrawn = _signature().refs[0].model_copy(update={"withdrawn": True})
    for i in range(3):
        await store.add(
            _signature(
                id=f"withdrawn-{i}",
                symptom_embedding=[1.0, 0.0],
                embedding_model="m",
                refs=[withdrawn],
            )
        )
    await store.add(_signature(id="no-embedding"))

    similarities = await store.symptom_similarities(
        MemoryScope(namespace="ns", project="shop"), "incident", [1.0, 0.0], "m"
    )

    assert {s.id for s, _ in similarities} == {
        *(f"sig-{i:02}" for i in range(10, 60)),
        "no-embedding",
    }


async def test_an_all_zero_embedding_is_not_alike_anything(store):
    await store.add(_signature(id="zero", symptom_embedding=[0.0, 0.0], embedding_model="m"))

    similarities = await store.symptom_similarities(
        MemoryScope(namespace="ns", project="shop"), "incident", [1.0, 0.0], "m"
    )

    assert [(s.id, sim) for s, sim in similarities] == [("zero", 0.0)]


async def test_initializing_again_keeps_the_signatures(store):
    signature = _signature(symptom_embedding=[0.5, 0.25], embedding_model="m")
    await store.add(signature)

    restarted = MemoryStore(store.engine)
    await restarted.initialize()

    assert await restarted.get("sig-1") == signature
