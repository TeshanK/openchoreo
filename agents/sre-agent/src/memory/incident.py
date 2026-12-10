# Copyright 2026 The OpenChoreo Authors
# SPDX-License-Identifier: Apache-2.0

"""Converter: a stored RCA report and an engineer Outcome on it -> a Signature draft."""

import re
from datetime import datetime
from typing import Any

from common.memory import KindPermissions, Ref, Remediation, SignatureDraft
from common.memory.retrieval import ALERT_RULE_KEY, ALERTING_COMPONENT_KEY
from src.models import RCAReport
from src.models.rca_report import (
    LogEvidence,
    LogLevel,
    LogLine,
    RootCause,
    RootCauseIdentified,
)
from src.models.remediation_result import ActionStatus, RemediationAction, ResourceChange

AGENT = "sre-agent"
KIND = "incident"
# Incident memory is guarded like the RCA reports it comes from; no roles of its own.
PERMISSIONS = {KIND: KindPermissions(resource_type="rcareport", view="rcareport:view")}

# Manual RCAs (portal assistant) get a locally made alert id; see mcp_server.analyze_runtime_state.
_MANUAL_ALERT_ID_PREFIX = "manual-"
_KEY_LOG_LEVELS = (LogLevel.ERROR, LogLevel.WARN)
_MAX_KEY_LOG_LINES = 5
_MAX_EVIDENCE = 5
# The portal's entity-link tags, which the model also writes into structured fields.
_ENTITY_TAG = re.compile(r"^<(?:comp|proj|env|ns|resource):([^<>]+)>$")


def remediation_outcome(
    stored: dict[str, Any], action_index: int, *, by: str, at: datetime
) -> tuple[SignatureDraft, Ref] | None:
    """The draft and Ref for an applied or dismissed recommended action.

    `stored` is the report row as the report backend returns it. Gives None for
    reports without an identified root cause and for actions not applied or dismissed.
    """
    report = RCAReport.model_validate(stored["report"])
    if not isinstance(report.result, RootCauseIdentified):
        return None
    action = RemediationAction.model_validate(
        stored["report"]["result"]["recommendations"]["recommended_actions"][action_index]
    )
    if action.status not in (ActionStatus.APPLIED, ActionStatus.DISMISSED):
        return None

    manual = stored["alertId"].startswith(_MANUAL_ALERT_ID_PREFIX)
    alert = report.alert_context
    top_cause = report.result.root_causes[0]
    origins = list(dict.fromkeys(_entity_name(f.component) for f in top_cause.supporting_findings))

    keys = {ALERTING_COMPONENT_KEY: _entity_name(alert.component)}
    if not manual:
        keys[ALERT_RULE_KEY] = alert.alert_name

    draft = SignatureDraft(
        agent=AGENT,
        kind=KIND,
        namespace=stored["namespace"],
        project=stored["project"],
        origins=origins,
        keys=keys,
        symptom_text=_symptom_text(report, top_cause, manual=manual),
        cause_text=f"{top_cause.summary} (Origin: {', '.join(origins)})",
        remediation=Remediation(
            action=action.description,
            target=_target(action.change),
            decision=action.status.value,
        ),
        body={
            "root_cause": {"summary": top_cause.summary, "analysis": top_cause.analysis},
            "evidence": [f.observation for f in top_cause.supporting_findings][:_MAX_EVIDENCE],
        },
    )
    ref = Ref(
        source="manual" if manual else "alert",
        # The observer's alert id from the report row, not the LLM's echo in the report.
        alert_id=None if manual else stored["alertId"],
        report_id=stored["reportId"],
        outcome=f"remediation_{action.status.value}",
        by=by,
        at=at,
    )
    return draft, ref


def _entity_name(value: str) -> str:
    """`orders-api` from `<comp:orders-api>`; an untagged name as it is."""
    match = _ENTITY_TAG.match(value.strip())
    return match.group(1) if match else value


def _symptom_text(report: RCAReport, top_cause: RootCause, *, manual: bool) -> str:
    """What was seen, never what was concluded: the alert, its source and key log lines."""
    alert = report.alert_context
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
