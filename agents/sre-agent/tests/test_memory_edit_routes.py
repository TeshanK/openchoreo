# Copyright 2026 The OpenChoreo Authors
# SPDX-License-Identifier: Apache-2.0

"""POST /api/v1/memory/signatures/{id}/remediation-result and /notes: an engineer sets
whether a Remediation worked or adds a note, with rcareport:update on the Signature's project."""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from fastapi import FastAPI, Request

from common.auth.authz_models import Decision, SubjectContext
from common.memory import Ref, Remediation, Signature
from src.api.memory_routes import router as memory_router
from src.auth import require_authn
from src.config import settings

AT = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
RESULT_URL = "/api/v1/memory/signatures/sig-1/remediation-result"
NOTES_URL = "/api/v1/memory/signatures/sig-1/notes"


def _subject(request: Request):
    request.state.user_sub = "alice"
    return SubjectContext(type="user", entitlementClaim="sub", entitlementValues=["u1"])


def _signature(**overrides) -> Signature:
    defaults = {
        "id": "sig-1",
        "agent": "sre-agent",
        "kind": "incident",
        "namespace": "ns",
        "project": "shop",
        "origins": ["orders-db"],
        "keys": {"alerting_component": "orders-api"},
        "symptom_text": "orders-api returns 500: too many connections",
        "cause_text": "orders-db max_connections too low",
        "symptom_embedding": [1.0, 0.0],
        "cause_embedding": [0.0, 1.0],
        "embedding_model": "fake-model",
        "remediation": Remediation(
            action="Raise max_connections", target={"name": "orders-db"}, decision="applied"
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
        "created_at": AT,
        "last_seen_at": AT,
    }
    defaults.update(overrides)
    return Signature(**defaults)


def _pdp(allowed: set[str]):
    """A PDP allowing these actions on project shop only."""

    async def evaluate(request, token):
        return Decision(
            decision=request.action in allowed and request.resource.hierarchy.project == "shop"
        )

    client = MagicMock()
    client.evaluate = AsyncMock(side_effect=evaluate)
    return client


@pytest.fixture
def pdp():
    client = _pdp({"rcareport:view", "rcareport:update"})
    with patch("src.auth.auth.get_authz_client", return_value=client):
        yield client


@pytest.fixture
async def client(monkeypatch, memory_store, pdp):
    monkeypatch.setattr(settings, "memory_enabled", True)
    monkeypatch.setattr(settings, "memory_record", True)
    app = FastAPI()
    app.include_router(memory_router)
    app.dependency_overrides[require_authn] = _subject
    with patch("src.memory.service.get_memory_store", return_value=memory_store):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as c:
            yield c


def _checked(pdp) -> list[tuple[str, str, str | None]]:
    return [
        (call.args[0].action, call.args[0].resource.type, call.args[0].resource.hierarchy.project)
        for call in pdp.evaluate.await_args_list
    ]


async def test_an_applied_remediation_is_marked_as_having_worked(client, memory_store, pdp):
    await memory_store.add(_signature())

    resp = await client.post(RESULT_URL, json={"result": "worked"})

    assert resp.status_code == 200
    assert resp.json()["remediation_result"] == "worked"
    assert "cause_embedding" not in resp.json()
    assert (await memory_store.get("sig-1")).remediation_result == "worked"
    assert _checked(pdp) == [("rcareport:update", "rcareport", "shop")]


@pytest.mark.parametrize(
    "remediation",
    [
        Remediation(
            action="Raise max_connections", target={"name": "orders-db"}, decision="dismissed"
        ),
        None,
    ],
    ids=["dismissed", "no-remediation"],
)
async def test_a_result_for_a_remediation_not_applied_is_refused(client, memory_store, remediation):
    await memory_store.add(_signature(remediation=remediation))

    resp = await client.post(RESULT_URL, json={"result": "worked"})

    assert resp.status_code == 409
    assert (await memory_store.get("sig-1")).remediation_result == "unknown"


async def test_a_result_with_view_only_access_is_denied(client, memory_store):
    await memory_store.add(_signature())

    with patch("src.auth.auth.get_authz_client", return_value=_pdp({"rcareport:view"})):
        resp = await client.post(RESULT_URL, json={"result": "worked"})

    assert resp.status_code == 403
    assert (await memory_store.get("sig-1")).remediation_result == "unknown"


async def test_a_result_in_another_project_is_denied(client, memory_store):
    await memory_store.add(_signature(project="billing"))

    resp = await client.post(RESULT_URL, json={"result": "worked"})

    assert resp.status_code == 403


async def test_a_result_on_a_signature_without_a_project_fails_closed(client, memory_store, pdp):
    await memory_store.add(_signature(project=""))

    resp = await client.post(RESULT_URL, json={"result": "worked"})

    assert resp.status_code == 403
    assert pdp.evaluate.await_count == 0


async def test_a_result_for_an_unknown_signature_is_not_found(client):
    resp = await client.post(RESULT_URL, json={"result": "worked"})

    assert resp.status_code == 404


@pytest.mark.parametrize("result", ["unknown", "fixed", None])
async def test_a_result_other_than_worked_or_didnt_work_is_refused(client, memory_store, result):
    await memory_store.add(_signature())

    resp = await client.post(RESULT_URL, json={"result": result})

    assert resp.status_code == 422


@pytest.mark.parametrize("setting", ["memory_enabled", "memory_record"])
async def test_with_memory_or_recording_off_the_endpoints_are_not_found(
    client, memory_store, monkeypatch, setting
):
    await memory_store.add(_signature())
    monkeypatch.setattr(settings, setting, False)

    result = await client.post(RESULT_URL, json={"result": "worked"})
    note = await client.post(NOTES_URL, json={"note": "a note"})

    assert (result.status_code, note.status_code) == (404, 404)


async def test_a_note_is_added_by_the_caller(client, memory_store, pdp):
    await memory_store.add(_signature())

    resp = await client.post(NOTES_URL, json={"note": "Raised to 200; watch Friday's peak"})

    assert resp.status_code == 200
    [note] = resp.json()["notes"]
    assert (note["author"], note["text"]) == ("alice", "Raised to 200; watch Friday's peak")
    assert [n.text for n in (await memory_store.get("sig-1")).notes] == [note["text"]]
    assert _checked(pdp) == [("rcareport:update", "rcareport", "shop")]


async def test_a_note_is_returned_on_get(client, memory_store):
    await memory_store.add(_signature())
    await client.post(NOTES_URL, json={"note": "Held through the peak"})

    resp = await client.get("/api/v1/memory/signatures/sig-1")

    assert [note["text"] for note in resp.json()["notes"]] == ["Held through the peak"]


async def test_a_note_with_view_only_access_is_denied(client, memory_store):
    await memory_store.add(_signature())

    with patch("src.auth.auth.get_authz_client", return_value=_pdp({"rcareport:view"})):
        resp = await client.post(NOTES_URL, json={"note": "a note"})

    assert resp.status_code == 403
    assert (await memory_store.get("sig-1")).notes == []


async def test_a_note_for_an_unknown_signature_is_not_found(client):
    resp = await client.post(NOTES_URL, json={"note": "a note"})

    assert resp.status_code == 404


@pytest.mark.parametrize("body", [{"note": ""}, {"note": "  "}, {}, {"text": "a note"}])
async def test_an_empty_note_is_refused(client, memory_store, body):
    await memory_store.add(_signature())

    resp = await client.post(NOTES_URL, json=body)

    assert resp.status_code == 422
