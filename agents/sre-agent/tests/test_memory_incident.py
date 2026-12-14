# Copyright 2026 The OpenChoreo Authors
# SPDX-License-Identifier: Apache-2.0

"""Converter: a stored RCA report plus one of its actions becomes a Signature draft."""

from datetime import UTC, datetime
from typing import Any

from common.memory import Remediation
from src.memory.incident import cause_outcome, confirmed_hints, remediation_outcome
from src.models.rca_report import LogEvidence, LogLevel, LogLine, NoRootCauseIdentified
from src.models.remediation_result import ActionStatus, EnvVarChange, FileChange, ResourceChange
from tests.factories import (
    make_alert_context,
    make_field_change,
    make_finding,
    make_rca_report,
    make_remediation_action,
    make_root_cause,
    make_root_cause_identified,
)

AT = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)


def _log(level: LogLevel, line: str) -> LogEvidence:
    return LogEvidence(
        log_lines=[LogLine(timestamp="2026-06-16T00:01:00+00:00", level=level, log=line)]
    )


def _report(**overrides: Any) -> dict[str, Any]:
    defaults: dict[str, Any] = {
        "alert_context": make_alert_context(
            alert_id="llm-echo-of-the-alert-id",
            alert_name="High error rate",
            alert_description="5xx rate above 5%",
            source_type="metric",
            source_metric="http_errors_total",
            component="orders-api",
        ),
        "result": make_root_cause_identified(
            root_causes=[
                make_root_cause(
                    summary="orders-db hit its connection limit",
                    analysis="Pool exhausted at peak.",
                    supporting_findings=[
                        make_finding(
                            observation="DB refused connections",
                            component="orders-db",
                            evidence=_log(LogLevel.ERROR, "FATAL: too many clients already"),
                        ),
                        make_finding(
                            observation="API logged pool timeouts",
                            component="orders-api",
                            evidence=_log(LogLevel.INFO, "request served"),
                        ),
                    ],
                ),
                make_root_cause(
                    summary="A secondary cause",
                    supporting_findings=[make_finding(component="cache")],
                ),
            ]
        ),
    }
    defaults.update(overrides)
    return make_rca_report(**defaults).model_dump()


def _stored(report: dict[str, Any], *, alert_id: str = "observer-alert-7", actions=None):
    report["result"]["recommendations"] = {
        "recommended_actions": [
            a.model_dump()
            for a in (actions or [make_remediation_action(status=ActionStatus.APPLIED)])
        ],
        "observability_recommendations": [],
    }
    return {
        "reportId": "report-1",
        "alertId": alert_id,
        "status": "completed",
        "namespace": "ns",
        "project": "shop",
        "report": report,
    }


def test_an_applied_action_on_a_root_cause_identified_report_becomes_a_draft():
    draft, ref = remediation_outcome(_stored(_report()), 0, by="alice", at=AT)

    assert draft.agent == "sre-agent"
    assert draft.kind == "incident"
    assert (draft.namespace, draft.project) == ("ns", "shop")
    assert draft.origins == ["orders-db"]
    assert draft.keys == {"alert_rule": "High error rate", "alerting_component": "orders-api"}
    assert draft.cause_text == "orders-db hit its connection limit (Origin: orders-db)"
    assert draft.remediation == Remediation(
        action="Raise the memory limit to 512Mi",
        target={
            "target_kind": "ReleaseBinding",
            "release_binding": "my-service-development",
            "changed": "/spec/componentTypeEnvironmentConfigs/memoryLimit",
        },
        decision="applied",
    )
    assert draft.body["root_cause"] == {
        "summary": "orders-db hit its connection limit",
        "analysis": "Pool exhausted at peak.",
    }
    assert draft.body["evidence"] == ["DB refused connections", "API logged pool timeouts"]
    assert ref.model_dump() == {
        "source": "alert",
        "alert_id": "observer-alert-7",
        "report_id": "report-1",
        "outcome": "remediation_applied",
        "by": "alice",
        "at": AT,
        "change": {
            "target_kind": "ReleaseBinding",
            "release_binding": "my-service-development",
            "fields": [
                {
                    "json_pointer": "/spec/componentTypeEnvironmentConfigs/memoryLimit",
                    "value": "512Mi",
                }
            ],
        },
        "correction": False,
        "withdrawn": False,
    }


def test_symptom_text_is_observations_only():
    draft, _ = remediation_outcome(_stored(_report()), 0, by="alice", at=AT)

    assert draft.symptom_text == (
        "High error rate: 5xx rate above 5%\n"
        "metric: http_errors_total\n"
        "ERROR FATAL: too many clients already"
    )


def test_a_log_line_that_already_names_its_level_is_not_prefixed_again():
    report = _report()
    findings = report["result"]["root_causes"][0]["supporting_findings"]
    findings[0]["evidence"]["log_lines"][0]["log"] = "ERROR invalid config: MAX_DB_CONNECTIONS=0"

    draft, _ = remediation_outcome(_stored(report), 0, by="alice", at=AT)

    assert draft.symptom_text.splitlines()[-1] == "ERROR invalid config: MAX_DB_CONNECTIONS=0"


def test_the_remediation_target_names_every_env_file_and_field_change():
    change = ResourceChange(
        release_binding="orders-api-production",
        env=[EnvVarChange(key="DB_POOL_SIZE", value="50")],
        files=[FileChange(key="config.yaml", mount_path="/etc/orders/", value="pool: 50")],
        fields=[make_field_change(json_pointer="/spec/componentTypeEnvironmentConfigs/replicas")],
    )
    stored = _stored(
        _report(),
        actions=[
            make_remediation_action(
                description="Grow the DB pool", status=ActionStatus.APPLIED, change=change
            )
        ],
    )

    draft, _ = remediation_outcome(stored, 0, by="alice", at=AT)

    assert draft.remediation == Remediation(
        action="Grow the DB pool",
        target={
            "target_kind": "ReleaseBinding",
            "release_binding": "orders-api-production",
            "changed": (
                "/spec/componentTypeEnvironmentConfigs/replicas,"
                "env:DB_POOL_SIZE,"
                "file:/etc/orders/config.yaml"
            ),
        },
        decision="applied",
    )


def test_the_outcome_keeps_every_value_the_action_set():
    change = ResourceChange(
        release_binding="orders-api-production",
        env=[EnvVarChange(key="DB_POOL_SIZE", value="50"), EnvVarChange(key="DB_HOST", value="db")],
        files=[FileChange(key="config.yaml", mount_path="/etc/orders/", value="pool: 50")],
        fields=[
            make_field_change(json_pointer="/spec/traitEnvironmentConfigs/hpa/enabled", value=False)
        ],
    )
    stored = _stored(
        _report(), actions=[make_remediation_action(status=ActionStatus.APPLIED, change=change)]
    )

    _, ref = remediation_outcome(stored, 0, by="alice", at=AT)

    assert ref.change == {
        "target_kind": "ReleaseBinding",
        "release_binding": "orders-api-production",
        "env": [{"key": "DB_HOST", "value": "db"}, {"key": "DB_POOL_SIZE", "value": "50"}],
        "files": [{"key": "config.yaml", "mount_path": "/etc/orders/", "value": "pool: 50"}],
        "fields": [{"json_pointer": "/spec/traitEnvironmentConfigs/hpa/enabled", "value": False}],
    }


def test_a_dismissed_action_records_a_dismissed_remediation():
    stored = _stored(
        _report(), actions=[make_remediation_action(status=ActionStatus.DISMISSED, change=None)]
    )

    draft, ref = remediation_outcome(stored, 0, by="alice", at=AT)

    assert draft.remediation == Remediation(
        action="Raise the memory limit to 512Mi", target={}, decision="dismissed"
    )
    assert ref.outcome == "remediation_dismissed"
    assert ref.change is None


def test_a_manual_rca_is_labelled_manual_without_an_alert_id():
    report = _report(
        alert_context=make_alert_context(
            alert_id="manual-0123456789ab",
            alert_name="manual-rca-trigger",
            alert_description="Checkout is slow",
            component="orders-api",
        )
    )

    draft, ref = remediation_outcome(
        _stored(report, alert_id="manual-0123456789ab"), 0, by="alice", at=AT
    )

    assert (ref.source, ref.alert_id) == ("manual", None)
    assert draft.keys == {"alerting_component": "orders-api"}
    assert draft.symptom_text.splitlines()[0] == "Checkout is slow"


def test_other_results_give_nothing():
    report = _report(
        result=NoRootCauseIdentified(outcome="insufficient_data", explanation="No telemetry")
    )

    assert remediation_outcome(_stored(report), 0, by="alice", at=AT) is None


def test_an_action_that_is_not_applied_or_dismissed_gives_nothing():
    stored = _stored(_report(), actions=[make_remediation_action(status=ActionStatus.REVISED)])

    assert remediation_outcome(stored, 0, by="alice", at=AT) is None


def test_entity_link_tags_are_stripped_from_origins_and_the_alerting_component():
    # The RCA model writes the portal's entity-link tags even in structured fields.
    report = _report(
        alert_context=make_alert_context(
            alert_name="High error rate", component="<comp:orders-api>"
        ),
        result=make_root_cause_identified(
            root_causes=[
                make_root_cause(
                    summary="orders-db hit its connection limit",
                    supporting_findings=[
                        make_finding(component="<resource:orders-db>"),
                        make_finding(component="<comp:orders-api>"),
                        make_finding(component="orders-api"),
                    ],
                )
            ]
        ),
    )

    draft, _ = remediation_outcome(_stored(report), 0, by="alice", at=AT)

    assert draft.origins == ["orders-db"]
    assert draft.keys["alerting_component"] == "orders-api"
    assert draft.cause_text == "orders-db hit its connection limit (Origin: orders-db)"


# ------------------------------------------------------------------ Origins


def test_the_origins_a_root_cause_names_are_the_drafts_origins():
    # The redis memory failure: frontend alerted, cart and redis had findings, redis is the cause.
    report = _report(
        result=make_root_cause_identified(
            root_causes=[
                make_root_cause(
                    summary="redis ran out of memory",
                    supporting_findings=[
                        make_finding(component="frontend"),
                        make_finding(component="cart"),
                        make_finding(component="<resource:redis>"),
                    ],
                )
            ]
        ),
    )
    report["result"]["root_causes"][0]["origins"] = ["<resource:redis>"]

    draft, _ = remediation_outcome(_stored(report), 0, by="alice", at=AT)

    assert draft.origins == ["redis"]
    assert draft.cause_text == "redis ran out of memory (Origin: redis)"


def test_without_named_origins_the_alerting_component_is_not_an_origin_of_a_dependencys_cause():
    # Stored reports from before root causes named their origins.
    draft, _ = remediation_outcome(_stored(_report()), 0, by="alice", at=AT)

    assert draft.origins == ["orders-db"]
    assert draft.cause_text == "orders-db hit its connection limit (Origin: orders-db)"


def test_without_named_origins_the_alerting_component_alone_is_the_origin():
    report = _report(
        result=make_root_cause_identified(
            root_causes=[
                make_root_cause(
                    summary="orders-api leaks memory",
                    supporting_findings=[
                        make_finding(component="<comp:orders-api>"),
                        make_finding(component="orders-api"),
                    ],
                )
            ]
        ),
    )

    draft, _ = remediation_outcome(_stored(report), 0, by="alice", at=AT)

    assert draft.origins == ["orders-api"]


# ------------------------------------------------------------------ cause Outcomes


def test_a_confirmed_cause_is_a_draft_of_the_reports_symptom_and_cause_without_a_remediation():
    stored = _stored(_report())
    applied, _ = remediation_outcome(stored, 0, by="alice", at=AT)

    draft, ref, correction = cause_outcome(stored, "correct", by="bob", at=AT)

    assert draft == applied.model_copy(update={"remediation": None})
    assert ref.model_dump() == {
        "source": "alert",
        "alert_id": "observer-alert-7",
        "report_id": "report-1",
        "outcome": "cause_confirmed",
        "by": "bob",
        "at": AT,
        "change": None,
        "correction": False,
        "withdrawn": False,
    }
    assert correction is None


def test_a_cause_marked_wrong_with_a_correction_drafts_the_corrected_cause():
    stored = _stored(_report())

    draft, ref, correction = cause_outcome(
        stored,
        "incorrect",
        by="bob",
        at=AT,
        root_cause="pgbouncer pool size too small",
        origin="<comp:pgbouncer>",
    )

    assert ref.outcome == "cause_marked_wrong"
    assert correction.origins == ["pgbouncer"]
    assert correction.cause_text == "pgbouncer pool size too small (Origin: pgbouncer)"
    assert correction.body == {"root_cause": {"summary": "pgbouncer pool size too small"}}
    assert correction.remediation is None
    assert (correction.symptom_text, correction.keys) == (draft.symptom_text, draft.keys)


def test_a_cause_outcome_on_another_result_gives_nothing():
    stored = _stored(
        _report(result=NoRootCauseIdentified(outcome="insufficient_data", explanation="None"))
    )

    assert cause_outcome(stored, "correct", by="bob", at=AT) is None


# ------------------------------------------------------------------ stored reports the schema no longer allows


def test_a_stored_report_with_more_recommended_actions_than_the_schema_allows_is_still_recorded():
    # The agent's structured output isn't strict: stored reports were seen with 5 actions.
    actions = [make_remediation_action(status=ActionStatus.SUGGESTED) for _ in range(4)]
    actions.append(make_remediation_action(status=ActionStatus.APPLIED))
    stored = _stored(_report(), actions=actions)

    applied = remediation_outcome(stored, 4, by="alice", at=AT)
    confirmed = cause_outcome(stored, "correct", by="bob", at=AT)

    assert applied is not None and applied[0].origins == ["orders-db"]
    assert confirmed is not None and confirmed[0].cause_text.startswith(
        "orders-db hit its connection limit"
    )


def test_confirmed_hints_are_the_signatures_of_hints_the_investigation_confirmed():
    stored = _stored(_report())
    stored["report"]["memory_hints"] = [
        {"signature_ids": ["sig-a", "sig-b"], "verdict": "confirmed", "note": "same 5Mi limit"},
        {"signature_ids": ["sig-c"], "verdict": "ruled_out", "note": "no OOMKilled"},
        {"signature_ids": ["sig-d"], "verdict": "confirmed", "note": "same events"},
    ]

    assert confirmed_hints(stored) == ["sig-a", "sig-b", "sig-d"]


def test_a_report_without_memory_hints_confirmed_none():
    assert confirmed_hints(_stored(_report())) == []
