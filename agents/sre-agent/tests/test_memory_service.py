# Copyright 2026 The OpenChoreo Authors
# SPDX-License-Identifier: Apache-2.0

"""The SRE agent's memory service: the embedder from config, recording and recall."""

import json
from unittest.mock import patch

import pytest

from common.memory import MemoryScope, search_by_cause
from src.config import settings
from src.helpers import AlertScope
from src.memory import service
from src.memory.service import (
    cause_hints,
    get_embedder,
    memory_investigation_middleware,
    record_action_outcomes,
    record_cause,
)
from src.models.rca_report import NoRootCauseIdentified, RootCauseWithMemory
from src.models.remediation_result import ActionStatus
from tests.factories import (
    FakeEmbedder,
    make_alert_context,
    make_finding,
    make_rca_report,
    make_remediation_action,
    make_root_cause,
    make_root_cause_identified,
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


def _stored_report(
    report_id: str,
    component: str,
    alert_name: str,
    description: str,
    *,
    origin: str = "my-service",
    victims: tuple[str, ...] = (),
    cause: str = "Memory limit too low",
    alert_id: str | None = None,
) -> dict:
    findings = [make_finding(component=c) for c in (*victims, origin)]
    report = make_rca_report(
        alert_context=make_alert_context(
            component=component, alert_name=alert_name, alert_description=description
        ),
        result=make_root_cause_identified(
            root_causes=[make_root_cause(summary=cause, supporting_findings=findings)]
        ),
    ).model_dump(mode="json")
    action = make_remediation_action(
        description="Raise max_connections", status=ActionStatus.APPLIED
    )
    report["result"]["recommendations"] = {
        "recommended_actions": [action.model_dump(mode="json")],
        "observability_recommendations": [],
    }
    return {
        "alertId": alert_id or f"alert-{report_id}",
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


# ------------------------------------------------------------------ matching


async def _record(*stored: dict) -> None:
    with patch("src.memory.service.get_embedder", return_value=None):
        for report in stored:
            await record_action_outcomes(report, [0], by="alice")


async def _report_ids_by_signature(store) -> list[list[str]]:
    signatures = await store.candidates(MemoryScope(namespace="ns", project="p"), "incident")
    return sorted([ref.report_id for ref in s.refs] for s in signatures)


async def test_the_same_origin_cause_and_remediation_twice_is_one_signature_and_a_decoy_another(
    memory_on,
):
    await _record(
        _stored_report("r-1", "orders-api", "High error rate", "500s", origin="orders-db"),
        _stored_report("r-2", "orders-api", "High error rate", "500s", origin="orders-db"),
        _stored_report("r-decoy", "orders-api", "High error rate", "500s", origin="payments-db"),
    )

    assert await _report_ids_by_signature(memory_on) == [["r-1", "r-2"], ["r-decoy"]]


async def test_two_failures_sharing_only_the_alerting_component_are_two_signatures(memory_on):
    # orders-api alerted both times and had findings both times, but is only their victim.
    embedder = FakeEmbedder({"Connections refused": SAME_FAILURE})
    with patch("src.memory.service.get_embedder", return_value=embedder):
        for report_id, origin in (("r-1", "orders-db"), ("r-2", "payments-db")):
            stored = _stored_report(
                report_id,
                "orders-api",
                "High error rate",
                "500s",
                origin=origin,
                victims=("orders-api",),
                cause="Connections refused",
            )
            await record_action_outcomes(stored, [0], by="alice")

    assert await _report_ids_by_signature(memory_on) == [["r-1"], ["r-2"]]


async def test_a_different_cause_at_the_same_origin_is_a_new_signature(memory_on):
    await _record(
        _stored_report("r-1", "orders-api", "High error rate", "500s", cause="Pool exhausted"),
        _stored_report("r-2", "orders-api", "High error rate", "500s", cause="Disk is full"),
    )

    assert await _report_ids_by_signature(memory_on) == [["r-1"], ["r-2"]]


async def test_a_remediation_joins_the_signature_its_investigation_confirmed_as_a_hint(
    memory_on,
):
    await _record(_stored_report("r-1", "orders-api", "High error rate", "500s", cause="Pool"))
    [first] = await memory_on.by_report("r-1")
    later = _stored_report("r-2", "orders-api", "High error rate", "500s", cause="Crash-looping")
    later["report"]["memory_hints"] = [
        {"signature_ids": [first.id], "verdict": "confirmed", "note": "same pool limit"}
    ]

    await _record(later)

    assert await _report_ids_by_signature(memory_on) == [["r-1", "r-2"]]


async def test_two_manual_rcas_never_match_on_their_synthetic_alert(memory_on):
    await _record(
        _stored_report(
            "r-1", "orders-api", "manual-rca-trigger", "Orders are slow", alert_id="manual-1"
        ),
        _stored_report(
            "r-2", "orders-api", "manual-rca-trigger", "Login fails", alert_id="manual-2"
        ),
    )

    assert await _report_ids_by_signature(memory_on) == [["r-1"], ["r-2"]]


# ------------------------------------------------------------------ cause Outcomes


async def _search_symptoms(**query) -> dict:
    with patch("src.memory.service.get_embedder", return_value=None):
        [build] = memory_investigation_middleware()
        middleware = build(SCOPE, "r-next")
    [search] = [t for t in middleware.tools if t.name == "search_by_symptoms"]
    return json.loads(await search.ainvoke(query))


async def test_a_cause_marked_wrong_is_seen_next_time_only_as_ruled_out_and_the_correction_as_a_candidate(
    memory_on,
):
    stored = _stored_report(
        "r-orders", "orders-api", "High error rate", ORDERS_SYMPTOM, origin="orders-db"
    )
    with patch("src.memory.service.get_embedder", return_value=None):
        await record_action_outcomes(stored, [0], by="alice")
        await record_cause(
            stored, "incorrect", by="bob", root_cause="pgbouncer pool too small", origin="orders-db"
        )

    result = await _search_symptoms(
        symptoms=ORDERS_SYMPTOM, component="orders-db", alert="High error rate"
    )

    [candidate] = result["hints"]
    assert candidate["root_cause"] == "pgbouncer pool too small (Origin: orders-db)"
    assert candidate["cause_verdict"] == "correct"
    [ruled_out] = result["ruled_out"]
    assert ruled_out["root_cause"] == "Memory limit too low (Origin: orders-db)"
    assert ruled_out["cause_verdict"] == "incorrect"
    assert "ruled_out" in result["note"]


async def test_a_cause_outcome_on_a_report_without_a_root_cause_is_refused(memory_on):
    stored = _stored_report("r-orders", "orders-api", "High error rate", ORDERS_SYMPTOM)
    stored["report"]["result"] = {
        "type": "no_root_cause_identified",
        "outcome": "insufficient_data",
        "explanation": "No telemetry",
    }

    with pytest.raises(service.NotRecordable):
        await record_cause(stored, "correct", by="bob")


# ------------------------------------------------------------------ cause Hints


def _report_with_causes(*causes: tuple[str, list[str]]):
    root_causes = [
        RootCauseWithMemory(**make_root_cause(summary=summary).model_dump(), origins=origins)
        for summary, origins in causes
    ]
    return make_rca_report(result=make_root_cause_identified(root_causes=root_causes))


def _report_with_cause():
    return _report_with_causes(("Memory limit too low", ["<resource:redis>"]))


def _search_failing_for(cause: str):
    """search_by_cause, failing for one cause as an unreachable store would."""

    async def search(store, scope, kind, query, **kwargs):
        if query.cause == cause:
            raise RuntimeError("db down")
        return await search_by_cause(store, scope, kind, query, **kwargs)

    return search


async def test_cause_hints_show_the_past_remediations_for_the_reports_root_cause(memory_on):
    await _record(_stored_report("r-old", "orders-api", "High error rate", "500s", origin="redis"))

    with patch("src.memory.service.get_embedder", return_value=None):
        [for_cause] = await cause_hints(SCOPE, _report_with_cause())

    assert for_cause["root_cause"] == "Memory limit too low"
    # untagged, as the Hints' origins are, so the two compare as written
    assert for_cause["origins"] == ["redis"]
    [hint] = for_cause["hints"]
    assert hint["origins"] == ["redis"]
    assert hint["report_ids"] == ["r-old"]
    assert [(r["action"], r["decision"]) for r in hint["remediations"]] == [
        ("Raise max_connections", "applied")
    ]


async def test_cause_hints_are_empty_with_memory_off(monkeypatch, memory_store):
    monkeypatch.setattr(settings, "memory_enabled", False)

    with patch("src.memory.service.get_memory_store", return_value=memory_store):
        assert await cause_hints(SCOPE, _report_with_cause()) == []


async def test_cause_hints_are_empty_without_an_identified_root_cause(memory_on):
    report = make_rca_report(
        result=NoRootCauseIdentified(outcome="insufficient_data", explanation="No telemetry")
    )

    assert await cause_hints(SCOPE, report) == []


async def test_cause_hints_leave_out_a_root_cause_memory_has_nothing_for(memory_on):
    await _record(_stored_report("r-old", "orders-api", "High error rate", "500s", origin="redis"))
    report = _report_with_causes(
        ("Memory limit too low", ["<resource:redis>"]), ("Bad deploy", ["<comp:payments>"])
    )

    with patch("src.memory.service.get_embedder", return_value=None):
        found = await cause_hints(SCOPE, report)

    assert [c["root_cause"] for c in found] == ["Memory limit too low"]


async def test_cause_hints_keep_what_was_found_when_the_search_fails_for_another_root_cause(
    memory_on,
):
    await _record(_stored_report("r-old", "orders-api", "High error rate", "500s", origin="redis"))
    report = _report_with_causes(
        ("Bad deploy", ["<comp:payments>"]), ("Memory limit too low", ["<resource:redis>"])
    )

    with (
        patch("src.memory.service.get_embedder", return_value=None),
        patch("src.memory.service.search_by_cause", _search_failing_for("Bad deploy")),
    ):
        found = await cause_hints(SCOPE, report)

    assert [c["root_cause"] for c in found] == ["Memory limit too low"]


async def test_cause_hints_are_empty_when_memory_search_fails(memory_on):
    await _record(_stored_report("r-old", "orders-api", "High error rate", "500s", origin="redis"))

    with (
        patch("src.memory.service.get_embedder", return_value=None),
        patch("src.memory.service.search_by_cause", _search_failing_for("Memory limit too low")),
    ):
        assert await cause_hints(SCOPE, _report_with_cause()) == []
