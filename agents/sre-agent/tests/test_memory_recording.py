# Copyright 2026 The OpenChoreo Authors
# SPDX-License-Identifier: Apache-2.0

"""Recording an Outcome: a new Signature, or the report added to the one it matches."""

from datetime import UTC, datetime, timedelta

import pytest

from common.memory import (
    MemoryScope,
    Ref,
    Remediation,
    Signature,
    SignatureDraft,
    record_outcome,
)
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


def _ref(report_id: str = "report-1", *, at: datetime = AT) -> Ref:
    return Ref(
        source="alert",
        alert_id=f"alert-{report_id}",
        report_id=report_id,
        outcome="remediation_applied",
        by="alice",
        at=at,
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


async def test_the_same_symptom_cause_and_remediation_on_another_report_attaches(store):
    first = await record_outcome(store, _draft(), _ref("report-1"))
    later = AT + timedelta(days=2)

    attached = await record_outcome(store, _draft(), _ref("report-2", at=later))

    assert attached.id == first.id
    assert [ref.report_id for ref in attached.refs] == ["report-1", "report-2"]
    assert attached.created_at == AT
    assert attached.last_seen_at == later
    assert await store.get(first.id) == attached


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


async def test_a_different_remediation_for_the_same_cause_is_a_new_signature(store):
    first = await record_outcome(store, _draft(), _ref("report-1"))
    other_remediation = Remediation(
        action="Add a connection pooler",
        target={"target_kind": "ResourceReleaseBinding", "name": "pgbouncer-dev"},
        decision="applied",
    )

    second = await record_outcome(store, _draft(remediation=other_remediation), _ref("report-2"))

    assert second.id != first.id
    assert [ref.report_id for ref in second.refs] == ["report-2"]


async def test_the_same_remediation_dismissed_is_a_new_signature(store):
    applied = await record_outcome(store, _draft(), _ref("report-1"))
    dismissed = Remediation(
        action="Raise max_connections",
        target={"target_kind": "ResourceReleaseBinding", "name": "orders-db-dev"},
        decision="dismissed",
    )

    second = await record_outcome(store, _draft(remediation=dismissed), _ref("report-2"))

    assert second.id != applied.id
    assert second.remediation == dismissed


async def test_remediations_without_a_change_match_only_on_the_same_action(store):
    def untargeted(action: str) -> SignatureDraft:
        return _draft(remediation=Remediation(action=action, target={}, decision="applied"))

    restart = await record_outcome(store, untargeted("Restart the orders-db pod"), _ref("report-1"))

    scale = await record_outcome(store, untargeted("Scale orders-api down"), _ref("report-2"))
    restart_again = await record_outcome(
        store, untargeted("restart the  orders-db pod"), _ref("report-3")
    )

    assert scale.id != restart.id
    assert restart_again.id == restart.id


async def test_the_same_alert_with_a_different_origin_is_a_new_signature(store):
    first = await record_outcome(store, _draft(), _ref("report-1"))

    decoy = await record_outcome(store, _draft(origins=["payments-db"]), _ref("report-2"))

    assert decoy.id != first.id


async def test_another_alert_with_unrelated_symptoms_is_a_new_signature(store):
    first = await record_outcome(store, _draft(), _ref("report-1"))

    other = await record_outcome(
        store,
        _draft(
            keys={"alert_rule": "Slow checkout", "alerting_component": "checkout-api"},
            symptom_text="checkout p99 latency above 2s",
        ),
        _ref("report-2"),
    )

    assert other.id != first.id


async def test_another_alert_with_similar_symptoms_attaches(store):
    embedder = FakeEmbedder(
        {"500s": [1.0, 0.0], "connection errors": [0.9, 0.1], "connection limit": [0.0, 1.0]}
    )
    first = await record_outcome(store, _draft(), _ref("report-1"), embedder=embedder)

    attached = await record_outcome(
        store,
        _draft(
            keys={"alert_rule": "Checkout errors", "alerting_component": "checkout-api"},
            symptom_text="checkout-api logs connection errors to orders-db",
        ),
        _ref("report-2"),
        embedder=embedder,
    )

    assert attached.id == first.id


async def test_a_different_cause_text_without_embeddings_is_a_new_signature(store):
    first = await record_outcome(store, _draft(), _ref("report-1"))

    second = await record_outcome(
        store, _draft(cause_text="orders-db disk full (orders-db)"), _ref("report-2")
    )

    assert second.id != first.id


async def test_without_embeddings_the_same_cause_text_ignoring_case_and_spacing_attaches(store):
    first = await record_outcome(store, _draft(), _ref("report-1"))

    second = await record_outcome(
        store,
        _draft(cause_text="Orders-DB  connection limit reached (orders-db)"),
        _ref("report-2"),
    )

    assert second.id == first.id


async def test_causes_alike_by_embedding_attach_and_unlike_ones_do_not(store):
    embedder = FakeEmbedder(
        {"connection limit": [1.0, 0.0], "pool exhausted": [0.8, 0.6], "disk full": [0.0, 1.0]}
    )
    first = await record_outcome(store, _draft(), _ref("report-1"), embedder=embedder)

    alike = await record_outcome(
        store,
        _draft(cause_text="orders-db pool exhausted (orders-db)"),
        _ref("report-2"),
        embedder=embedder,
    )
    unlike = await record_outcome(
        store,
        _draft(cause_text="orders-db disk full (orders-db)"),
        _ref("report-3"),
        embedder=embedder,
    )

    assert alike.id == first.id
    assert unlike.id != first.id


async def test_two_matches_attach_to_the_best_and_raise_one_merge_proposal(store):
    # near and far are 60 degrees apart, too unlike to be one cause (cosine 0.5); the
    # third cause lies between them, alike to both, nearer to near (0.91 and 0.82).
    embedder = FakeEmbedder(
        {"connection limit": [1.0, 0.0], "too many": [0.5, 0.866], "pool exhausted": [0.906, 0.423]}
    )
    near = await record_outcome(
        store,
        _draft(cause_text="orders-db connection limit reached"),
        _ref("report-1"),
        embedder=embedder,
    )
    far = await record_outcome(
        store,
        _draft(cause_text="too many clients on orders-db"),
        _ref("report-2"),
        embedder=embedder,
    )

    attached = await record_outcome(
        store,
        _draft(cause_text="orders-db pool exhausted"),
        _ref("report-3"),
        embedder=embedder,
    )

    assert attached.id == near.id
    assert [ref.report_id for ref in (await store.get(far.id)).refs] == ["report-2"]
    [proposal] = await store.pending_proposals(MemoryScope(namespace="ns", project="shop"))
    assert proposal.action == "merge"
    assert proposal.signature_ids == [near.id, far.id]
    assert proposal.raised_by_report == "report-3"


async def test_a_stale_match_becomes_current_again(store):
    stale = Signature(
        **_draft().model_dump(),
        id="stale-sig",
        refs=[_ref("report-1")],
        created_at=AT,
        last_seen_at=AT,
        stale=True,
    )
    await store.add(stale)

    attached = await record_outcome(store, _draft(), _ref("report-2"))

    assert attached.id == "stale-sig"
    assert attached.stale is False
    assert (await store.get("stale-sig")).stale is False


async def test_another_projects_signature_never_matches(store):
    billing = await record_outcome(store, _draft(project="billing"), _ref("report-1"))

    shop = await record_outcome(store, _draft(), _ref("report-2"))

    assert shop.id != billing.id
    assert [ref.report_id for ref in (await store.get(billing.id)).refs] == ["report-1"]


async def test_recording_the_same_report_again_lists_it_once(store):
    first = await record_outcome(store, _draft(), _ref("report-1"))

    again = await record_outcome(store, _draft(), _ref("report-1"))

    assert again.id == first.id
    assert [ref.report_id for ref in (await store.get(first.id)).refs] == ["report-1"]


async def test_empty_symptoms_without_an_alert_are_never_the_same_symptoms(store):
    def manual() -> SignatureDraft:
        return _draft(keys={"alerting_component": "orders-api"}, symptom_text="")

    first = await record_outcome(store, manual(), _ref("report-1"))

    second = await record_outcome(store, manual(), _ref("report-2"))

    assert second.id != first.id


def _memory_limit_change(value: str) -> dict:
    return {
        "target_kind": "ReleaseBinding",
        "release_binding": "productcatalog-development",
        "fields": [{"json_pointer": "/spec/resources/limits/memory", "value": value}],
    }


async def test_another_reports_values_for_the_same_fields_join_the_signature_and_are_both_kept(
    store,
):
    first = await record_outcome(
        store,
        _draft(),
        _ref("report-1").model_copy(update={"change": _memory_limit_change("256Mi")}),
    )

    await record_outcome(
        store,
        _draft(),
        _ref("report-2").model_copy(update={"change": _memory_limit_change("64Mi")}),
    )

    stored = await store.get(first.id)
    assert [(ref.report_id, ref.change) for ref in stored.refs] == [
        ("report-1", _memory_limit_change("256Mi")),
        ("report-2", _memory_limit_change("64Mi")),
    ]
