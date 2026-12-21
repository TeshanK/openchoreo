# Copyright 2026 The OpenRiti Authors
# SPDX-License-Identifier: Apache-2.0

"""Tests for the Jinja2 template manager."""

import json

from jinja2 import DictLoader, Environment

import src.templates as tm
from common.template_manager import _match_test


def test_match_test_matches_prefix():
    assert _match_test("ERROR", "ERR") is True
    assert _match_test("INFO", "ERR") is False


def test_render_substitutes_context(monkeypatch):
    env = Environment(loader=DictLoader({"t.j2": "Hello {{ name }}"}))
    env.tests["match"] = _match_test
    monkeypatch.setattr(tm._manager, "_env", env)
    assert tm.render("t.j2", {"name": "world"}) == "Hello world"


def test_render_exposes_match_test(monkeypatch):
    env = Environment(
        loader=DictLoader({"t.j2": "{% if v is match('E') %}yes{% else %}no{% endif %}"})
    )
    env.tests["match"] = _match_test
    monkeypatch.setattr(tm._manager, "_env", env)
    assert tm.render("t.j2", {"v": "ERROR"}) == "yes"
    assert tm.render("t.j2", {"v": "INFO"}) == "no"


def test_get_env_registers_match_test(monkeypatch):
    monkeypatch.setattr(tm._manager, "_env", None)
    env = tm._manager._get_env()
    assert "match" in env.tests


def _make_scope(environment: str, release_line: str | None = None):
    from src.helpers import AlertScope

    return AlertScope(
        namespace="default",
        project="url-shortener",
        project_uid="proj-uid",
        environment=environment,
        environment_uid=f"{environment}-uid",
        component="greeter",
        component_uid="comp-uid",
        release_line=release_line,
    )


def _make_tool(name: str):
    from types import SimpleNamespace

    return SimpleNamespace(name=name)


def test_rca_prompt_describes_release_line_scopes():
    rendered = tm.render(
        "prompts/rca_agent_prompt.j2",
        {
            "openriti_tools": [],
            "observability_tools": [_make_tool("query_component_logs")],
            "scope": _make_scope("staging"),
        },
    )
    # Omitting release_line covers the main line only; every line needs all_release_lines.
    assert "queries cover its main line unless you set `release_line`" in rendered
    assert "`all_release_lines`" in rendered
    assert "leaving it out returns every line" not in rendered


def test_rca_prompt_scopes_resource_binding_selection():
    rendered = tm.render(
        "prompts/rca_agent_prompt.j2",
        {
            "openriti_tools": [_make_tool("list_resource_release_bindings")],
            "observability_tools": [],
            "scope": _make_scope("staging"),
        },
    )
    assert "`resource_name`" in rendered
    assert "staging" in rendered


def test_rca_prompt_reflects_different_scoped_environments():
    openriti_tools = [_make_tool("list_resource_release_bindings")]
    dev = tm.render(
        "prompts/rca_agent_prompt.j2",
        {"openriti_tools": openriti_tools, "observability_tools": [], "scope": _make_scope("development")},
    )
    prod = tm.render(
        "prompts/rca_agent_prompt.j2",
        {"openriti_tools": openriti_tools, "observability_tools": [], "scope": _make_scope("production")},
    )
    assert "development" in dev
    assert "production" not in dev
    assert "production" in prod
    assert "development" not in prod


def test_remed_prompt_scopes_resource_binding_selection():
    rendered = tm.render(
        "prompts/remed_agent_prompt.j2",
        {"tools": [], "scope": _make_scope("staging")},
    )
    assert (
        "Call with `namespace_name` and the exact `resource_name` from the ComponentRelease dependency. "
        "Select the summary whose `environment` is `staging`."
    ) in rendered


def test_remed_prompt_separates_schema_source_by_target_kind():
    rendered = tm.render(
        "prompts/remed_agent_prompt.j2",
        {"tools": [], "scope": _make_scope("staging")},
    )
    fields_bullet = next(
        line for line in rendered.splitlines() if line.strip().startswith("- `fields`:")
    )
    assert "get_component_release_schema" in fields_bullet
    assert "get_resource_release_binding" in fields_bullet

    constraints_line = next(
        line for line in rendered.splitlines() if "get_component_release_schema" in line and "ReleaseBinding`" in line
    )
    assert "get_resource_release_binding" in constraints_line


def test_rca_prompt_scopes_alerting_component_to_its_release_line():
    openriti_tools = [_make_tool("list_release_bindings"), _make_tool("get_release_line")]
    with_line = tm.render(
        "prompts/rca_agent_prompt.j2",
        {
            "openriti_tools": openriti_tools,
            "observability_tools": [],
            "scope": _make_scope("dev", "canary"),
        },
    )
    without_line = tm.render(
        "prompts/rca_agent_prompt.j2",
        {"openriti_tools": openriti_tools, "observability_tools": [], "scope": _make_scope("dev")},
    )
    assert "MUST also set `release_line` to `canary`" in with_line
    assert "`canary` for <comp:greeter>" in with_line
    assert "`get_release_line`" in with_line
    assert "MUST also set `release_line`" not in without_line
    assert (
        "for a dependency, the `releaseLine` that the consumer's dependency entry names"
        in without_line
    )


def test_rca_request_names_the_release_line():
    alert = {
        "id": "a1",
        "value": 5,
        "timestamp": "2026-10-20T00:00:00Z",
        "rule": {"name": "errors"},
    }
    rendered = tm.render(
        "api/rca_request.j2", {"alert": alert, "meta": None, "scope": _make_scope("dev", "canary")}
    )
    assert "- **Release Line:** canary" in rendered
    plain = tm.render(
        "api/rca_request.j2", {"alert": alert, "meta": None, "scope": _make_scope("dev")}
    )
    assert "Release Line" not in plain


def test_remed_prompt_targets_the_alerted_line_binding():
    rendered = tm.render(
        "prompts/remed_agent_prompt.j2",
        {"tools": [], "scope": _make_scope("dev", "canary")},
    )
    assert "`canary` for <comp:greeter>, the line the alert fired on" in rendered
    assert "Never patch another line's binding." in rendered


def test_rca_prompt_matches_the_main_line_binding_without_a_release_line():
    rendered = tm.render(
        "prompts/rca_agent_prompt.j2",
        {
            "openriti_tools": [_make_tool("list_release_bindings")],
            "observability_tools": [],
            "scope": _make_scope("dev", "main"),
        },
    )
    assert "none for <comp:greeter>, whose alert fired on its main line" in rendered
    assert "`main` for <comp:greeter>" not in rendered


def test_remed_prompt_matches_the_main_line_binding_without_a_release_line():
    rendered = tm.render(
        "prompts/remed_agent_prompt.j2",
        {"tools": [], "scope": _make_scope("dev", "main")},
    )
    assert "none for <comp:greeter>, whose alert fired on its main line" in rendered
    assert "`main` for <comp:greeter>" not in rendered


# ----------------------------------------------------------- incident memory

_MEMORY_TOOLS = ["search_by_symptoms", "search_by_cause", "propose_stale"]


def _render_rca(middleware_tools=None):
    context = {"openriti_tools": [], "observability_tools": [], "scope": _make_scope("dev")}
    if middleware_tools is not None:
        context["middleware_tools"] = [_make_tool(n) for n in middleware_tools]
    return tm.render("prompts/rca_agent_prompt.j2", context)


def test_rca_prompt_has_no_memory_rules_with_memory_off():
    off = _render_rca()
    assert off == _render_rca(["write_todos"])  # other middleware tools change nothing
    for word in ("search_by_symptoms", "search_by_cause", "propose_stale", "memory_hints", "Hint"):
        assert word not in off


def test_rca_prompt_gives_the_memory_rules_with_memory_on():
    on = _render_rca(_MEMORY_TOOLS)
    assert "## INCIDENT MEMORY" in on
    # when to search, and with what
    assert "`search_by_symptoms`" in on and "key error line" in on
    assert "`search_by_cause`" in on
    # Hints are hypotheses: check the past Origin now
    assert "never evidence" in on
    assert "current state" in on
    # negative Hints: causes engineers marked wrong come back apart, under ruled_out
    assert "Hints under `ruled_out`" in on and "new evidence" in on
    # engineers disagree on a disputed cause: a hypothesis like an unreviewed one
    assert "`disputed`" in on and "`cause_outcomes`" in on
    # a ruled-out Hint is the one exclusion that needs no alert-window evidence
    assert "without alert-window evidence" in on
    assert "didn't work" in on
    # stale Hints
    assert "`propose_stale`" in on
    # what the report records
    assert "`excluded_causes`" in on
    assert "`memory_hints`" in on
    assert "one entry per Hint with its `signature_ids`" in on
    for verdict in ("`confirmed`", "`ruled_out`", "`stale`", "`not_checked`"):
        assert verdict in on


def test_rca_prompt_judges_hints_on_alert_window_evidence():
    on = _render_rca(_MEMORY_TOOLS)
    memory = on.split("## INCIDENT MEMORY")[1].split("## BEFORE PRODUCING YOUR FINAL REPORT")[0]
    # a reverted change must not rule a Hint out
    assert "alert-window evidence" in memory
    assert "changed back" in memory
    # a Hint's recorded evidence says what to look for
    assert "Hint's `evidence`" in memory


def test_rca_prompt_leaves_out_the_stale_rule_without_propose_stale():
    rendered = _render_rca(["search_by_symptoms", "search_by_cause"])
    assert "`search_by_symptoms`" in rendered
    assert "propose_stale" not in rendered


def test_rca_prompt_requires_a_verdict_for_every_hint_before_the_report():
    on = _render_rca(_MEMORY_TOOLS)
    after_heading = on.split("## BEFORE PRODUCING YOUR FINAL REPORT")[1]
    checklist = after_heading.split("## OUTPUT FORMATTING")[0]
    assert "`memory_hints`" in checklist


def test_rca_prompt_asks_for_a_verdict_on_ruled_out_hints_too():
    on = _render_rca(_MEMORY_TOOLS)
    memory, rest = on.split("## INCIDENT MEMORY")[1].split("## BEFORE PRODUCING YOUR FINAL REPORT")
    [rule] = [line for line in memory.splitlines() if "Record a verdict for every Hint" in line]
    assert "including those returned under `ruled_out`" in rule
    [item] = [line for line in rest.splitlines() if "has a verdict in `memory_hints`" in line]
    assert "including those under `ruled_out`" in item


def test_rca_prompt_searches_by_cause_before_the_recommendations():
    on = _render_rca(_MEMORY_TOOLS)
    memory = on.split("## INCIDENT MEMORY")[1].split("## BEFORE PRODUCING YOUR FINAL REPORT")[0]
    [rule] = [line for line in memory.splitlines() if "`search_by_cause`" in line]
    assert "before you write `recommended_actions`" in rule
    checklist = on.split("## BEFORE PRODUCING YOUR FINAL REPORT")[1].split("## OUTPUT FORMATTING")[
        0
    ]
    assert "`search_by_cause`" in checklist


def test_rca_prompt_leaves_out_the_cause_search_checklist_item_without_search_by_cause():
    rendered = _render_rca(["search_by_symptoms"])
    assert "search_by_cause" not in rendered


_CAUSE_HINTS = [
    {
        "root_cause": "<comp:productcatalog> memory limit too low",
        "origins": ["productcatalog"],
        "hints": [
            {
                "signature_ids": ["sig-1"],
                "root_cause": "productcatalog OOM-killed (Origin: productcatalog)",
                "remediations": [
                    {
                        "action": "Raise productcatalog memory to 128Mi/256Mi",
                        "decision": "applied",
                        "result": "worked",
                    }
                ],
            }
        ],
        "ruled_out": [],
    }
]


def _render_remed(cause_hints: str | None = None):
    context = {"tools": [], "scope": _make_scope("dev")}
    if cause_hints is not None:
        context["cause_hints"] = cause_hints
    return tm.render("prompts/remed_agent_prompt.j2", context)


def test_remed_prompt_has_no_memory_section_without_cause_hints():
    off = _render_remed()
    assert off == _render_remed("")
    assert "## PAST REMEDIATIONS" not in off
    assert "Hint" not in off


def test_remed_prompt_gives_the_past_remediations_for_the_cause_and_how_to_use_them():
    on = _render_remed(json.dumps(_CAUSE_HINTS, indent=2))
    memory = on.split("## PAST REMEDIATIONS")[1].split("\n## ")[0]
    # the Hints themselves, as data
    assert "Raise productcatalog memory to 128Mi/256Mi" in memory
    assert "<comp:productcatalog>" in memory  # as written, not escaped
    assert '"result": "worked"' in memory
    # they are hypotheses about a similar cause, not this report
    assert "never evidence" in memory
    assert "same cause" in memory
    # reuse what worked, or say why not; never repeat what didn't without a reason
    assert "worked" in memory and "`rationale`" in memory and "why not" in memory
    assert "didn't work" in memory
    # where a past change's values are, and that one result covers all of them
    assert "`changes`" in memory
    assert "doesn't say which" in memory
    assert "null" in memory  # an Outcome whose values weren't kept
    # they inform the actions for the report's recommendations, and add none of their own
    assert "no action of its own" in memory
