# Copyright 2026 The OpenChoreo Authors
# SPDX-License-Identifier: Apache-2.0

"""Reading memory from outside an Investigation: each read authorized on one project."""

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from common.memory import (
    KindPermissions,
    MemoryAccessDenied,
    MemoryReader,
    MemoryScope,
    Ref,
    Remediation,
    Signature,
    SymptomQuery,
)
from tests.factories import FakeEmbedder

AT = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
SHOP = MemoryScope(namespace="ns", project="shop")
BILLING = MemoryScope(namespace="ns", project="billing")
PERMISSIONS = {
    "incident": KindPermissions(
        resource_type="rcareport", view="rcareport:view", update="rcareport:update"
    )
}


class Denied(Exception):
    pass


class FakePDP:
    """Allows view on the given projects; records every check."""

    def __init__(self, *allowed: MemoryScope) -> None:
        self.allowed = {(scope.namespace, scope.project) for scope in allowed}
        self.checks: list[tuple[str, str, str, str]] = []

    async def __call__(self, action: str, resource_type: str, scope: MemoryScope) -> None:
        self.checks.append((action, resource_type, scope.namespace, scope.project))
        if action != "rcareport:view" or (scope.namespace, scope.project) not in self.allowed:
            raise Denied(f"{action} on {scope.project}")


def _ref(report_id: str) -> Ref:
    return Ref(
        source="alert",
        alert_id="alert-1",
        report_id=report_id,
        outcome="remediation_applied",
        by="alice",
        at=AT,
    )


def _signature(sig_id: str, **overrides) -> Signature:
    defaults = {
        "id": sig_id,
        "agent": "sre-agent",
        "kind": "incident",
        "namespace": "ns",
        "project": "shop",
        "origins": ["orders-db"],
        "keys": {"alert_rule": "High error rate", "alerting_component": "orders-api"},
        "symptom_text": f"symptoms of {sig_id}",
        "cause_text": f"cause of {sig_id}",
        "remediation": Remediation(
            action="Raise max_connections", target={"name": "orders-db"}, decision="applied"
        ),
        "refs": [_ref(f"report-{sig_id}")],
        "created_at": AT,
        "last_seen_at": AT,
    }
    defaults.update(overrides)
    return Signature(**defaults)


def _reader(store, pdp: FakePDP) -> MemoryReader:
    return MemoryReader(store, PERMISSIONS, pdp)


@pytest.fixture
def store(memory_store):
    return memory_store


async def test_a_list_is_checked_once_on_its_project_and_covers_only_that_project(store):
    await store.add(_signature("shop-1"))
    await store.add(_signature("billing-1", project="billing"))
    pdp = FakePDP(SHOP, BILLING)

    signatures = await _reader(store, pdp).list_signatures(SHOP, "incident")

    assert [s.id for s in signatures] == ["shop-1"]
    assert pdp.checks == [("rcareport:view", "rcareport", "ns", "shop")]


async def test_a_list_in_a_project_without_view_is_denied(store):
    await store.add(_signature("billing-1", project="billing"))

    with pytest.raises(Denied):
        await _reader(store, FakePDP(SHOP)).list_signatures(BILLING, "incident")


@pytest.mark.parametrize("namespace, project", [("ns", ""), ("", "shop")])
async def test_a_list_without_a_namespace_or_project_is_refused_before_any_check(
    store, namespace, project
):
    pdp = FakePDP(SHOP)

    with pytest.raises(ValidationError):
        await _reader(store, pdp).list_signatures(
            MemoryScope(namespace=namespace, project=project), "incident"
        )
    assert pdp.checks == []


async def test_a_list_filtered_by_component_matches_an_origin_or_the_alerting_component(store):
    await store.add(_signature("origin", origins=["orders-db"]))
    await store.add(
        _signature("alerting", origins=["payments-db"], keys={"alerting_component": "orders-db"})
    )
    await store.add(
        _signature("other", origins=["payments-db"], keys={"alerting_component": "payments-api"})
    )

    signatures = await _reader(store, FakePDP(SHOP)).list_signatures(
        SHOP, "incident", component="orders-db"
    )

    assert sorted(s.id for s in signatures) == ["alerting", "origin"]


async def test_a_list_since_a_time_holds_signatures_seen_since_then_newest_first(store):
    await store.add(_signature("old", last_seen_at=datetime(2026, 11, 1, tzinfo=UTC)))
    await store.add(_signature("newer", last_seen_at=datetime(2026, 12, 2, tzinfo=UTC)))
    await store.add(_signature("newest", last_seen_at=datetime(2026, 12, 5, tzinfo=UTC)))

    # 2026-12-02 05:30 in Colombo is 2026-12-02 00:00 UTC.
    since = datetime.fromisoformat("2026-12-02T05:30:00+05:30")
    signatures = await _reader(store, FakePDP(SHOP)).list_signatures(SHOP, "incident", since=since)

    assert [s.id for s in signatures] == ["newest", "newer"]


async def test_a_list_filtered_by_cause_verdict_includes_stale_signatures(store):
    await store.add(_signature("correct", cause_verdict="correct"))
    await store.add(_signature("correct-stale", cause_verdict="correct", stale=True))
    await store.add(_signature("unreviewed"))

    signatures = await _reader(store, FakePDP(SHOP)).list_signatures(
        SHOP, "incident", cause_verdict="correct"
    )

    assert sorted((s.id, s.stale) for s in signatures) == [
        ("correct", False),
        ("correct-stale", True),
    ]


async def test_a_get_is_checked_on_the_signatures_own_project(store):
    await store.add(_signature("billing-1", project="billing"))
    pdp = FakePDP(BILLING)

    signature = await _reader(store, pdp).get_signature("billing-1")

    assert signature is not None and signature.id == "billing-1"
    assert pdp.checks == [("rcareport:view", "rcareport", "ns", "billing")]


async def test_a_get_in_a_project_without_view_is_denied(store):
    await store.add(_signature("billing-1", project="billing"))

    with pytest.raises(Denied):
        await _reader(store, FakePDP(SHOP)).get_signature("billing-1")


async def test_a_get_of_a_signature_without_a_project_fails_closed(store):
    await store.add(_signature("no-project", project=""))
    pdp = FakePDP(SHOP)

    with pytest.raises(MemoryAccessDenied):
        await _reader(store, pdp).get_signature("no-project")
    assert pdp.checks == []


async def test_a_get_of_a_kind_without_permissions_fails_closed(store):
    await store.add(_signature("finops-1", kind="cost"))
    pdp = FakePDP(SHOP)

    with pytest.raises(MemoryAccessDenied):
        await _reader(store, pdp).get_signature("finops-1")
    assert pdp.checks == []


async def test_a_get_of_an_unknown_signature_is_none(store):
    assert await _reader(store, FakePDP(SHOP)).get_signature("missing") is None


async def test_the_signatures_for_a_report_are_checked_once_on_their_project(store):
    await store.add(_signature("applied", refs=[_ref("r-1")]))
    await store.add(_signature("dismissed", refs=[_ref("r-1"), _ref("r-2")]))
    await store.add(_signature("elsewhere", refs=[_ref("r-2")]))
    pdp = FakePDP(SHOP)

    signatures = await _reader(store, pdp).by_report("r-1")

    assert sorted(s.id for s in signatures) == ["applied", "dismissed"]
    assert pdp.checks == [("rcareport:view", "rcareport", "ns", "shop")]


async def test_the_signatures_for_a_report_in_a_project_without_view_are_denied(store):
    await store.add(_signature("billing-1", project="billing", refs=[_ref("r-1")]))

    with pytest.raises(Denied):
        await _reader(store, FakePDP(SHOP)).by_report("r-1")


async def test_a_report_without_signatures_has_none(store):
    assert await _reader(store, FakePDP(SHOP)).by_report("r-unknown") == []


async def test_a_search_is_checked_once_on_its_project_and_ranks_by_symptom_similarity(store):
    await store.add(
        _signature(
            "pool",
            symptom_text="too many connections",
            symptom_embedding=[1.0, 0.0],
            embedding_model="fake-model",
        )
    )
    await store.add(
        _signature(
            "oom",
            symptom_text="container OOMKilled",
            symptom_embedding=[0.0, 1.0],
            embedding_model="fake-model",
        )
    )
    await store.add(_signature("billing-pool", project="billing", symptom_embedding=[1.0, 0.0]))
    pdp = FakePDP(SHOP, BILLING)
    reader = MemoryReader(
        store,
        PERMISSIONS,
        pdp,
        top_k=3,
        embedder=FakeEmbedder({"connection pool exhausted": [1.0, 0.0]}),
    )

    hits = await reader.search(
        SHOP, "incident", SymptomQuery(symptoms="checkout: connection pool exhausted")
    )

    assert [hit.signature_ids for hit in hits.hints] == [["pool"]]
    assert pdp.checks == [("rcareport:view", "rcareport", "ns", "shop")]


async def test_a_search_without_embeddings_falls_back_to_the_component(store):
    await store.add(_signature("db", origins=["orders-db"]))
    await store.add(_signature("other", origins=["payments-db"]))

    hits = await _reader(store, FakePDP(SHOP)).search(
        SHOP, "incident", SymptomQuery(symptoms="timeouts", component="orders-db")
    )

    assert [hit.signature_ids for hit in hits.hints] == [["db"]]


async def test_a_search_in_a_project_without_view_is_denied(store):
    await store.add(_signature("billing-1", project="billing", origins=["orders-db"]))

    with pytest.raises(Denied):
        await _reader(store, FakePDP(SHOP)).search(
            BILLING, "incident", SymptomQuery(component="orders-db")
        )
