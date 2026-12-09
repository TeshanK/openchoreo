# Copyright 2026 The OpenChoreo Authors
# SPDX-License-Identifier: Apache-2.0

"""Recording an Outcome as a Signature (no matching yet: every Outcome starts its own)."""

from datetime import UTC, datetime

import pytest

from common.memory import Ref, Remediation, SignatureDraft, record_outcome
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
        "cause_text": "orders-db connection limit reached (orders-db)",
        "remediation": Remediation(
            action="Raise max_connections",
            target={"target_kind": "ResourceReleaseBinding", "name": "orders-db-dev"},
            decision="applied",
        ),
    }
    defaults.update(overrides)
    return SignatureDraft(**defaults)


def _ref(report_id: str = "report-1") -> Ref:
    return Ref(
        source="alert",
        alert_id="alert-1",
        report_id=report_id,
        outcome="remediation_applied",
        by="alice",
        at=AT,
    )


@pytest.fixture
def store(memory_store):
    return memory_store


async def test_a_remediation_outcome_records_an_unreviewed_signature(store):
    recorded = await record_outcome(store, _draft(), _ref())

    assert recorded.cause_verdict == "unreviewed"
    assert recorded.remediation_result == "unknown"
    assert recorded.refs == [_ref()]
    assert recorded.created_at == recorded.last_seen_at == AT
    assert await store.get(recorded.id) == recorded


async def test_every_outcome_starts_its_own_signature(store):
    first = await record_outcome(store, _draft(), _ref("report-1"))
    second = await record_outcome(store, _draft(), _ref("report-2"))

    assert first.id != second.id
    assert [s.id for s in await store.by_report("report-2")] == [second.id]


async def test_the_symptom_text_is_embedded_with_its_model(store):
    embedder = FakeEmbedder({"500s from orders-api": [0.6, 0.8]}, model="text-embedding-x")

    recorded = await record_outcome(store, _draft(), _ref(), embedder=embedder)

    stored = await store.get(recorded.id)
    assert stored.symptom_embedding == pytest.approx([0.6, 0.8])
    assert stored.embedding_model == "text-embedding-x"


async def test_the_cause_text_is_embedded_with_the_same_model(store):
    embedder = FakeEmbedder(
        {"500s from orders-api": [0.6, 0.8], "connection limit": [1.0, 0.0]},
        model="text-embedding-x",
    )

    recorded = await record_outcome(store, _draft(), _ref(), embedder=embedder)

    stored = await store.get(recorded.id)
    assert stored.cause_embedding == pytest.approx([1.0, 0.0])
    assert stored.symptom_embedding == pytest.approx([0.6, 0.8])
    assert stored.embedding_model == "text-embedding-x"


async def test_without_an_embedder_the_signature_has_no_embedding(store):
    recorded = await record_outcome(store, _draft(), _ref())

    stored = await store.get(recorded.id)
    assert stored.symptom_embedding is None
    assert stored.cause_embedding is None
    assert stored.embedding_model is None


async def test_an_embedding_failure_records_the_signature_without_an_embedding(store):
    embedder = FakeEmbedder({}, fail=True)

    recorded = await record_outcome(store, _draft(), _ref(), embedder=embedder)

    stored = await store.get(recorded.id)
    assert stored is not None
    assert stored.symptom_embedding is None
    assert stored.embedding_model is None
