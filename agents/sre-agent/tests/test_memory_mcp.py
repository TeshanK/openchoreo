# Copyright 2026 The OpenChoreo Authors
# SPDX-License-Identifier: Apache-2.0

"""MCP tools reading incident memory, authorized with the caller's own token."""

import json
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from mcp.server.fastmcp.exceptions import ToolError

from common.auth.authz_models import Decision, SubjectContext
from common.memory import Ref, Remediation, Signature
from src import mcp_server as mcp_module
from src.config import settings
from tests.factories import FakeEmbedder

AT = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)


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
    """The PDP client: allows the actions in its `allowed` (rcareport:view at first) on
    project shop only."""

    async def evaluate(request, token):
        return Decision(
            decision=request.action in client.allowed
            and request.resource.hierarchy.project == "shop"
        )

    client = MagicMock()
    client.allowed = {"rcareport:view"}
    client.evaluate = AsyncMock(side_effect=evaluate)
    with patch("src.mcp_server.get_authz_client", return_value=client):
        yield client


@pytest.fixture
def embedder():
    return FakeEmbedder({"connection pool exhausted": [1.0, 0.0]})


@pytest.fixture(autouse=True)
def memory_on(monkeypatch, memory_store, pdp, embedder):
    monkeypatch.setattr(settings, "memory_enabled", True)
    monkeypatch.setattr(settings, "memory_record", True)
    subject = mcp_module._subject_ctx.set(
        SubjectContext(type="user", entitlementClaim="sub", entitlementValues=["u1"])
    )
    token = mcp_module._token_ctx.set("user-token")
    with (
        patch("src.memory.service.get_memory_store", return_value=memory_store),
        patch("src.memory.service.get_embedder", return_value=embedder),
    ):
        yield memory_store
    mcp_module._token_ctx.reset(token)
    mcp_module._subject_ctx.reset(subject)


async def _call(tool: str, **arguments) -> dict:
    content = await mcp_module.mcp_server.call_tool(tool, arguments)
    if isinstance(content, tuple):  # (content blocks, structured result)
        content = content[0]
    return json.loads(content[0].text)


def _checked(pdp) -> list[tuple[str, str | None]]:
    return [
        (call.args[0].action, call.args[0].resource.hierarchy.project)
        for call in pdp.evaluate.await_args_list
    ]


async def test_list_incident_signatures_returns_the_projects_signatures(memory_on, pdp):
    await memory_on.add(_signature("shop-1"))
    await memory_on.add(_signature("billing-1", project="billing"))

    result = await _call("list_incident_signatures", namespace="ns", project="shop")

    [signature] = result["signatures"]
    assert signature["id"] == "shop-1"
    assert signature["refs"][0]["report_id"] == "report-shop-1"
    assert "symptom_embedding" not in signature
    assert _checked(pdp) == [("rcareport:view", "shop")]


async def test_list_incident_signatures_in_a_project_without_view_is_forbidden(memory_on):
    with pytest.raises(ToolError, match="FORBIDDEN"):
        await _call("list_incident_signatures", namespace="ns", project="billing")


@pytest.mark.parametrize("tool", ["list_incident_signatures", "search_incident_signatures"])
@pytest.mark.parametrize(
    "scope", [{"project": "shop"}, {"namespace": "ns"}, {"namespace": "ns", "project": ""}]
)
async def test_a_list_or_search_without_a_namespace_or_project_is_rejected(
    memory_on, pdp, tool, scope
):
    arguments = dict(scope, query="timeouts") if tool == "search_incident_signatures" else scope

    with pytest.raises(ToolError, match="validation error"):
        await _call(tool, **arguments)
    assert pdp.evaluate.await_count == 0


async def test_get_incident_signature_is_checked_on_its_project(memory_on, pdp):
    await memory_on.add(_signature("shop-1"))

    result = await _call("get_incident_signature", signature_id="shop-1")

    assert result["id"] == "shop-1"
    assert _checked(pdp) == [("rcareport:view", "shop")]


async def test_get_incident_signature_in_a_project_without_view_is_forbidden(memory_on):
    await memory_on.add(_signature("billing-1", project="billing"))

    with pytest.raises(ToolError, match="FORBIDDEN"):
        await _call("get_incident_signature", signature_id="billing-1")


async def test_get_incident_signature_without_a_project_fails_closed(memory_on, pdp):
    await memory_on.add(_signature("no-project", project=""))

    with pytest.raises(ToolError, match="FORBIDDEN"):
        await _call("get_incident_signature", signature_id="no-project")
    assert pdp.evaluate.await_count == 0


async def test_get_incident_signature_of_an_unknown_signature_is_not_found(memory_on):
    with pytest.raises(ToolError, match="not found"):
        await _call("get_incident_signature", signature_id="missing")


async def test_search_incident_signatures_finds_differently_worded_symptoms(memory_on, pdp):
    await memory_on.add(_signature("pool"))
    await memory_on.add(
        _signature("oom", symptom_text="container OOMKilled", symptom_embedding=[0.0, 1.0])
    )

    result = await _call(
        "search_incident_signatures",
        namespace="ns",
        project="shop",
        query="checkout: connection pool exhausted",
    )

    assert [hint["signature_ids"] for hint in result["hints"]] == [["pool"]]
    assert result["hints"][0]["remediations"] == [
        {"action": "Raise max_connections", "decision": "applied", "result": "result unknown"}
    ]
    assert "never evidence" in result["note"]
    assert _checked(pdp) == [("rcareport:view", "shop")]


async def test_search_incident_signatures_in_a_project_without_view_is_forbidden(memory_on):
    with pytest.raises(ToolError, match="FORBIDDEN"):
        await _call(
            "search_incident_signatures", namespace="ns", project="billing", query="timeouts"
        )


async def test_memory_tools_say_memory_is_off(memory_on, monkeypatch):
    monkeypatch.setattr(settings, "memory_enabled", False)

    with pytest.raises(ToolError, match="not enabled"):
        await _call("list_incident_signatures", namespace="ns", project="shop")


async def test_set_remediation_result_marks_an_applied_remediation(memory_on, pdp):
    pdp.allowed.add("rcareport:update")
    await memory_on.add(_signature("shop-1"))

    result = await _call("set_remediation_result", signature_id="shop-1", result="didnt_work")

    assert result["remediation_result"] == "didnt_work"
    assert "cause_embedding" not in result
    assert (await memory_on.get("shop-1")).remediation_result == "didnt_work"
    assert _checked(pdp) == [("rcareport:update", "shop")]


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
async def test_set_remediation_result_is_refused_for_a_remediation_not_applied(
    memory_on, pdp, remediation
):
    pdp.allowed.add("rcareport:update")
    await memory_on.add(_signature("shop-1", remediation=remediation))

    with pytest.raises(ToolError, match="no applied Remediation"):
        await _call("set_remediation_result", signature_id="shop-1", result="worked")
    assert (await memory_on.get("shop-1")).remediation_result == "unknown"


async def test_set_remediation_result_with_view_only_access_is_forbidden(memory_on):
    await memory_on.add(_signature("shop-1"))

    with pytest.raises(ToolError, match="FORBIDDEN"):
        await _call("set_remediation_result", signature_id="shop-1", result="worked")
    assert (await memory_on.get("shop-1")).remediation_result == "unknown"


async def test_set_remediation_result_without_a_project_fails_closed(memory_on, pdp):
    pdp.allowed.add("rcareport:update")
    await memory_on.add(_signature("no-project", project=""))

    with pytest.raises(ToolError, match="FORBIDDEN"):
        await _call("set_remediation_result", signature_id="no-project", result="worked")
    assert pdp.evaluate.await_count == 0


async def test_set_remediation_result_of_an_unknown_signature_is_not_found(memory_on, pdp):
    pdp.allowed.add("rcareport:update")

    with pytest.raises(ToolError, match="not found"):
        await _call("set_remediation_result", signature_id="missing", result="worked")


async def test_set_remediation_result_other_than_worked_or_didnt_work_is_rejected(memory_on):
    await memory_on.add(_signature("shop-1"))

    with pytest.raises(ToolError, match="validation error"):
        await _call("set_remediation_result", signature_id="shop-1", result="unknown")


async def test_set_remediation_result_says_recording_is_off(memory_on, pdp, monkeypatch):
    pdp.allowed.add("rcareport:update")
    await memory_on.add(_signature("shop-1"))
    monkeypatch.setattr(settings, "memory_record", False)

    with pytest.raises(ToolError, match="not enabled"):
        await _call("set_remediation_result", signature_id="shop-1", result="worked")
