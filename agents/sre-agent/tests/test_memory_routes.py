# Copyright 2026 The OpenChoreo Authors
# SPDX-License-Identifier: Apache-2.0

"""REST reads of incident memory, authorized with the caller's own token."""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from fastapi import FastAPI

from common.auth.authz_models import Decision, SubjectContext
from common.memory import Ref, Remediation, Signature
from src.api.memory_routes import router as memory_router
from src.auth import require_authn
from src.config import settings

BASE = "/api/v1/memory/signatures"
AT = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)


def _subject():
    return SubjectContext(type="user", entitlementClaim="sub", entitlementValues=["u1"])


def _signature(sig_id: str, **overrides) -> Signature:
    defaults = {
        "id": sig_id,
        "agent": "sre-agent",
        "kind": "incident",
        "namespace": "ns",
        "project": "shop",
        "origins": ["orders-db"],
        "keys": {"alert_rule": "High error rate", "alerting_component": "orders-api"},
        "symptom_text": "orders-api returns 500: too many connections",
        "symptom_embedding": [1.0, 0.0],
        "cause_text": "orders-db max_connections too low",
        "cause_embedding": [0.0, 1.0],
        "embedding_model": "fake-model",
        "remediation": Remediation(
            action="Raise max_connections", target={"name": "orders-db"}, decision="applied"
        ),
        "refs": [
            Ref(
                source="alert",
                alert_id="alert-1",
                report_id=f"report-{sig_id}",
                outcome="remediation_applied",
                by="alice",
                at=AT,
            )
        ],
        "created_at": AT,
        "last_seen_at": AT,
    }
    defaults.update(overrides)
    return Signature(**defaults)


@pytest.fixture
def pdp():
    """The PDP client: allows rcareport:view on project shop only."""

    async def evaluate(request, token):
        return Decision(
            decision=request.action == "rcareport:view"
            and request.resource.hierarchy.project == "shop"
        )

    client = MagicMock()
    client.evaluate = AsyncMock(side_effect=evaluate)
    with patch("src.auth.auth.get_authz_client", return_value=client):
        yield client


@pytest.fixture
async def client(monkeypatch, memory_store, pdp):
    monkeypatch.setattr(settings, "memory_enabled", True)
    app = FastAPI()
    app.include_router(memory_router)
    app.dependency_overrides[require_authn] = _subject
    with (
        patch("src.memory.service.get_memory_store", return_value=memory_store),
        patch("src.memory.service.get_embedder", return_value=None),
    ):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as c:
            yield c


def _checked_projects(pdp) -> list[tuple[str, str, str | None]]:
    return [
        (call.args[0].action, call.args[0].resource.type, call.args[0].resource.hierarchy.project)
        for call in pdp.evaluate.await_args_list
    ]


async def test_a_list_returns_the_projects_signatures_without_embeddings(client, memory_store, pdp):
    await memory_store.add(_signature("shop-1"))
    await memory_store.add(_signature("billing-1", project="billing"))

    resp = await client.get(BASE, params={"namespace": "ns", "project": "shop"})

    assert resp.status_code == 200
    [signature] = resp.json()["signatures"]
    assert signature["id"] == "shop-1"
    assert signature["cause_text"] == "orders-db max_connections too low"
    assert signature["remediation"]["action"] == "Raise max_connections"
    assert signature["refs"][0]["report_id"] == "report-shop-1"
    assert "symptom_embedding" not in signature and "cause_embedding" not in signature
    assert _checked_projects(pdp) == [("rcareport:view", "rcareport", "shop")]


async def test_a_list_passes_its_filters(client, memory_store):
    await memory_store.add(_signature("old", last_seen_at=datetime(2026, 11, 1, tzinfo=UTC)))
    await memory_store.add(
        _signature(
            "new-correct", cause_verdict="correct", last_seen_at=datetime(2026, 12, 5, tzinfo=UTC)
        )
    )
    await memory_store.add(
        _signature(
            "new-other-component",
            cause_verdict="correct",
            origins=["payments-db"],
            keys={},
            last_seen_at=datetime(2026, 12, 5, tzinfo=UTC),
        )
    )

    resp = await client.get(
        BASE,
        params={
            "namespace": "ns",
            "project": "shop",
            "component": "orders-db",
            "since": "2026-12-01T00:00:00Z",
            "cause_verdict": "correct",
        },
    )

    assert [s["id"] for s in resp.json()["signatures"]] == ["new-correct"]


async def test_a_list_in_a_project_without_view_is_forbidden(client):
    resp = await client.get(BASE, params={"namespace": "ns", "project": "billing"})

    assert resp.status_code == 403


@pytest.mark.parametrize(
    "params", [{"project": "shop"}, {"namespace": "ns"}, {"namespace": "ns", "project": ""}]
)
async def test_a_list_without_a_namespace_or_project_is_rejected(client, pdp, params):
    resp = await client.get(BASE, params=params)

    assert resp.status_code == 422
    assert pdp.evaluate.await_count == 0


async def test_a_get_returns_the_signature_with_its_reports(client, memory_store, pdp):
    await memory_store.add(_signature("shop-1"))

    resp = await client.get(f"{BASE}/shop-1")

    assert resp.status_code == 200
    body = resp.json()
    assert body["id"] == "shop-1"
    assert [ref["report_id"] for ref in body["refs"]] == ["report-shop-1"]
    assert _checked_projects(pdp) == [("rcareport:view", "rcareport", "shop")]


async def test_a_get_in_a_project_without_view_is_forbidden(client, memory_store):
    await memory_store.add(_signature("billing-1", project="billing"))

    assert (await client.get(f"{BASE}/billing-1")).status_code == 403


async def test_a_get_of_a_signature_without_a_project_fails_closed(client, memory_store, pdp):
    await memory_store.add(_signature("no-project", project=""))

    resp = await client.get(f"{BASE}/no-project")

    assert resp.status_code == 403
    assert pdp.evaluate.await_count == 0


async def test_a_get_of_an_unknown_signature_is_not_found(client):
    assert (await client.get(f"{BASE}/missing")).status_code == 404


async def test_the_signatures_for_a_report(client, memory_store):
    await memory_store.add(_signature("shop-1"))
    await memory_store.add(_signature("shop-2"))

    resp = await client.get(f"{BASE}/by-report/report-shop-1")

    assert resp.status_code == 200
    assert [s["id"] for s in resp.json()["signatures"]] == ["shop-1"]


async def test_the_signatures_for_a_report_in_a_project_without_view_are_forbidden(
    client, memory_store
):
    await memory_store.add(_signature("billing-1", project="billing"))

    assert (await client.get(f"{BASE}/by-report/report-billing-1")).status_code == 403


async def test_reads_are_not_found_while_memory_is_off(client, monkeypatch):
    monkeypatch.setattr(settings, "memory_enabled", False)

    resp = await client.get(BASE, params={"namespace": "ns", "project": "shop"})

    assert resp.status_code == 404
