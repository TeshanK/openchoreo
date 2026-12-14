# Copyright 2026 The OpenChoreo Authors
# SPDX-License-Identifier: Apache-2.0

"""Converter: a stored RCA report and an engineer Outcome on it -> a Signature draft."""

from collections.abc import Iterable
from datetime import datetime
from typing import Any, Literal

from common.memory import KindPermissions, Ref, Remediation, SignatureDraft
from common.memory.models import OutcomeKind
from common.memory.retrieval import ALERT_RULE_KEY, ALERTING_COMPONENT_KEY, entity_name
from src.models.rca_report import (
    LogEvidence,
    LogLevel,
    LogLine,
    ReportAlertContext,
    RootCause,
    RootCauseWithMemory,
)
from src.models.remediation_result import ActionStatus, RemediationAction, ResourceChange

AGENT = "sre-agent"
KIND = "incident"
# Incident memory is guarded like the RCA reports it comes from; no roles of its own.
PERMISSIONS = {
    KIND: KindPermissions(
        resource_type="rcareport", view="rcareport:view", update="rcareport:update"
    )
}

# Manual RCAs (portal assistant) get a locally made alert id; see mcp_server.analyze_runtime_state.
_MANUAL_ALERT_ID_PREFIX = "manual-"
_KEY_LOG_LEVELS = (LogLevel.ERROR, LogLevel.WARN)
_MAX_KEY_LOG_LINES = 5
_MAX_EVIDENCE = 5


def remediation_outcome(
    stored: dict[str, Any], action_index: int, *, by: str, at: datetime
) -> tuple[SignatureDraft, Ref] | None:
    """The draft and Ref for an applied or dismissed recommended action.

    `stored` is the report row as the report backend returns it. Gives None for
    reports without an identified root cause and for actions not applied or dismissed.
    """
    identified = _identified(stored)
    if identified is None:
        return None
    action = RemediationAction.model_validate(
        stored["report"]["result"]["recommendations"]["recommended_actions"][action_index]
    )
    if action.status not in (ActionStatus.APPLIED, ActionStatus.DISMISSED):
        return None

    draft = _report_draft(stored, *identified).model_copy(
        update={
            "remediation": Remediation(
                action=action.description,
                target=_target(action.change),
                decision=action.status.value,
            )
        }
    )
    outcome = f"remediation_{action.status.value}"
    return draft, _ref(stored, outcome, by=by, at=at, change=_change(action.change))


def cause_outcome(
    stored: dict[str, Any],
    verdict: Literal["correct", "incorrect"],
    *,
    by: str,
    at: datetime,
    root_cause: str | None = None,
    origin: str | None = None,
) -> tuple[SignatureDraft, Ref, SignatureDraft | None] | None:
    """The draft and Ref for a report's root cause confirmed or marked wrong.

    The draft is the report's symptom and top root cause, without a Remediation.
    A cause marked wrong with the engineer's root_cause and its origin also gives
    a draft of the same symptom with that corrected cause. Gives None for
    reports without an identified root cause.
    """
    identified = _identified(stored)
    if identified is None:
        return None
    draft = _report_draft(stored, *identified)
    outcome = "cause_confirmed" if verdict == "correct" else "cause_marked_wrong"
    correction = None
    if root_cause and origin:
        origin = entity_name(origin)
        correction = draft.model_copy(
            update={
                "origins": [origin],
                "cause_text": _cause_text(root_cause, [origin]),
                "body": {"root_cause": {"summary": root_cause}},
            }
        )
    return draft, _ref(stored, outcome, by=by, at=at), correction


def confirmed_hints(stored: dict[str, Any]) -> list[str]:
    """The Signatures of the Hints the report's Investigation confirmed (its memory_hints).

    The agent judged that their cause holds for this report, so recording
    matches them as the same cause however differently the cause is worded.
    """
    hints = (stored.get("report") or {}).get("memory_hints") or []
    return [
        signature_id
        for hint in hints
        if hint.get("verdict") == "confirmed"
        for signature_id in hint.get("signature_ids") or []
    ]


def _identified(
    stored: dict[str, Any],
) -> tuple[ReportAlertContext, RootCauseWithMemory] | None:
    """The report's alert and top root cause; None without an identified root cause.

    Only these are read and validated, so a stored report the schema rejects
    elsewhere is still recorded: the agent's structured output isn't strict, and
    reports were stored with more recommended actions than the schema allows.
    """
    report = stored.get("report") or {}
    result = report.get("result") or {}
    if result.get("type") != "root_cause_identified" or not result.get("root_causes"):
        return None
    return (
        ReportAlertContext.model_validate(report["alert_context"]),
        RootCauseWithMemory.model_validate(result["root_causes"][0]),
    )


def _report_draft(
    stored: dict[str, Any], alert: ReportAlertContext, top_cause: RootCauseWithMemory
) -> SignatureDraft:
    """The report's symptom and top root cause, without a Remediation."""
    manual = _is_manual(stored)
    origins = _origins(alert, top_cause)

    keys = {ALERTING_COMPONENT_KEY: entity_name(alert.component)}
    if not manual:
        keys[ALERT_RULE_KEY] = alert.alert_name

    return SignatureDraft(
        agent=AGENT,
        kind=KIND,
        namespace=stored["namespace"],
        project=stored["project"],
        origins=origins,
        keys=keys,
        symptom_text=_symptom_text(alert, top_cause, manual=manual),
        cause_text=_cause_text(top_cause.summary, origins),
        body={
            "root_cause": {"summary": top_cause.summary, "analysis": top_cause.analysis},
            "evidence": [f.observation for f in top_cause.supporting_findings][:_MAX_EVIDENCE],
        },
    )


def _origins(alert: ReportAlertContext, top_cause: RootCauseWithMemory) -> list[str]:
    """Where the cause lives: the origins the root cause names.

    A report from before root causes named them gives its findings'
    components without the alerting component, a victim of a cause in a
    dependency, unless the alerting component is the only one.
    """
    if named := _entity_names(top_cause.origins):
        return named
    found = _entity_names(f.component for f in top_cause.supporting_findings)
    return [name for name in found if name != entity_name(alert.component)] or found


def _entity_names(values: Iterable[str]) -> list[str]:
    """Entity names, untagged, first seen first."""
    return list(dict.fromkeys(entity_name(value) for value in values))


def _ref(
    stored: dict[str, Any],
    outcome: OutcomeKind,
    *,
    by: str,
    at: datetime,
    change: dict[str, Any] | None = None,
) -> Ref:
    manual = _is_manual(stored)
    return Ref(
        source="manual" if manual else "alert",
        # The observer's alert id from the report row, not the LLM's echo in the report.
        alert_id=None if manual else stored["alertId"],
        report_id=stored["reportId"],
        outcome=outcome,
        by=by,
        at=at,
        change=change,
    )


def _is_manual(stored: dict[str, Any]) -> bool:
    return stored["alertId"].startswith(_MANUAL_ALERT_ID_PREFIX)


def _cause_text(summary: str, origins: list[str]) -> str:
    return f"{summary} (Origin: {', '.join(origins)})"


def _symptom_text(alert: ReportAlertContext, top_cause: RootCause, *, manual: bool) -> str:
    """What was seen, never what was concluded: the alert, its source and key log lines."""
    if manual:
        # The synthetic rule name is the same for every manual RCA; the description is the user's.
        lines = [alert.alert_description] if alert.alert_description else []
    else:
        lines = [": ".join(filter(None, [alert.alert_name, alert.alert_description]))]
    if alert.source_query:
        lines.append(f"query: {alert.source_query}")
    if alert.source_metric:
        lines.append(f"metric: {alert.source_metric}")

    log_lines = [
        _with_level(line)
        for finding in top_cause.supporting_findings
        if isinstance(finding.evidence, LogEvidence)
        for line in finding.evidence.log_lines
        if line.level in _KEY_LOG_LEVELS
    ]
    lines.extend(list(dict.fromkeys(log_lines))[:_MAX_KEY_LOG_LINES])
    return "\n".join(lines)


def _with_level(line: LogLine) -> str:
    """The line as logged, prefixed with its level unless it already starts with it."""
    if line.log.upper().startswith(line.level.value):
        return line.log
    return f"{line.level.value} {line.log}"


def _target(change: ResourceChange | None) -> dict[str, str]:
    """Structured match key for a Remediation: the binding and the fields it changes."""
    if change is None:
        return {}
    changed = (
        [f"env:{env.key}" for env in change.env]
        + [f"file:{file.mount_path}{file.key}" for file in change.files]
        + [field.json_pointer for field in change.fields]
    )
    return {
        "target_kind": change.target_kind,
        "release_binding": change.release_binding,
        "changed": ",".join(sorted(changed)),
    }


def _change(change: ResourceChange | None) -> dict[str, Any] | None:
    """The change with its values, as the remediation agent writes one, without its empty lists.

    Each list is sorted, so the same values in another order are the same change.
    """
    if change is None:
        return None
    ordered = change.model_copy(
        update={
            "env": sorted(change.env, key=lambda env: env.key),
            "files": sorted(change.files, key=lambda file: (file.mount_path, file.key)),
            "fields": sorted(change.fields, key=lambda field: field.json_pointer),
        }
    )
    return {name: value for name, value in ordered.model_dump(mode="json").items() if value}
