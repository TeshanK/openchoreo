# Copyright 2026 The OpenChoreo Authors
# SPDX-License-Identifier: Apache-2.0

"""Stale Proposals: stored, raised by propose_stale, deduplicated, never crossing projects."""

from datetime import UTC, datetime

import pytest

from common.memory import (
    MemoryScope,
    Proposal,
    ProposalRefused,
    Ref,
    Signature,
    propose_stale,
)

AT = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
SHOP = MemoryScope(namespace="ns", project="shop")


def _signature(sig_id: str, project: str = "shop") -> Signature:
    return Signature(
        id=sig_id,
        agent="sre-agent",
        kind="incident",
        namespace="ns",
        project=project,
        origins=["orders-db"],
        keys={"alerting_component": "orders-api"},
        symptom_text="500s from orders-api",
        cause_text="orders-db connection limit reached (orders-db)",
        refs=[
            Ref(
                source="alert",
                alert_id="a1",
                report_id=f"report-{sig_id}",
                outcome="remediation_applied",
                by="alice",
                at=AT,
            )
        ],
        created_at=AT,
        last_seen_at=AT,
    )


@pytest.fixture
async def store(memory_store):
    await memory_store.add(_signature("shop-sig"))
    await memory_store.add(_signature("billing-sig", project="billing"))
    return memory_store


@pytest.mark.parametrize(
    "proposal",
    [
        Proposal(
            id="prop-1",
            namespace="ns",
            project="shop",
            action="stale",
            signature_ids=["sig-1"],
            reason="orders-db was removed from the project",
            raised_by_report="report-9",
            status="pending",
            created_at=AT,
        ),
        Proposal(
            id="prop-1",
            namespace="ns",
            project="shop",
            action="merge",
            signature_ids=["sig-1", "sig-2"],
            reason="Same cause and Remediation",
            raised_by_report=None,
            status="approved",
            created_at=AT,
            decided_by="alice",
            decided_at=datetime(2026, 12, 2, 9, 30, tzinfo=UTC),
        ),
    ],
    ids=["pending-stale", "approved-merge"],
)
async def test_proposal_round_trips(memory_store, proposal):

    await memory_store.add_proposal(proposal)

    assert await memory_store.get_proposal("prop-1") == proposal


async def test_get_proposal_returns_none_for_unknown_id(memory_store):
    assert await memory_store.get_proposal("missing") is None


async def test_propose_stale_raises_a_pending_proposal_from_the_investigations_report(store):
    proposal = await propose_stale(
        store,
        SHOP,
        kind="incident",
        signature_id="shop-sig",
        reason="orders-db no longer exists",
        report_id="report-9",
        at=AT,
    )

    assert await store.get_proposal(proposal.id) == proposal
    assert proposal.model_dump(exclude={"id"}) == {
        "namespace": "ns",
        "project": "shop",
        "action": "stale",
        "signature_ids": ["shop-sig"],
        "reason": "orders-db no longer exists",
        "raised_by_report": "report-9",
        "status": "pending",
        "created_at": AT,
        "decided_by": None,
        "decided_at": None,
    }


async def test_proposing_the_same_signature_twice_gives_one_pending_proposal_with_both_reasons(
    store,
):
    first = await propose_stale(
        store,
        SHOP,
        kind="incident",
        signature_id="shop-sig",
        reason="orders-db no longer exists",
        report_id="report-9",
        at=AT,
    )

    second = await propose_stale(
        store,
        SHOP,
        kind="incident",
        signature_id="shop-sig",
        reason="max_connections is no longer set on orders-db",
        report_id="report-10",
    )

    assert second.id == first.id
    stored = await store.get_proposal(first.id)
    assert stored.reason == (
        "orders-db no longer exists\nmax_connections is no longer set on orders-db"
    )
    assert stored.raised_by_report == "report-9"
    assert stored.status == "pending"
    assert await store.pending_proposals(SHOP) == [stored]


@pytest.mark.parametrize("signature_id", ["billing-sig", "no-such-sig"])
async def test_a_signature_outside_the_investigations_project_cannot_be_proposed(
    store, signature_id
):
    with pytest.raises(ProposalRefused):
        await propose_stale(
            store,
            SHOP,
            kind="incident",
            signature_id=signature_id,
            reason="gone",
            report_id="report-9",
        )

    assert await store.pending_proposals(SHOP) == []
    assert await store.pending_proposals(MemoryScope(namespace="ns", project="billing")) == []
