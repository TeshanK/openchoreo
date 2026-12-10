# Copyright 2026 The OpenChoreo Authors
# SPDX-License-Identifier: Apache-2.0

"""POST /api/v1/memory/reports/{report_id}/cause: an engineer confirms a report's cause or
marks it wrong, with rcareport:update on the report's project."""

from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from fastapi import FastAPI

from common.auth.authz_models import Decision, SubjectContext
from src.api.memory_routes import router as memory_router
from src.auth import require_authn
from src.config import settings
from src.models.rca_report import NoRootCauseIdentified
from tests.factories import (
    make_alert_context,
    make_finding,
    make_rca_report,
    make_root_cause,
    make_root_cause_identified,
)

URL = "/api/v1/memory/reports/report-1/cause"


def _subject():
    return SubjectContext(type="user", entitlementClaim="sub", entitlementValues=["u1"])


def _stored(result=None, **overrides) -> dict:
    report = make_rca_report(
        alert_context=make_alert_context(component="orders-api", alert_name="High error rate"),
        result=result
        or make_root_cause_identified(
            root_causes=[
                make_root_cause(
                    summary="orders-db hit its connection limit",
                    supporting_findings=[make_finding(component="orders-db")],
                )
            ]
        ),
    ).model_dump(mode="json")
    return {
        "reportId": "report-1",
        "alertId": "alert-1",
        "status": "completed",
        "namespace": "ns",
        "project": "shop",
        "report": report,
        **overrides,
    }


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
def backend():
    backend = MagicMock()
    backend.get_rca_report = AsyncMock(return_value=_stored())
    with patch("src.api.memory_routes.get_report_backend", return_value=backend):
        yield backend


@pytest.fixture
async def client(monkeypatch, memory_store, pdp, backend):
    monkeypatch.setattr(settings, "memory_enabled", True)
    monkeypatch.setattr(settings, "memory_record", True)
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


async def test_marking_a_cause_wrong_with_a_correction_records_both(client, memory_store, pdp):
    resp = await client.post(
        URL,
        json={
            "verdict": "incorrect",
            "root_cause": "pgbouncer pool too small",
            "origin": "pgbouncer",
        },
    )

    assert resp.status_code == 200
    marked, corrected = resp.json()["signatures"]
    assert (marked["cause_verdict"], marked["origins"]) == ("incorrect", ["orders-db"])
    assert (corrected["cause_verdict"], corrected["origins"]) == ("correct", ["pgbouncer"])
    assert "cause_embedding" not in marked
    assert len(await memory_store.by_report("report-1")) == 2
    [check] = pdp.evaluate.await_args_list
    sent = check.args[0]
    assert (sent.action, sent.resource.type, sent.resource.hierarchy.project) == (
        "rcareport:update",
        "rcareport",
        "shop",
    )


async def test_confirming_a_cause_records_it_correct(client):
    resp = await client.post(URL, json={"verdict": "correct"})

    assert resp.status_code == 200
    [confirmed] = resp.json()["signatures"]
    assert confirmed["cause_verdict"] == "correct"
    assert confirmed["remediation"] is None


async def test_view_only_access_is_denied_and_records_nothing(client, memory_store):
    with patch("src.auth.auth.get_authz_client", return_value=_pdp({"rcareport:view"})):
        resp = await client.post(URL, json={"verdict": "incorrect"})

    assert resp.status_code == 403
    assert await memory_store.by_report("report-1") == []


async def test_another_projects_report_is_denied(client, backend, memory_store):
    backend.get_rca_report.return_value = _stored(project="billing")

    resp = await client.post(URL, json={"verdict": "correct"})

    assert resp.status_code == 403
    assert await memory_store.by_report("report-1") == []


async def test_a_report_without_an_identified_root_cause_is_refused(client, backend, memory_store):
    backend.get_rca_report.return_value = _stored(
        result=NoRootCauseIdentified(outcome="insufficient_data", explanation="No telemetry")
    )

    resp = await client.post(URL, json={"verdict": "correct"})

    assert resp.status_code == 409
    assert await memory_store.by_report("report-1") == []


async def test_a_report_still_running_is_refused(client, backend):
    backend.get_rca_report.return_value = _stored(status="pending", report=None)

    resp = await client.post(URL, json={"verdict": "correct"})

    assert resp.status_code == 409


async def test_an_unknown_report_is_not_found(client, backend):
    backend.get_rca_report.return_value = None

    resp = await client.post(URL, json={"verdict": "correct"})

    assert resp.status_code == 404


@pytest.mark.parametrize(
    "body",
    [
        {"verdict": "wrong"},
        {"verdict": "incorrect", "root_cause": "pgbouncer pool too small"},
        {"verdict": "incorrect", "origin": "pgbouncer"},
        {"verdict": "correct", "root_cause": "pgbouncer pool too small", "origin": "pgbouncer"},
    ],
    ids=[
        "unknown-verdict",
        "cause-without-origin",
        "origin-without-cause",
        "correction-on-confirm",
    ],
)
async def test_a_malformed_body_is_refused(client, memory_store, body):
    resp = await client.post(URL, json=body)

    assert resp.status_code == 422
    assert await memory_store.by_report("report-1") == []


async def test_with_memory_off_the_endpoint_is_not_found(client, monkeypatch):
    monkeypatch.setattr(settings, "memory_enabled", False)

    resp = await client.post(URL, json={"verdict": "correct"})

    assert resp.status_code == 404


async def test_with_recording_off_the_endpoint_is_not_found(client, monkeypatch):
    monkeypatch.setattr(settings, "memory_record", False)

    resp = await client.post(URL, json={"verdict": "correct"})

    assert resp.status_code == 404
