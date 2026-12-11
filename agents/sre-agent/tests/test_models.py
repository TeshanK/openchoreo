# Copyright 2026 The OpenChoreo Authors
# SPDX-License-Identifier: Apache-2.0

"""Schema-validation tests for the RCA / remediation / chat models."""

import pytest
from pydantic import ValidationError

from src.models import RCAReport, get_current_utc
from src.models.chat_response import ChatResponse
from src.models.rca_report import (
    HintVerdict,
    LogEvidence,
    LogLevel,
    LogLine,
    MetricEvidence,
    NoRootCauseIdentified,
    RCAReportWithMemory,
    Recommendations,
    RootCauseIdentified,
    TraceEvidence,
    rca_report_model,
)
from src.models.remediation_result import ActionStatus, RemediationAction
from tests.factories import (
    make_finding,
    make_rca_report,
    make_root_cause,
    make_root_cause_identified,
)


def test_get_current_utc_is_timezone_aware():
    now = get_current_utc()
    assert now.tzinfo is not None
    assert now.utcoffset().total_seconds() == 0


def test_base_model_str_lists_fields():
    cr = ChatResponse(message="hi")
    rendered = str(cr)
    assert "message=" in rendered
    assert "actions=" in rendered


def test_chat_response_defaults_actions_to_empty_list():
    assert ChatResponse(message="hi").actions == []


def test_rca_report_round_trips_through_json():
    report = make_rca_report()
    dumped = report.model_dump(mode="json")
    restored = RCAReport.model_validate(dumped)
    assert restored.summary == report.summary
    assert isinstance(restored.result, RootCauseIdentified)


def test_rca_result_discriminator_resolves_no_root_cause():
    report = make_rca_report(
        result={
            "type": "no_root_cause_identified",
            "outcome": "insufficient_data",
            "explanation": "Not enough telemetry to conclude.",
        }
    )
    assert isinstance(report.result, NoRootCauseIdentified)


def test_evidence_discriminator_resolves_each_type():
    log = make_finding(
        evidence=LogEvidence(log_lines=[LogLine(timestamp="t", level=LogLevel.WARN, log="x")])
    )
    metric = make_finding(evidence=MetricEvidence(summary="Avg `85%`"))
    trace = make_finding(evidence=TraceEvidence(trace_id="abc", summary="slow"))
    assert log.evidence.type == "log"
    assert metric.evidence.type == "metric"
    assert trace.evidence.type == "trace"


@pytest.mark.parametrize(
    ("given", "level"),
    [
        ("WARNING", LogLevel.WARN),
        ("warn", LogLevel.WARN),
        ("Normal", LogLevel.INFO),  # Kubernetes event type
        ("NORMAL", LogLevel.INFO),
        ("Warning", LogLevel.WARN),  # Kubernetes event type
        ("information", LogLevel.INFO),
        ("NOTICE", LogLevel.INFO),
        ("err", LogLevel.ERROR),
        ("FATAL", LogLevel.ERROR),
        ("CRITICAL", LogLevel.ERROR),
        ("panic", LogLevel.ERROR),
        ("TRACE", LogLevel.DEBUG),
        (" error ", LogLevel.ERROR),
        ("INFO", LogLevel.INFO),
        ("", LogLevel.UNDEFINED),
        ("chatty", LogLevel.UNDEFINED),
    ],
)
def test_log_line_maps_other_level_names_to_the_known_levels(given, level):
    line = LogLine(timestamp="2026-12-10T07:44:54Z", level=given, log="x")
    assert line.level is level


def test_a_report_with_kubernetes_event_levels_still_validates():
    report = make_rca_report().model_dump(mode="json")
    report["result"]["root_causes"][0]["supporting_findings"][0]["evidence"] = {
        "type": "log",
        "log_lines": [
            {"timestamp": "2026-12-10T07:44:54Z", "level": "Normal", "log": "Pulled image"},
            {"timestamp": "2026-12-10T07:44:55Z", "level": "Warning", "log": "BackOff"},
        ],
    }
    levels = [
        line.level
        for line in RCAReport.model_validate(report)
        .result.root_causes[0]
        .supporting_findings[0]
        .evidence.log_lines
    ]
    assert levels == [LogLevel.INFO, LogLevel.WARN]


def test_the_log_level_schema_still_lists_only_the_known_levels():
    assert LogLine.model_json_schema()["$defs"]["LogLevel"]["enum"] == [
        "ERROR",
        "WARN",
        "INFO",
        "DEBUG",
        "UNDEFINED",
    ]


def test_log_evidence_requires_at_least_one_line():
    with pytest.raises(ValidationError):
        LogEvidence(log_lines=[])


def test_root_cause_requires_supporting_findings():
    with pytest.raises(ValidationError):
        make_root_cause(supporting_findings=[])


def test_root_cause_identified_requires_a_root_cause():
    with pytest.raises(ValidationError):
        make_root_cause_identified(root_causes=[])


def test_recommendations_cap_recommended_actions_at_three():
    from src.models.rca_report import Action

    with pytest.raises(ValidationError):
        Recommendations(recommended_actions=[Action(description=f"a{i}") for i in range(4)])


def test_investigation_path_must_be_non_empty():
    with pytest.raises(ValidationError):
        make_rca_report(investigation_path=[])


def test_remediation_action_change_optional_for_suggested():
    action = RemediationAction(description="just monitor", status=ActionStatus.SUGGESTED)
    assert action.change is None


def test_field_change_accepts_camel_case_alias():
    from src.models.remediation_result import FieldChange

    fc = FieldChange.model_validate({"jsonPointer": "/spec/x", "value": 3})
    assert fc.json_pointer == "/spec/x"
    assert fc.value == 3


def test_file_change_mount_path_alias_round_trips():
    from src.models.remediation_result import FileChange

    fc = FileChange.model_validate({"key": "config.yaml", "mountPath": "/app/", "value": "data"})
    assert fc.mount_path == "/app/"
    assert fc.model_dump(by_alias=True)["mountPath"] == "/app/"


def test_resource_release_binding_accepts_fields_only():
    from src.models.remediation_result import FieldChange, ResourceChange

    change = ResourceChange(
        target_kind="ResourceReleaseBinding",
        release_binding="snip-postgres-development",
        fields=[FieldChange(json_pointer="/spec/resourceTypeEnvironmentConfigs/replicas", value=2)],
    )
    assert change.env == []
    assert change.files == []


def test_resource_release_binding_rejects_env():
    from src.models.remediation_result import EnvVarChange, ResourceChange

    with pytest.raises(ValidationError):
        ResourceChange(
            target_kind="ResourceReleaseBinding",
            release_binding="snip-postgres-development",
            env=[EnvVarChange(key="POSTGRES_DSN", value="x")],
        )


def test_resource_release_binding_rejects_files():
    from src.models.remediation_result import FileChange, ResourceChange

    with pytest.raises(ValidationError):
        ResourceChange(
            target_kind="ResourceReleaseBinding",
            release_binding="snip-postgres-development",
            files=[FileChange(key="config.yaml", mount_path="/app/", value="data")],
        )


def test_resource_release_binding_accepts_valid_postgres_memory_field():
    from src.models.remediation_result import FieldChange, ResourceChange

    change = ResourceChange(
        target_kind="ResourceReleaseBinding",
        release_binding="snip-postgres-development",
        fields=[FieldChange(json_pointer="/spec/resourceTypeEnvironmentConfigs/memory", value="256Mi")],
    )
    assert change.fields[0].json_pointer == "/spec/resourceTypeEnvironmentConfigs/memory"
    assert change.fields[0].value == "256Mi"


def test_release_binding_still_accepts_env_and_files():
    from src.models.remediation_result import EnvVarChange, FileChange, ResourceChange

    change = ResourceChange(
        target_kind="ReleaseBinding",
        release_binding="api-service-development",
        env=[EnvVarChange(key="POSTGRES_DSN", value="x")],
        files=[FileChange(key="config.yaml", mount_path="/app/", value="data")],
    )
    assert change.env[0].key == "POSTGRES_DSN"
    assert change.files[0].mount_path == "/app/"


# ----------------------------------------------------------- memory_hints


def test_a_report_with_memory_records_a_verdict_for_each_hint():
    stored = {
        **make_rca_report().model_dump(mode="json"),
        "memory_hints": [
            {
                "signature_ids": ["sig-1", "sig-5"],
                "verdict": "confirmed",
                "note": "Same pool exhaustion.",
            },
            {
                "signature_ids": ["sig-2"],
                "verdict": "ruled_out",
                "note": "Engineers marked it wrong.",
            },
            {"signature_ids": ["sig-3"], "verdict": "stale", "note": "Origin no longer exists."},
            {"signature_ids": ["sig-4"], "verdict": "not_checked", "note": "Ran out of time."},
        ],
    }

    report = RCAReportWithMemory.model_validate(stored)

    assert [(h.signature_ids, h.verdict) for h in report.memory_hints] == [
        (["sig-1", "sig-5"], HintVerdict.CONFIRMED),
        (["sig-2"], HintVerdict.RULED_OUT),
        (["sig-3"], HintVerdict.STALE),
        (["sig-4"], HintVerdict.NOT_CHECKED),
    ]
    assert report.model_dump(mode="json")["memory_hints"] == stored["memory_hints"]


def test_a_report_with_memory_rejects_an_unknown_verdict():
    with pytest.raises(ValidationError):
        RCAReportWithMemory.model_validate(
            {
                **make_rca_report().model_dump(mode="json"),
                "memory_hints": [{"signature_ids": ["sig-1"], "verdict": "maybe", "note": ""}],
            }
        )


def test_a_memory_hint_names_at_least_one_signature():
    with pytest.raises(ValidationError):
        RCAReportWithMemory.model_validate(
            {
                **make_rca_report().model_dump(mode="json"),
                "memory_hints": [{"signature_ids": [], "verdict": "confirmed", "note": ""}],
            }
        )


def test_an_older_stored_report_without_memory_hints_still_loads():
    older = make_rca_report().model_dump(mode="json")
    assert "memory_hints" not in older

    assert RCAReportWithMemory.model_validate(older).memory_hints == []
    assert RCAReport.model_validate(older).summary == older["summary"]


def test_a_report_with_memory_hints_still_loads_as_a_plain_report():
    stored = {
        **make_rca_report().model_dump(mode="json"),
        "memory_hints": [{"signature_ids": ["sig-1"], "verdict": "confirmed", "note": "x"}],
    }
    assert isinstance(RCAReport.model_validate(stored).result, RootCauseIdentified)


def test_the_report_schema_is_unchanged_with_memory_off():
    assert rca_report_model(memory_enabled=False) is RCAReport
    assert "memory_hints" not in RCAReport.model_json_schema()["properties"]


def test_the_report_schema_asks_for_memory_hints_with_memory_on():
    model = rca_report_model(memory_enabled=True)
    assert model is RCAReportWithMemory
    assert "memory_hints" in model.model_json_schema()["properties"]


def test_the_memory_report_asks_each_root_cause_for_its_origins():
    with_memory = rca_report_model(memory_enabled=True).model_json_schema()["$defs"]
    without = RCAReport.model_json_schema()["$defs"]

    assert "origins" in with_memory["RootCauseWithMemory"]["properties"]
    assert "RootCause" not in with_memory
    assert "origins" not in without["RootCause"]["properties"]


def test_a_stored_report_without_root_cause_origins_still_loads_with_memory():
    older = make_rca_report().model_dump(mode="json")

    report = RCAReportWithMemory.model_validate(older)

    assert report.result.root_causes[0].origins == []


def test_root_cause_origins_load_from_a_memory_report():
    stored = make_rca_report().model_dump(mode="json")
    stored["result"]["root_causes"][0]["origins"] = ["<comp:redis>"]

    assert RCAReportWithMemory.model_validate(stored).result.root_causes[0].origins == [
        "<comp:redis>"
    ]
