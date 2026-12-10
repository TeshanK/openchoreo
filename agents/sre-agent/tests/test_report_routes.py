# Copyright 2026 The OpenChoreo Authors
# SPDX-License-Identifier: Apache-2.0

"""HTTP-level tests for the RCA report list / get / update endpoints."""

from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from common.auth.authz_models import Decision, SubjectContext
from src.api.report_routes import router as report_router
from src.auth import require_authn, require_reports_authz
from src.config import settings
from src.helpers import AlertScope
from src.models.rca_report import NoRootCauseIdentified
from src.models.remediation_result import ActionStatus
from tests.factories import make_rca_report, make_remediation_action

SCOPE = AlertScope(
    namespace="ns",
    project="p",
    project_uid="proj-uid",
    environment="dev",
    environment_uid="env-uid",
)

BASE = "/api/v1/rca-agent/reports"
LIST_QUERY = {
    "project": "p",
    "environment": "dev",
    "namespace": "ns",
    "startTime": "2026-06-01T00:00:00Z",
    "endTime": "2026-06-30T00:00:00Z",
}


def _subject():
    return SubjectContext(type="user", entitlementClaim="sub", entitlementValues=["u1"])


@pytest.fixture
def app():
    application = FastAPI()
    application.include_router(report_router)
    application.dependency_overrides[require_authn] = _subject
    application.dependency_overrides[require_reports_authz] = _subject
    return application


@pytest.fixture(autouse=True)
def _allow_report_authz():
    # get/put authorize via auth.authorize_result (not a dependency), so it can't
    # be overridden via dependency_overrides. Mock the PDP client rather than
    # authorize_result itself, so its real hierarchy-extraction / fail-closed
    # logic still runs. Default to allow.
    client = MagicMock()
    client.evaluate = AsyncMock(return_value=Decision(decision=True))
    with patch("src.auth.auth.get_authz_client", return_value=client):
        yield client


def test_list_returns_aliased_envelope(app):
    backend = MagicMock()
    backend.list_rca_reports = AsyncMock(
        return_value={
            "reports": [
                {
                    "alertId": "a1",
                    "reportId": "r1",
                    "timestamp": "2026-06-10T00:00:00+00:00",
                    "summary": "ok",
                    "status": "completed",
                }
            ],
            "totalCount": 1,
        }
    )

    with (
        patch("src.api.report_routes.resolve_project_scope", AsyncMock(return_value=SCOPE)),
        patch("src.api.report_routes.get_report_backend", return_value=backend),
    ):
        resp = TestClient(app).get(BASE, params=LIST_QUERY)

    assert resp.status_code == 200
    body = resp.json()
    assert body["totalCount"] == 1
    assert body["reports"][0]["reportId"] == "r1"

    call = backend.list_rca_reports.await_args.kwargs
    assert call["project_uid"] == "proj-uid"
    assert call["environment_uid"] == "env-uid"


def _report_doc(**overrides):
    doc = {
        "alertId": "a1",
        "reportId": "r1",
        "@timestamp": "2026-06-10T00:00:00+00:00",
        "status": "completed",
        "namespace": "ns",
        "project": "p",
        "report": {"summary": "done"},
    }
    doc.update(overrides)
    return doc


def test_get_returns_report(app):
    backend = MagicMock()
    backend.get_rca_report = AsyncMock(return_value=_report_doc())
    with patch("src.api.report_routes.get_report_backend", return_value=backend):
        resp = TestClient(app).get(f"{BASE}/r1")

    assert resp.status_code == 200
    assert resp.json()["report"] == {"summary": "done"}


def test_get_returns_404_when_missing(app):
    backend = MagicMock()
    backend.get_rca_report = AsyncMock(return_value=None)
    with patch("src.api.report_routes.get_report_backend", return_value=backend):
        resp = TestClient(app).get(f"{BASE}/nope")
    assert resp.status_code == 404


def test_get_authorizes_against_the_reports_own_project(app, _allow_report_authz):
    backend = MagicMock()
    backend.get_rca_report = AsyncMock(return_value=_report_doc(project="project-a"))
    with patch("src.api.report_routes.get_report_backend", return_value=backend):
        resp = TestClient(app).get(f"{BASE}/r1")

    assert resp.status_code == 200
    sent_request = _allow_report_authz.evaluate.await_args.args[0]
    assert sent_request.resource.hierarchy.project == "project-a"
    assert sent_request.resource.hierarchy.namespace == "ns"


def test_get_denied_when_report_authz_rejects(app, _allow_report_authz):
    backend = MagicMock()
    backend.get_rca_report = AsyncMock(return_value=_report_doc(project="project-a"))
    _allow_report_authz.evaluate = AsyncMock(return_value=Decision(decision=False))
    with patch("src.api.report_routes.get_report_backend", return_value=backend):
        resp = TestClient(app).get(f"{BASE}/r1")

    assert resp.status_code == 403


def test_get_fails_closed_when_report_has_no_project(app):
    backend = MagicMock()
    backend.get_rca_report = AsyncMock(return_value=_report_doc(project=None, namespace=None))
    with patch("src.api.report_routes.get_report_backend", return_value=backend):
        resp = TestClient(app).get(f"{BASE}/r1")
    assert resp.status_code == 403


def test_update_rejects_overlapping_indices(app):
    resp = TestClient(app).put(f"{BASE}/r1", json={"appliedIndices": [0], "dismissedIndices": [0]})
    assert resp.status_code == 400


def test_update_applies_revised_action(app):
    stored = {
        "reportId": "r1",
        "alertId": "a1",
        "status": "completed",
        "namespace": "ns",
        "project": "p",
        "resource": {
            "openchoreo.dev/environment-uid": "env-uid",
            "openchoreo.dev/project-uid": "proj-uid",
        },
        "report": {
            "result": {
                "recommendations": {
                    "recommended_actions": [{"status": "revised", "description": "x"}]
                }
            }
        },
    }
    backend = MagicMock()
    backend.get_rca_report = AsyncMock(return_value=stored)
    backend.upsert_rca_report = AsyncMock()

    with patch("src.api.report_routes.get_report_backend", return_value=backend):
        resp = TestClient(app).put(f"{BASE}/r1", json={"appliedIndices": [0]})

    assert resp.status_code == 200
    backend.upsert_rca_report.assert_awaited_once()
    saved = backend.upsert_rca_report.await_args.kwargs
    actions = saved["report"]["result"]["recommendations"]["recommended_actions"]
    assert actions[0]["status"] == "applied"
    assert saved["project_uid"] == "proj-uid"
    assert saved["namespace"] == "ns"
    assert saved["project"] == "p"


def test_update_denied_when_report_authz_rejects(app, _allow_report_authz):
    stored = {
        "reportId": "r1",
        "alertId": "a1",
        "status": "completed",
        "namespace": "ns",
        "project": "project-a",
        "resource": {},
        "report": {"result": {"recommendations": {"recommended_actions": []}}},
    }
    backend = MagicMock()
    backend.get_rca_report = AsyncMock(return_value=stored)
    backend.upsert_rca_report = AsyncMock()
    _allow_report_authz.evaluate = AsyncMock(return_value=Decision(decision=False))
    with patch("src.api.report_routes.get_report_backend", return_value=backend):
        resp = TestClient(app).put(f"{BASE}/r1", json={"appliedIndices": [0]})

    assert resp.status_code == 403
    backend.upsert_rca_report.assert_not_awaited()


def test_update_returns_404_when_report_missing(app):
    backend = MagicMock()
    backend.get_rca_report = AsyncMock(return_value=None)
    with patch("src.api.report_routes.get_report_backend", return_value=backend):
        resp = TestClient(app).put(f"{BASE}/r1", json={"appliedIndices": [0]})
    assert resp.status_code == 404


def test_update_noop_does_not_upsert(app):
    stored = {
        "reportId": "r1",
        "alertId": "a1",
        "status": "completed",
        "namespace": "ns",
        "project": "p",
        "resource": {},
        "report": {
            "result": {
                "recommendations": {
                    "recommended_actions": [{"status": "applied", "description": "x"}]
                }
            }
        },
    }
    backend = MagicMock()
    backend.get_rca_report = AsyncMock(return_value=stored)
    backend.upsert_rca_report = AsyncMock()

    with patch("src.api.report_routes.get_report_backend", return_value=backend):
        resp = TestClient(app).put(f"{BASE}/r1", json={"appliedIndices": [0]})

    assert resp.status_code == 200
    backend.upsert_rca_report.assert_not_awaited()


# ---------------------------------------------------- memory: recording Outcomes


def _rca_doc(actions: list[ActionStatus], **report_overrides) -> dict:
    report = make_rca_report(**report_overrides).model_dump()
    report["result"]["recommendations"] = {
        "recommended_actions": [
            make_remediation_action(description=f"action {i}", status=status).model_dump()
            for i, status in enumerate(actions)
        ],
        "observability_recommendations": [],
    }
    return _report_doc(report=report, resource={})


@pytest.fixture
def recording_store(monkeypatch, memory_store):
    """Memory and recording on, with Outcomes recorded into an in-memory store."""
    monkeypatch.setattr(settings, "memory_enabled", True)
    monkeypatch.setattr(settings, "memory_record", True)
    with patch("src.memory.service.get_memory_store", return_value=memory_store):
        yield memory_store


async def _put(app, doc: dict, body: dict):
    backend = MagicMock()
    backend.get_rca_report = AsyncMock(return_value=doc)
    backend.upsert_rca_report = AsyncMock()
    with patch("src.api.report_routes.get_report_backend", return_value=backend):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            resp = await client.put(f"{BASE}/r1", json=body)
    return resp, backend


async def test_applied_and_dismissed_actions_each_record_a_signature(app, recording_store):
    doc = _rca_doc([ActionStatus.REVISED, ActionStatus.SUGGESTED])

    resp, _ = await _put(app, doc, {"appliedIndices": [0], "dismissedIndices": [1]})

    assert resp.status_code == 200
    recorded = await recording_store.by_report("r1")
    assert sorted((s.remediation.action, s.remediation.decision) for s in recorded) == [
        ("action 0", "applied"),
        ("action 1", "dismissed"),
    ]
    assert {(s.namespace, s.project) for s in recorded} == {("ns", "p")}


async def test_the_signature_names_the_engineer_not_their_group(app, recording_store):
    async def group_subject(request: Request):
        # Real authn keeps the token's sub on request.state; entitlements may be groups.
        request.state.user_sub = "user-123"
        return SubjectContext(type="user", entitlementClaim="groups", entitlementValues=["admins"])

    app.dependency_overrides[require_authn] = group_subject

    await _put(app, _rca_doc([ActionStatus.REVISED]), {"appliedIndices": [0]})

    [signature] = await recording_store.by_report("r1")
    assert [ref.by for ref in signature.refs] == ["user-123"]


async def test_only_actions_whose_status_changed_are_recorded(app, recording_store):
    doc = _rca_doc([ActionStatus.APPLIED, ActionStatus.REVISED])

    await _put(app, doc, {"appliedIndices": [0, 1]})

    assert [s.remediation.action for s in await recording_store.by_report("r1")] == ["action 1"]


async def test_a_report_without_an_identified_root_cause_records_nothing(app, recording_store):
    doc = _rca_doc(
        [ActionStatus.REVISED],
        result=NoRootCauseIdentified(outcome="insufficient_data", explanation="No telemetry"),
    )

    resp, backend = await _put(app, doc, {"appliedIndices": [0]})

    assert resp.status_code == 200
    backend.upsert_rca_report.assert_awaited_once()
    assert await recording_store.by_report("r1") == []


async def test_the_update_succeeds_when_recording_fails(app, monkeypatch):
    monkeypatch.setattr(settings, "memory_enabled", True)
    monkeypatch.setattr(settings, "memory_record", True)
    broken = MagicMock()
    broken.candidates = AsyncMock(side_effect=RuntimeError("db down"))

    with patch("src.memory.service.get_memory_store", return_value=broken):
        resp, backend = await _put(app, _rca_doc([ActionStatus.REVISED]), {"appliedIndices": [0]})

    assert resp.status_code == 200
    backend.upsert_rca_report.assert_awaited_once()
    broken.candidates.assert_awaited_once()


@pytest.mark.parametrize(
    ("memory_enabled", "memory_record"),
    [(False, True), (True, False)],
    ids=["memory-off", "recording-off"],
)
async def test_memory_off_or_recording_off_leaves_the_update_unchanged(
    app, monkeypatch, memory_enabled, memory_record
):
    monkeypatch.setattr(settings, "memory_enabled", memory_enabled)
    monkeypatch.setattr(settings, "memory_record", memory_record)

    with patch("src.memory.service.get_memory_store") as get_store:
        resp, backend = await _put(app, _rca_doc([ActionStatus.REVISED]), {"appliedIndices": [0]})

    assert resp.status_code == 200
    backend.upsert_rca_report.assert_awaited_once()
    get_store.assert_not_called()
