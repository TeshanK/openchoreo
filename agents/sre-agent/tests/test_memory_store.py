# Copyright 2026 The OpenChoreo Authors
# SPDX-License-Identifier: Apache-2.0

"""MemoryStore on in-memory SQLite."""

from datetime import UTC, datetime

import pytest

from common.memory import Ref, Remediation, Signature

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
