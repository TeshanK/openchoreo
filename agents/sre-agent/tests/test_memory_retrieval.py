# Copyright 2026 The OpenChoreo Authors
# SPDX-License-Identifier: Apache-2.0

"""search_by_symptoms and search_by_cause: semantic similarity plus structured boosts, or boosts alone."""

from datetime import UTC, datetime, timedelta

import pytest

from common.memory import (
    CauseQuery,
    MemoryScope,
    Ref,
    Remediation,
    Signature,
    SymptomQuery,
    SymptomWeights,
    hints_view,
    search_by_cause,
    search_by_symptoms,
)
from common.memory.retrieval import SEMANTIC_FLOOR
from tests.factories import FakeEmbedder

AT = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
SHOP = MemoryScope(namespace="ns", project="shop")


def _ref(report_id: str, *, source: str = "alert", at: datetime = AT) -> Ref:
    return Ref(
        source=source,
        alert_id="alert-1" if source == "alert" else None,
        report_id=report_id,
        outcome="remediation_applied",
        by="alice",
        at=at,
    )


def _signature(sig_id: str, **overrides) -> Signature:
    defaults = {
        "id": sig_id,
        "agent": "sre-agent",
        "kind": "incident",
        "namespace": "ns",
        "project": "shop",
        "origins": ["unrelated-origin"],
        "keys": {"alert_rule": "unrelated-rule", "alerting_component": "unrelated-component"},
        "symptom_text": f"symptoms of {sig_id}",
        "cause_text": f"cause of {sig_id}",
        "remediation": Remediation(
            action=f"remediation of {sig_id}", target={"name": "x"}, decision="applied"
        ),
        "refs": [_ref(f"report-{sig_id}")],
        "created_at": AT,
        "last_seen_at": AT,
    }
    defaults.update(overrides)
    return Signature(**defaults)


@pytest.fixture
def store(memory_store):
    return memory_store


async def _ids(store, query: SymptomQuery, scope: MemoryScope = SHOP, embedder=None) -> list[str]:
    hits = await search_by_symptoms(store, scope, "incident", query, embedder=embedder)
    return [sig_id for hit in hits.hints for sig_id in hit.signature_ids]


async def test_a_signature_whose_origin_is_the_query_component_is_returned(store):
    await store.add(_signature("db", origins=["orders-db"]))

    assert await _ids(store, SymptomQuery(symptoms="timeouts", component="orders-db")) == ["db"]


async def test_a_tagged_query_component_matches_the_untagged_origin_and_alerting_component(store):
    # The RCA model writes the portal's entity-link tags into tool arguments too.
    await store.add(_signature("db", origins=["orders-db"]))
    await store.add(_signature("api", keys={"alert_rule": "x", "alerting_component": "orders-api"}))

    assert await _ids(store, SymptomQuery(component="<resource:orders-db>")) == ["db"]
    assert await _ids(store, SymptomQuery(component="<comp:orders-api>")) == ["api"]


async def test_nothing_is_returned_unless_a_boost_key_matches(store):
    await store.add(
        _signature("correct-and-worked", cause_verdict="correct", remediation_result="worked")
    )

    assert await _ids(store, SymptomQuery(symptoms="timeouts", component="orders-api")) == []
    assert await _ids(store, SymptomQuery(symptoms="timeouts")) == []


async def test_origin_outranks_the_alerting_component(store):
    newer = AT + timedelta(hours=1)
    await store.add(
        _signature(
            "alerting",
            keys={"alert_rule": "x", "alerting_component": "orders-api"},
            last_seen_at=newer,
        )
    )
    await store.add(_signature("origin", origins=["orders-api"]))

    assert await _ids(store, SymptomQuery(component="orders-api")) == ["origin", "alerting"]


async def test_the_same_alert_lifts_a_hit(store):
    newer = AT + timedelta(hours=1)
    await store.add(
        _signature(
            "other-alert",
            keys={"alert_rule": "x", "alerting_component": "orders-api"},
            last_seen_at=newer,
        )
    )
    await store.add(
        _signature(
            "same-alert",
            keys={"alert_rule": "High error rate", "alerting_component": "orders-api"},
        )
    )

    query = SymptomQuery(component="orders-api", alert="High error rate")

    assert await _ids(store, query) == ["same-alert", "other-alert"]


async def test_a_correct_cause_and_a_remediation_that_worked_lift_a_hit(store):
    newer = AT + timedelta(hours=1)
    await store.add(_signature("plain", origins=["orders-db"], last_seen_at=newer))
    await store.add(_signature("correct", origins=["orders-db"], cause_verdict="correct"))
    await store.add(
        _signature(
            "correct-and-worked",
            origins=["orders-db"],
            cause_verdict="correct",
            remediation_result="worked",
        )
    )

    assert await _ids(store, SymptomQuery(component="orders-db")) == [
        "correct-and-worked",
        "correct",
        "plain",
    ]


async def test_same_alert_does_not_match_manual_signatures(store):
    await store.add(
        _signature(
            "manual", keys={"alerting_component": "orders-api"}, refs=[_ref("r", source="manual")]
        )
    )

    assert await _ids(store, SymptomQuery(alert="manual-rca-trigger")) == []


async def test_top_three_with_ties_going_to_the_newest(store):
    for hours in range(4):
        await store.add(
            _signature(f"h{hours}", origins=["orders-db"], last_seen_at=AT + timedelta(hours=hours))
        )

    assert await _ids(store, SymptomQuery(component="orders-db")) == ["h3", "h2", "h1"]


async def test_another_projects_signatures_never_return(store):
    await store.add(_signature("other", project="billing", origins=["orders-db"]))
    await store.add(_signature("other-ns", namespace="ns2", origins=["orders-db"]))

    assert await _ids(store, SymptomQuery(component="orders-db")) == []
    assert await _ids(
        store, SymptomQuery(component="orders-db"), MemoryScope(namespace="ns", project="billing")
    ) == ["other"]


async def test_stale_signatures_are_never_returned(store):
    await store.add(_signature("stale", origins=["orders-db"], stale=True))

    assert await _ids(store, SymptomQuery(component="orders-db")) == []


async def test_hit_format(store):
    await store.add(
        _signature(
            "db",
            origins=["orders-db"],
            symptom_text="500s from orders-api: connection refused",
            cause_text="orders-db connection limit reached (orders-db)",
            remediation=Remediation(
                action="Raise max_connections", target={"name": "x"}, decision="dismissed"
            ),
            refs=[
                _ref("report-1", at=AT),
                _ref("report-2", source="manual", at=AT + timedelta(days=2)),
            ],
            last_seen_at=AT + timedelta(days=2),
            body={
                "root_cause": {"summary": "x", "analysis": "y"},
                "evidence": ["orders-db logged `too many connections` at 10:02"],
            },
        )
    )

    [hit] = (
        await search_by_symptoms(store, SHOP, "incident", SymptomQuery(component="orders-db"))
    ).hints

    assert hit.model_dump(mode="json") == {
        "signature_ids": ["db"],
        "score": 0.1,
        "cause_verdict": "unreviewed",
        "reports": {"alert": 1, "manual": 1},
        "last_seen_at": "2026-12-03T10:00:00Z",
        "symptoms": "500s from orders-api: connection refused",
        "root_cause": "orders-db connection limit reached (orders-db)",
        "origins": ["orders-db"],
        "remediations": [
            {"action": "Raise max_connections", "decision": "dismissed", "result": "result unknown"}
        ],
        "cause_outcomes": {"confirmed": 0, "marked_wrong": 0},
        "report_ids": ["report-1", "report-2"],
        "evidence": ["orders-db logged `too many connections` at 10:02"],
    }


def _memory_limit_change(value: str) -> dict:
    return {
        "target_kind": "ReleaseBinding",
        "release_binding": "productcatalog-development",
        "fields": [{"json_pointer": "/spec/resources/limits/memory", "value": value}],
    }


@pytest.mark.parametrize("by", ["symptoms", "cause"])
async def test_a_hint_shows_each_change_its_remediation_was_applied_with_newest_first(store, by):
    def applied(report_id: str, value: str, days: int) -> Ref:
        ref = _ref(report_id, at=AT + timedelta(days=days))
        return ref.model_copy(update={"change": _memory_limit_change(value)})

    await store.add(
        _signature(
            "oom",
            origins=["productcatalog"],
            remediation=Remediation(
                action="Update productcatalog's memory", target={"name": "x"}, decision="applied"
            ),
            remediation_result="worked",
            refs=[
                applied("report-1", "256Mi", 0),
                applied("report-2", "64Mi", 1),
                applied("report-3", "256Mi", 2),
                _ref("report-4", at=AT + timedelta(days=3)),  # from before Refs kept the change
            ],
        )
    )

    if by == "symptoms":
        query = SymptomQuery(component="productcatalog")
        found = await search_by_symptoms(store, SHOP, "incident", query)
    else:
        query = CauseQuery(cause="", origin="productcatalog")
        found = await search_by_cause(store, SHOP, "incident", query)

    view = hints_view(found)
    assert "doesn't say which" in view["note"]
    [hit] = view["hints"]
    assert hit["remediations"] == [
        {
            "action": "Update productcatalog's memory",
            "decision": "applied",
            "result": "worked",
            # 256Mi was applied twice: one entry, with the last time.
            "changes": [
                # Without it, the result would look like it is about the values listed.
                {"change": None, "last_at": "2026-12-04T10:00:00Z"},
                {"change": _memory_limit_change("256Mi"), "last_at": "2026-12-03T10:00:00Z"},
                {"change": _memory_limit_change("64Mi"), "last_at": "2026-12-02T10:00:00Z"},
            ],
        }
    ]


async def test_a_hit_without_recorded_evidence_has_none(store):
    await store.add(_signature("db", origins=["orders-db"]))

    [hit] = (
        await search_by_symptoms(store, SHOP, "incident", SymptomQuery(component="orders-db"))
    ).hints

    assert hit.evidence == []


# ------------------------------------------------------------------ semantic

QUERY = "checkout fails: cannot reach the orders database"
# Unit vectors whose cosine with QUERY_VECTOR is the second name's number.
QUERY_VECTOR = [1.0, 0.0]
SIM_90 = [0.9, 0.43589]
SIM_80 = [0.8, 0.6]
SIM_40 = [0.4, 0.91652]
SIM_30 = [0.3, 0.95394]


@pytest.fixture
def embedder():
    return FakeEmbedder({QUERY: QUERY_VECTOR})


def _embedded(sig_id: str, vector: list[float], **overrides) -> Signature:
    return _signature(
        sig_id, **{"symptom_embedding": vector, "embedding_model": "fake-model", **overrides}
    )


async def test_a_semantic_match_beats_boosts(store, embedder):
    await store.add(_embedded("similar", SIM_90))
    await store.add(
        _embedded(
            "boosted",
            SIM_40,
            origins=["orders-db"],
            keys={"alert_rule": "High error rate", "alerting_component": "orders-db"},
        )
    )

    query = SymptomQuery(symptoms=QUERY, component="orders-db", alert="High error rate")

    assert await _ids(store, query, embedder=embedder) == ["similar", "boosted"]


async def test_a_strong_symptom_match_from_another_alerting_component_still_returns(
    store, embedder
):
    await store.add(
        _embedded(
            "elsewhere",
            SIM_80,
            origins=["payments-db"],
            keys={"alert_rule": "Latency SLO", "alerting_component": "payments-api"},
        )
    )

    query = SymptomQuery(symptoms=QUERY, component="orders-api", alert="High error rate")

    assert await _ids(store, query, embedder=embedder) == ["elsewhere"]


async def test_a_semantic_match_below_the_floor_is_not_returned_even_with_boosts(store, embedder):
    await store.add(
        _embedded(
            "weak",
            SIM_30,
            origins=["orders-db"],
            keys={"alert_rule": "High error rate", "alerting_component": "orders-db"},
            cause_verdict="correct",
            remediation_result="worked",
        )
    )

    query = SymptomQuery(symptoms=QUERY, component="orders-db", alert="High error rate")

    assert await _ids(store, query, embedder=embedder) == []


async def test_the_semantic_score_is_the_similarity_plus_the_boosts(store, embedder):
    await store.add(_embedded("db", SIM_80, origins=["orders-db"], cause_verdict="correct"))

    [hit] = (
        await search_by_symptoms(
            store,
            SHOP,
            "incident",
            SymptomQuery(symptoms=QUERY, component="orders-db"),
            embedder=embedder,
        )
    ).hints

    assert hit.score == pytest.approx(0.95)


async def test_embeddings_from_another_model_are_ranked_by_structured_keys(store, embedder):
    await store.add(_embedded("other-model", SIM_90, embedding_model="old-model"))
    await store.add(
        _embedded("other-model-keyed", SIM_90, embedding_model="old-model", origins=["orders-db"])
    )

    query = SymptomQuery(symptoms=QUERY, component="orders-db")

    assert await _ids(store, query, embedder=embedder) == ["other-model-keyed"]


async def test_a_signature_without_an_embedding_is_ranked_by_structured_keys(store, embedder):
    await store.add(_embedded("similar", SIM_90))
    await store.add(_signature("unembedded", origins=["orders-db"]))
    await store.add(_signature("unembedded-unkeyed"))

    query = SymptomQuery(symptoms=QUERY, component="orders-db")

    assert await _ids(store, query, embedder=embedder) == ["similar", "unembedded"]


@pytest.mark.parametrize("reason", ["no-embedder", "embedding-fails", "no-text"])
async def test_structured_fallback(store, reason):
    await store.add(_embedded("similar-unkeyed", SIM_90))
    await store.add(_embedded("keyed", SIM_30, origins=["orders-db"]))

    query = SymptomQuery(symptoms="" if reason == "no-text" else QUERY, component="orders-db")
    search_embedder = (
        None
        if reason == "no-embedder"
        else FakeEmbedder({QUERY: QUERY_VECTOR}, fail=reason == "embedding-fails")
    )

    assert await _ids(store, query, embedder=search_embedder) == ["keyed"]


def test_starting_weights_and_floor_are_those_of_the_mvp_doc():
    assert SEMANTIC_FLOOR == 0.35
    assert SymptomWeights() == SymptomWeights(
        origin=0.10,
        alerting_component=0.05,
        same_alert=0.05,
        cause_correct=0.05,
        remediation_worked=0.05,
    )


# ------------------------------------------------------------------ by cause

CAUSE = "orders-db hit its connection limit"
# Unit vectors whose cosine with CAUSE_VECTOR is the number in their name. In three
# dimensions so that causes can be equally similar to the query yet unlike each other:
# CAUSE_90 and CAUSE_80 are 0.98 alike (one cause); every other pair is below 0.4.
CAUSE_VECTOR = [1.0, 0.0, 0.0]
CAUSE_90 = [0.9, 0.43589, 0.0]
CAUSE_80 = [0.8, 0.6, 0.0]
CAUSE_40 = [0.4, 0.0, 0.91652]
CAUSE_40_OTHER = [0.4, -0.91652, 0.0]
CAUSE_30 = [0.3, 0.0, 0.95394]


async def _cause_ids(
    store, query: CauseQuery, scope: MemoryScope = SHOP, embedder=None
) -> list[list[str]]:
    hits = await search_by_cause(store, scope, "incident", query, embedder=embedder)
    return [hit.signature_ids for hit in hits.hints]


async def test_a_cause_from_the_query_origin_is_returned_without_embeddings(store):
    await store.add(_signature("db", origins=["orders-db"]))
    await store.add(_signature("elsewhere", origins=["payments-db"]))

    assert await _cause_ids(store, CauseQuery(cause=CAUSE, origin="orders-db")) == [["db"]]


async def test_a_tagged_query_origin_matches_the_untagged_origin(store):
    await store.add(_signature("redis", origins=["redis"]))

    assert await _cause_ids(store, CauseQuery(cause=CAUSE, origin="<resource:redis>")) == [
        ["redis"]
    ]


@pytest.fixture
def cause_embedder():
    return FakeEmbedder({CAUSE: CAUSE_VECTOR})


def _cause_embedded(sig_id: str, vector: list[float], **overrides) -> Signature:
    return _signature(
        sig_id, **{"cause_embedding": vector, "embedding_model": "fake-model", **overrides}
    )


async def test_cause_similarity_ranks_first_and_the_origin_boost_lifts_a_hit(store, cause_embedder):
    await store.add(_cause_embedded("similar", CAUSE_90))
    await store.add(_cause_embedded("less-similar", CAUSE_40))
    await store.add(_cause_embedded("at-origin", CAUSE_40_OTHER, origins=["orders-db"]))

    query = CauseQuery(cause=CAUSE, origin="orders-db")

    assert await _cause_ids(store, query, embedder=cause_embedder) == [
        ["similar"],
        ["at-origin"],
        ["less-similar"],
    ]


async def test_the_cause_score_is_the_similarity_plus_the_origin_boost(store, cause_embedder):
    await store.add(
        _cause_embedded(
            "db",
            CAUSE_80,
            origins=["orders-db"],
            cause_verdict="correct",
            remediation_result="worked",
        )
    )

    [hit] = (
        await search_by_cause(
            store,
            SHOP,
            "incident",
            CauseQuery(cause=CAUSE, origin="orders-db"),
            embedder=cause_embedder,
        )
    ).hints

    assert hit.score == pytest.approx(0.9)


async def test_a_cause_below_the_floor_is_not_returned_even_at_the_origin(store, cause_embedder):
    await store.add(_cause_embedded("weak", CAUSE_30, origins=["orders-db"]))

    query = CauseQuery(cause=CAUSE, origin="orders-db")

    assert await _cause_ids(store, query, embedder=cause_embedder) == []


async def test_cause_search_compares_cause_embeddings_not_symptom_embeddings(store, cause_embedder):
    await store.add(
        _signature(
            "symptoms-alike",
            symptom_embedding=CAUSE_90,
            cause_embedding=CAUSE_30,
            embedding_model="fake-model",
        )
    )

    assert await _cause_ids(store, CauseQuery(cause=CAUSE), embedder=cause_embedder) == []


@pytest.mark.parametrize(
    "reason", ["no-embedder", "embedding-fails", "no-text", "no-cause-embedding", "other-model"]
)
async def test_cause_search_falls_back_to_the_origin_boost(store, reason):
    if reason == "no-cause-embedding":
        await store.add(_signature("similar-unkeyed"))
        await store.add(_signature("keyed", origins=["orders-db"]))
    elif reason == "other-model":
        await store.add(_cause_embedded("similar-unkeyed", CAUSE_90, embedding_model="old-model"))
        await store.add(
            _cause_embedded("keyed", CAUSE_90, embedding_model="old-model", origins=["orders-db"])
        )
    else:
        await store.add(_cause_embedded("similar-unkeyed", CAUSE_90))
        await store.add(_cause_embedded("keyed", CAUSE_30, origins=["orders-db"]))

    query = CauseQuery(cause="" if reason == "no-text" else CAUSE, origin="orders-db")
    search_embedder = (
        None
        if reason == "no-embedder"
        else FakeEmbedder({CAUSE: CAUSE_VECTOR}, fail=reason == "embedding-fails")
    )

    assert await _cause_ids(store, query, embedder=search_embedder) == [["keyed"]]


async def test_cause_search_never_returns_another_projects_or_stale_signatures(
    store, cause_embedder
):
    await store.add(_cause_embedded("other", CAUSE_90, project="billing", origins=["orders-db"]))
    await store.add(_cause_embedded("other-ns", CAUSE_90, namespace="ns2", origins=["orders-db"]))
    await store.add(_cause_embedded("stale", CAUSE_90, origins=["orders-db"], stale=True))

    query = CauseQuery(cause=CAUSE, origin="orders-db")

    assert await _cause_ids(store, query, embedder=cause_embedder) == []
    assert await _cause_ids(
        store, query, MemoryScope(namespace="ns", project="billing"), embedder=cause_embedder
    ) == [["other"]]


def _remediation(action: str, decision: str = "applied") -> Remediation:
    return Remediation(action=action, target={"name": action}, decision=decision)


async def test_signatures_with_the_same_cause_are_one_hit_listing_each_remediation(
    store, cause_embedder
):
    # CAUSE_90 and CAUSE_80 are 0.98 alike: the same cause, worded differently.
    await store.add(
        _cause_embedded(
            "applied",
            CAUSE_90,
            origins=["orders-db"],
            cause_text="orders-db hit its connection limit (Origin: orders-db)",
            remediation=_remediation("Raise max_connections"),
            remediation_result="didnt_work",
            refs=[_ref("report-1")],
        )
    )
    await store.add(
        _cause_embedded(
            "dismissed",
            CAUSE_80,
            origins=["orders-db", "orders-api"],
            remediation=_remediation("Add a connection pooler", "dismissed"),
            refs=[_ref("report-1"), _ref("report-2", source="manual", at=AT + timedelta(days=1))],
            last_seen_at=AT + timedelta(days=1),
        )
    )

    [hit] = (
        await search_by_cause(
            store, SHOP, "incident", CauseQuery(cause=CAUSE), embedder=cause_embedder
        )
    ).hints

    assert hit.model_dump(mode="json") == {
        "signature_ids": ["applied", "dismissed"],
        "score": 0.9,
        "cause_verdict": "unreviewed",
        "reports": {"alert": 1, "manual": 1},
        "last_seen_at": "2026-12-02T10:00:00Z",
        "symptoms": "symptoms of applied",
        "root_cause": "orders-db hit its connection limit (Origin: orders-db)",
        "origins": ["orders-db", "orders-api"],
        "remediations": [
            {"action": "Raise max_connections", "decision": "applied", "result": "didn't work"},
            {
                "action": "Add a connection pooler",
                "decision": "dismissed",
                "result": "result unknown",
            },
        ],
        "cause_outcomes": {"confirmed": 0, "marked_wrong": 0},
        "report_ids": ["report-1", "report-2"],
        "evidence": [],
    }


async def test_different_causes_are_separate_hits_and_k_counts_hits(store, cause_embedder):
    await store.add(_cause_embedded("a1", CAUSE_90))
    await store.add(_cause_embedded("a2", CAUSE_80))
    await store.add(_cause_embedded("b", CAUSE_40))
    await store.add(_cause_embedded("c", CAUSE_40_OTHER))

    hits = await search_by_cause(
        store, SHOP, "incident", CauseQuery(cause=CAUSE), top_k=2, embedder=cause_embedder
    )

    assert [hit.signature_ids for hit in hits.hints] == [["a1", "a2"], ["b"]]


async def test_without_embeddings_signatures_with_the_same_cause_text_are_one_hit(store):
    await store.add(_signature("a", origins=["orders-db"], cause_text="Pool exhausted (orders-db)"))
    await store.add(
        _signature(
            "b",
            origins=["orders-db"],
            cause_text="  pool   EXHAUSTED (orders-db) ",
            last_seen_at=AT - timedelta(hours=1),
        )
    )
    await store.add(
        _signature(
            "c",
            origins=["orders-db"],
            cause_text="Disk full (orders-db)",
            last_seen_at=AT - timedelta(hours=2),
        )
    )

    query = CauseQuery(cause=CAUSE, origin="orders-db")

    assert await _cause_ids(store, query) == [["a", "b"], ["c"]]


async def test_causes_078_alike_are_one_hit_and_059_alike_are_not(store, cause_embedder):
    # As seen on the cluster: one cause worded by two reports was 0.78 alike; unrelated ones 0.59.
    await store.add(_cause_embedded("x", CAUSE_90))
    await store.add(_cause_embedded("y", [0.6, 0.55057, 0.58040]))  # 0.78 like x
    await store.add(
        _cause_embedded("z", [0.6, 0.11471, 0.79174], last_seen_at=AT - timedelta(hours=1))
    )  # 0.59 like x

    assert await _cause_ids(store, CauseQuery(cause=CAUSE), embedder=cause_embedder) == [
        ["x", "y"],
        ["z"],
    ]


# ------------------------------------------------------------------ ruled out


def _cause_ref(report_id: str, outcome: str) -> Ref:
    return Ref(
        source="alert", alert_id="alert-1", report_id=report_id, outcome=outcome, by="bob", at=AT
    )


async def test_a_cause_marked_wrong_comes_back_only_as_ruled_out(store):
    await store.add(_signature("wrong", origins=["orders-db"], cause_verdict="incorrect"))
    await store.add(_signature("candidate", origins=["orders-db"]))

    result = await search_by_symptoms(store, SHOP, "incident", SymptomQuery(component="orders-db"))

    assert [hit.signature_ids for hit in result.hints] == [["candidate"]]
    assert [hit.signature_ids for hit in result.ruled_out] == [["wrong"]]


async def test_search_by_cause_returns_a_cause_marked_wrong_only_as_ruled_out(store):
    await store.add(_signature("wrong", origins=["orders-db"], cause_verdict="incorrect"))

    result = await search_by_cause(
        store, SHOP, "incident", CauseQuery(cause=CAUSE, origin="orders-db")
    )

    assert result.hints == []
    assert [hit.signature_ids for hit in result.ruled_out] == [["wrong"]]


async def test_a_disputed_cause_stays_a_candidate_with_how_many_reports_said_each(store):
    refs = [
        _cause_ref("report-1", "cause_confirmed"),
        _cause_ref("report-2", "cause_marked_wrong"),
        _cause_ref("report-3", "cause_marked_wrong"),
    ]
    await store.add(_signature("split", origins=["orders-db"], cause_verdict="disputed", refs=refs))

    result = await search_by_symptoms(store, SHOP, "incident", SymptomQuery(component="orders-db"))

    [hit] = result.hints
    assert hit.cause_verdict == "disputed"
    assert hit.cause_outcomes == {"confirmed": 1, "marked_wrong": 2}
    assert result.ruled_out == []
