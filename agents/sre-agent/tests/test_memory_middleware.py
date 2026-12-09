# Copyright 2026 The OpenChoreo Authors
# SPDX-License-Identifier: Apache-2.0

"""MemoryMiddleware's search tool, called as the model calls it."""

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


def _search_tool(store: MemoryStore, project: str = "shop"):
    middleware = MemoryMiddleware(
        store, MemoryScope(namespace="ns", project=project), kind="incident", top_k=3
    )
    [tool] = [t for t in middleware.tools if t.name == "search_by_symptoms"]
    return tool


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
