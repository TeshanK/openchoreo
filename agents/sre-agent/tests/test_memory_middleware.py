# Copyright 2026 The OpenChoreo Authors
# SPDX-License-Identifier: Apache-2.0

"""MemoryMiddleware's tools, called as the model calls them."""

import json
from datetime import UTC, datetime

import pytest

from common.memory import MemoryMiddleware, MemoryScope, MemoryStore, Ref, Remediation, Signature

AT = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)


def _signature(sig_id: str, project: str) -> Signature:
    return Signature(
        id=sig_id,
        agent="sre-agent",
        kind="incident",
        namespace="ns",
        project=project,
        origins=["orders-db"],
        keys={"alert_rule": "High error rate", "alerting_component": "orders-api"},
        symptom_text="500s from orders-api",
        cause_text="orders-db connection limit reached (orders-db)",
        remediation=Remediation(action="Raise max_connections", target={}, decision="applied"),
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
    await memory_store.add(_signature("shop-sig", "shop"))
    await memory_store.add(_signature("billing-sig", "billing"))
    return memory_store


def _tool(store: MemoryStore, name: str, project: str = "shop"):
    middleware = MemoryMiddleware(
        store,
        MemoryScope(namespace="ns", project=project),
        report_id="report-investigation",
        kind="incident",
        top_k=3,
    )
    [tool] = [t for t in middleware.tools if t.name == name]
    return tool


def _search_tool(store: MemoryStore, project: str = "shop"):
    return _tool(store, "search_by_symptoms", project)


async def test_search_by_symptoms_returns_hints_from_the_runs_project(store):
    tool = _search_tool(store)

    result = json.loads(
        await tool.ainvoke({"symptoms": "connection refused", "component": "orders-db"})
    )

    [hint] = result["hints"]
    assert hint["signature_ids"] == ["shop-sig"]
    assert hint["remediations"] == [
        {"action": "Raise max_connections", "decision": "applied", "result": "result unknown"}
    ]
    assert hint["report_ids"] == ["report-shop-sig"]


async def test_the_model_cannot_pass_a_scope(store):
    tool = _search_tool(store)

    assert set(tool.args) == {"symptoms", "component", "alert"}


async def test_no_matching_signature_gives_no_hints(store):
    tool = _search_tool(store)

    result = json.loads(await tool.ainvoke({"symptoms": "x", "component": "nothing-like-it"}))

    assert result["hints"] == []


async def test_search_by_cause_returns_the_runs_projects_causes_with_their_remediations(store):
    tool = _tool(store, "search_by_cause")

    result = json.loads(
        await tool.ainvoke({"cause": "connection limit reached", "origin": "orders-db"})
    )

    [hint] = result["hints"]
    assert hint["signature_ids"] == ["shop-sig"]
    assert hint["root_cause"] == "orders-db connection limit reached (orders-db)"
    assert hint["remediations"] == [
        {"action": "Raise max_connections", "decision": "applied", "result": "result unknown"}
    ]
    assert "never evidence" in result["note"]


async def test_search_by_cause_takes_no_scope_from_the_model(store):
    tool = _tool(store, "search_by_cause")

    assert set(tool.args) == {"cause", "origin"}


async def test_search_by_cause_in_another_project_sees_only_that_project(store):
    tool = _tool(store, "search_by_cause", project="billing")

    result = json.loads(await tool.ainvoke({"cause": "x", "origin": "orders-db"}))

    assert [h["signature_ids"] for h in result["hints"]] == [["billing-sig"]]


async def test_propose_stale_raises_a_pending_proposal_from_the_investigations_report(store):
    tool = _tool(store, "propose_stale")

    result = json.loads(
        await tool.ainvoke({"signature_id": "shop-sig", "reason": "orders-db no longer exists"})
    )

    [proposal] = await store.pending_proposals(MemoryScope(namespace="ns", project="shop"))
    assert result["proposal_id"] == proposal.id
    assert proposal.signature_ids == ["shop-sig"]
    assert proposal.reason == "orders-db no longer exists"
    assert proposal.raised_by_report == "report-investigation"


async def test_propose_stale_takes_no_scope_or_report_from_the_model(store):
    tool = _tool(store, "propose_stale")

    assert set(tool.args) == {"signature_id", "reason"}


async def test_propose_stale_refuses_another_projects_signature(store):
    tool = _tool(store, "propose_stale")

    result = json.loads(await tool.ainvoke({"signature_id": "billing-sig", "reason": "gone"}))

    assert "error" in result
    assert await store.pending_proposals(MemoryScope(namespace="ns", project="billing")) == []


async def test_search_is_unchanged_while_a_stale_proposal_is_pending(store):
    search = _search_tool(store)
    query = {"symptoms": "connection refused", "component": "orders-db"}
    before = json.loads(await search.ainvoke(query))
    assert [h["signature_ids"] for h in before["hints"]] == [["shop-sig"]]

    await _tool(store, "propose_stale").ainvoke({"signature_id": "shop-sig", "reason": "gone"})

    assert json.loads(await search.ainvoke(query)) == before


async def test_propose_stale_reports_a_store_failure_instead_of_failing_the_investigation(store):
    async def broken(_proposal):
        raise RuntimeError("database is locked")

    store.raise_proposal = broken
    tool = _tool(store, "propose_stale")

    result = json.loads(await tool.ainvoke({"signature_id": "shop-sig", "reason": "gone"}))

    assert "error" in result
