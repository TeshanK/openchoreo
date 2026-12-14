# Copyright 2026 The OpenChoreo Authors
# SPDX-License-Identifier: Apache-2.0

"""Tests for the INCIDENT MEMORY section of the system prompt ("has this happened before?")."""

from types import SimpleNamespace

import pytest

from src.agent.builder import _get_or_render_prompt

_MEMORY_TOOLS = (
    "list_incident_signatures",
    "get_incident_signature",
    "search_incident_signatures",
)


def _prompt(*tool_names, scope=None):
    tools = [SimpleNamespace(name=name) for name in tool_names]
    return _get_or_render_prompt(
        case_type=(scope or {}).get("case_type"),
        scope=scope,
        tools=tools,
        tools_by_name={t.name: t for t in tools},
    )


def _memory_section(scope=None):
    prompt = _prompt(*_MEMORY_TOOLS, scope=scope)
    _, found, rest = prompt.partition("## INCIDENT MEMORY")
    assert found
    return rest.partition("\n## ")[0]


@pytest.mark.parametrize(
    "scope",
    [
        None,
        {"namespace": "default", "project": "shop"},
        {"case_type": "runtime_debug", "namespace": "default", "project": "shop"},
        {"case_type": "dependency_pending", "namespace": "default", "project": "shop"},
    ],
)
def test_the_questions_memory_answers_are_named(scope):
    section = _memory_section(scope)

    for question in (
        "has this happened before?",
        "how did we fix it last time?",
        "recent incidents in my project",
    ):
        assert question in section


def test_no_memory_section_without_the_tools():
    # The SRE agent isn't connected: nothing may tell the model to call its tools.
    assert "## INCIDENT MEMORY" not in _prompt("list_components")


def test_each_answer_covers_one_project():
    section = _memory_section({"namespace": "default", "project": "shop"})

    assert "exactly one project" in section
    assert "Never call them for a second project" in section


def test_the_project_is_asked_for_when_none_is_in_context():
    assert "ask which project" in _memory_section()


def test_a_refused_read_is_reported_not_worked_around():
    section = _memory_section()

    assert "`FORBIDDEN`" in section
    assert "no access to that project's incident memory" in section
    assert "`not enabled`" in section


def test_the_answer_is_grouped_by_cause_with_remediations_that_worked_and_did_not():
    section = _memory_section()

    assert "one entry per root cause" in section
    for label in ("Worked:", "Didn't work:", "**Ruled out by engineers**"):
        assert label in section


def test_reports_are_linked_and_labelled_by_how_they_started():
    section = _memory_section()

    # The route of the portal's RCA report page, under the project's entity.
    assert "](/catalog/<namespace>/system/<project>/rca-reports/<report_id>)" in section
    assert "`alert`" in section
    assert "`manual`" in section


def test_a_short_or_empty_search_is_completed_from_the_list():
    # The search returns a few ungrouped Signatures, and none for a chat without
    # a component when the SRE agent has no embedding model.
    section = _memory_section()

    assert "add the listed Signatures with the same root cause" in section
    assert "If the search returned nothing" in section


def test_signatures_no_report_backs_any_more_are_left_out():
    assert "Skip a Signature whose refs are all `withdrawn: true`" in _memory_section()


def test_several_values_are_not_credited_with_the_result():
    assert "the result doesn't say which values worked" in _memory_section()


def test_a_shortened_answer_says_so():
    assert "say how many more there are" in _memory_section()
