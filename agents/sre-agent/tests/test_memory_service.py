# Copyright 2026 The OpenChoreo Authors
# SPDX-License-Identifier: Apache-2.0

"""The SRE agent's memory service: the embedder from config, and recall across wordings."""

import json
from unittest.mock import patch

import pytest

from src.config import settings
from src.helpers import AlertScope
from src.memory import service
from src.memory.service import (
    get_embedder,
    memory_investigation_middleware,
    record_action_outcomes,
)
from src.models.remediation_result import ActionStatus
from tests.factories import (
    FakeEmbedder,
    make_alert_context,
    make_rca_report,
    make_remediation_action,
)


@pytest.fixture(autouse=True)
def fresh_embedder(monkeypatch):
    """get_embedder caches its embedder; every test builds its own from config."""
    monkeypatch.setattr(service, "_embedder", None)


# ------------------------------------------------------------------ embedder


def test_no_embedding_model_means_no_embedder(monkeypatch):
    monkeypatch.setattr(settings, "memory_embedding_model", "")

    assert get_embedder() is None


def test_the_embedder_uses_the_configured_model_and_endpoint(monkeypatch):
    monkeypatch.setattr(settings, "memory_embedding_model", "text-embedding-3-small")
    monkeypatch.setattr(settings, "memory_embedding_api_key", "embed-key")
    monkeypatch.setattr(settings, "memory_embedding_base_url", "http://embeddings:8000/v1")
    monkeypatch.setattr(settings, "rca_llm_base_url", "http://gateway/v1")

    embedder = get_embedder()

    assert embedder.model == "text-embedding-3-small"
    assert embedder.embeddings.openai_api_base == "http://embeddings:8000/v1"
    assert embedder.embeddings.openai_api_key.get_secret_value() == "embed-key"


def test_the_embedder_defaults_to_the_rca_models_endpoint_and_key(monkeypatch):
    monkeypatch.setattr(settings, "memory_embedding_model", "openai:text-embedding-3-small")
    monkeypatch.setattr(settings, "memory_embedding_api_key", "")
    monkeypatch.setattr(settings, "memory_embedding_base_url", "")
    monkeypatch.setattr(settings, "rca_llm_base_url", "http://gateway/v1")

    embedder = get_embedder()

    assert embedder.model == "text-embedding-3-small"
    assert embedder.embeddings.openai_api_base == "http://gateway/v1"
    assert embedder.embeddings.openai_api_key.get_secret_value() == settings.rca_llm_api_key


def test_an_embedder_that_cannot_be_built_leaves_memory_structured_only(monkeypatch):
    monkeypatch.setattr(settings, "memory_embedding_model", "text-embedding-3-small")

    with patch(
        "src.memory.embedder.openai_compatible_embedder", side_effect=ValueError("bad config")
    ):
        assert get_embedder() is None


# ------------------------------------------------------------------ recall

SCOPE = AlertScope(
    namespace="ns",
    project="p",
    project_uid="proj-uid",
    environment="dev",
    environment_uid="env-uid",
    component="checkout-api",
    component_uid="comp-uid",
)

# Two wordings of the same failure, and the query an Investigation of the second would make.
ORDERS_SYMPTOM = "orders-api returns 500: too many connections to orders-db"
CHECKOUT_SYMPTOM = "checkout requests fail: database connection pool exhausted"
SAME_FAILURE = [1.0, 0.0]


def _stored_report(report_id: str, component: str, alert_name: str, description: str) -> dict:
    report = make_rca_report(
        alert_context=make_alert_context(
            component=component, alert_name=alert_name, alert_description=description
        )
    ).model_dump(mode="json")
    action = make_remediation_action(
        description="Raise max_connections", status=ActionStatus.APPLIED
    )
    report["result"]["recommendations"] = {
        "recommended_actions": [action.model_dump(mode="json")],
        "observability_recommendations": [],
    }
    return {
        "alertId": f"alert-{report_id}",
        "reportId": report_id,
        "namespace": "ns",
        "project": "p",
        "report": report,
    }


@pytest.fixture
def memory_on(monkeypatch, memory_store):
    monkeypatch.setattr(settings, "memory_enabled", True)
    monkeypatch.setattr(settings, "memory_record", True)
    with patch("src.memory.service.get_memory_store", return_value=memory_store):
        yield memory_store


async def _search_from_checkout(embedder) -> list[list[str]]:
    with patch("src.memory.service.get_embedder", return_value=embedder):
        [build] = memory_investigation_middleware()
        middleware = build(SCOPE, "r-checkout")
    [search] = [t for t in middleware.tools if t.name == "search_by_symptoms"]
    result = json.loads(
        await search.ainvoke(
            {"symptoms": CHECKOUT_SYMPTOM, "component": "checkout-api", "alert": "Checkout errors"}
        )
    )
    return [hint["report_ids"] for hint in result["hints"]]


async def test_an_outcome_is_recalled_for_differently_worded_symptoms_elsewhere(memory_on):
    embedder = FakeEmbedder(
        {"too many connections": SAME_FAILURE, "connection pool exhausted": SAME_FAILURE}
    )
    stored = _stored_report("r-orders", "orders-api", "High error rate", ORDERS_SYMPTOM)

    with patch("src.memory.service.get_embedder", return_value=embedder):
        await record_action_outcomes(stored, [0], by="alice")

    assert await _search_from_checkout(embedder) == [["r-orders"]]


async def test_without_embeddings_the_other_wording_is_not_recalled(memory_on):
    stored = _stored_report("r-orders", "orders-api", "High error rate", ORDERS_SYMPTOM)

    with patch("src.memory.service.get_embedder", return_value=None):
        await record_action_outcomes(stored, [0], by="alice")

    assert await _search_from_checkout(None) == []
