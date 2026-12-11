# Copyright 2026 The OpenChoreo Authors
# SPDX-License-Identifier: Apache-2.0

"""Tests for agent wiring (``Agent.create``) and orchestration
(``run_analysis``, ``stream_chat``). The LLM, MCP, and backend are mocked."""

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import AIMessageChunk, ToolMessage

import src.agent.agent as agent_module
from common.memory import MemoryMiddleware, MemoryScope, Ref, SignatureDraft, record_outcome
from src.agent.agent import Agent, RCA_AGENT, REMED_AGENT, run_analysis, stream_chat
from src.agent.middleware import LoggingMiddleware
from src.agent.tool_registry import TOOLS
from src.config import settings
from src.helpers import AlertScope
from src.memory.service import memory_investigation_middleware
from src.models import RCAReport
from tests.factories import make_rca_report, make_remediation_result

AUTH = httpx.BasicAuth("user", "pass")
SCOPE = AlertScope(
    namespace="ns",
    project="p",
    project_uid="proj-uid",
    environment="dev",
    environment_uid="env-uid",
    component="c",
    component_uid="comp-uid",
)


def _tool(name):
    return SimpleNamespace(name=name)


def _make_agent(**overrides):
    kwargs = {
        "name": "rca",
        "template": "prompts/x.j2",
        "tools": {"query_traces"},
        "middleware": [LoggingMiddleware],
        "response_format": RCAReport,
        "recursion_limit": 42,
    }
    kwargs.update(overrides)
    return Agent(**kwargs)


# ----------------------------------------------------------- Agent.create


@pytest.mark.asyncio
async def test_create_filters_mcp_tools():
    captured = {}
    fake_agent = MagicMock()
    fake_agent.with_config.return_value = "CONFIGURED"

    def fake_create_agent(**kwargs):
        captured.update(kwargs)
        return fake_agent

    agent_obj = _make_agent(tools={"query_traces", "list_components"})

    with (
        patch("src.agent.agent.MCPClient") as mcp_cls,
        patch("src.agent.agent.create_agent", fake_create_agent),
        patch("src.agent.agent.render", lambda *a, **k: "PROMPT"),
    ):
        mcp_cls.return_value.get_tools = AsyncMock(
            return_value=[
                _tool("query_traces"),
                _tool("query_logs"),
                _tool("list_components"),
            ]
        )
        runnable, logging_mw = await agent_obj.create(auth=AUTH)

    names = [t.name for t in captured["tools"]]
    assert "query_traces" in names  # in the allowlist
    assert "query_logs" not in names  # filtered out
    assert "list_components" in names  # in the allowlist
    assert captured["system_prompt"] == "PROMPT"
    assert runnable == "CONFIGURED"
    assert isinstance(logging_mw, LoggingMiddleware)
    fake_agent.with_config.assert_called_once_with({"recursion_limit": 42})


@pytest.mark.asyncio
async def test_create_builds_investigation_middleware_with_scope_and_report_id():
    captured = {}
    fake_agent = MagicMock()

    def fake_create_agent(**kwargs):
        captured.update(kwargs)
        return fake_agent

    class ScopedMiddleware(AgentMiddleware):
        def __init__(self, namespace, project, report_id):
            super().__init__()
            self.namespace = namespace
            self.project = project
            self.report_id = report_id

    agent_obj = _make_agent(
        tools=set(),
        investigation_middleware=[
            lambda scope, report_id: ScopedMiddleware(scope.namespace, scope.project, report_id)
        ],
    )

    with (
        patch("src.agent.agent.create_agent", fake_create_agent),
        patch("src.agent.agent.render", lambda *a, **k: "PROMPT"),
    ):
        await agent_obj.create(auth=AUTH, context={"scope": SCOPE}, report_id="r1")

    middleware = captured["middleware"]
    assert isinstance(middleware[0], LoggingMiddleware)  # argument-free middleware still built
    scoped = [m for m in middleware if isinstance(m, ScopedMiddleware)]
    assert len(scoped) == 1
    assert (scoped[0].namespace, scoped[0].project, scoped[0].report_id) == ("ns", "p", "r1")


@pytest.mark.asyncio
async def test_create_gives_the_prompt_the_tools_its_middleware_registers():
    rendered = {}

    def fake_render(template, context):
        rendered.update(context)
        return "PROMPT"

    class ToolMiddleware(AgentMiddleware):
        def __init__(self, report_id):
            super().__init__()
            self.tools = [_tool(f"search_{report_id}")]

    agent_obj = _make_agent(
        tools=set(), investigation_middleware=[lambda scope, report_id: ToolMiddleware(report_id)]
    )

    with (
        patch("src.agent.agent.create_agent", MagicMock()),
        patch("src.agent.agent.render", fake_render),
    ):
        await agent_obj.create(auth=AUTH, context={"scope": SCOPE}, report_id="r1")

    assert [t.name for t in rendered["middleware_tools"]] == ["search_r1"]


@pytest.mark.asyncio
@pytest.mark.parametrize("kwargs", [{}, {"context": {"scope": SCOPE}}, {"report_id": "r1"}])
async def test_create_requires_scope_and_report_id_for_investigation_middleware(kwargs):
    agent_obj = _make_agent(
        tools=set(), investigation_middleware=[lambda scope, report_id: AgentMiddleware()]
    )

    with (
        patch("src.agent.agent.create_agent", return_value=MagicMock()),
        patch("src.agent.agent.render", lambda *a, **k: "PROMPT"),
        pytest.raises(ValueError, match=r"context\[.scope.\] and report_id"),
    ):
        await agent_obj.create(auth=AUTH, **kwargs)


def test_analysis_agents_use_native_binding_tools():
    expected = {
        TOOLS.LIST_RELEASE_BINDINGS,
        TOOLS.GET_RELEASE_BINDING,
        TOOLS.LIST_RESOURCE_RELEASE_BINDINGS,
        TOOLS.GET_RESOURCE_RELEASE_BINDING,
    }

    assert expected <= RCA_AGENT.tools
    assert expected <= REMED_AGENT.tools


def test_remediation_agent_only_uses_read_tools():
    assert REMED_AGENT.tools == {
        TOOLS.LIST_COMPONENTS,
        TOOLS.GET_COMPONENT,
        TOOLS.GET_RELEASE_LINE,
        TOOLS.LIST_WORKLOADS,
        TOOLS.GET_WORKLOAD,
        TOOLS.LIST_RELEASE_BINDINGS,
        TOOLS.GET_RELEASE_BINDING,
        TOOLS.GET_COMPONENT_RELEASE,
        TOOLS.GET_COMPONENT_RELEASE_SCHEMA,
        TOOLS.LIST_RESOURCE_RELEASE_BINDINGS,
        TOOLS.GET_RESOURCE_RELEASE_BINDING,
    }


@pytest.mark.asyncio
async def test_create_attaches_usage_callback():
    fake_agent = MagicMock()
    fake_agent.with_config.return_value = "CONFIGURED"
    cb = object()
    agent_obj = _make_agent(tools=set())

    with (
        patch("src.agent.agent.create_agent", return_value=fake_agent),
        patch("src.agent.agent.render", lambda *a, **k: "PROMPT"),
        patch("src.agent.agent.MCPClient") as mcp_cls,
    ):
        await agent_obj.create(auth=AUTH, usage_callback=cb)

    mcp_cls.assert_not_called()  # no MCP fetch when tools is empty
    fake_agent.with_config.assert_called_once_with({"recursion_limit": 42, "callbacks": [cb]})


# ------------------------------------------------------------ run_analysis


def _patched_run(rca_report, backend, *, remed_result=None, remed_enabled=False):
    fake_rca = MagicMock()
    fake_rca.ainvoke = AsyncMock(return_value={"structured_response": rca_report})
    fake_remed = MagicMock()
    fake_remed.ainvoke = AsyncMock(
        return_value={"structured_response": remed_result or make_remediation_result()}
    )
    return (
        patch.object(agent_module.RCA_AGENT, "create", AsyncMock(return_value=(fake_rca, None))),
        patch.object(
            agent_module.REMED_AGENT, "create", AsyncMock(return_value=(fake_remed, None))
        ),
        patch("src.agent.agent.get_report_backend", return_value=backend),
        patch("src.agent.agent.get_oauth2_auth", return_value=MagicMock()),
        patch("src.agent.agent.render", return_value="CONTENT"),
        patch.object(agent_module.settings, "remed_agent", remed_enabled),
    )


@pytest.mark.asyncio
async def test_run_analysis_completes_and_upserts():
    backend = MagicMock()
    backend.upsert_rca_report = AsyncMock(return_value={"result": "created"})
    patches = _patched_run(make_rca_report(), backend)

    with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5]:
        await run_analysis(report_id="r1", alert_id="a1", alert={"x": 1}, scope=SCOPE)

    backend.upsert_rca_report.assert_awaited_once()
    kw = backend.upsert_rca_report.await_args.kwargs
    assert kw["status"] == "completed"
    assert kw["report_id"] == "r1"
    assert kw["project_uid"] == "proj-uid"
    assert kw["report"]["summary"]


@pytest.mark.asyncio
async def test_run_analysis_gives_the_rca_agent_its_scope_and_report_id():
    backend = MagicMock()
    backend.upsert_rca_report = AsyncMock(return_value={"result": "created"})
    patches = _patched_run(make_rca_report(), backend)

    with patches[0] as rca_create, patches[1], patches[2], patches[3], patches[4], patches[5]:
        await run_analysis(report_id="r1", alert_id="a1", alert={}, scope=SCOPE)

    kw = rca_create.await_args.kwargs
    assert kw["context"]["scope"] is SCOPE
    assert kw["report_id"] == "r1"


@pytest.mark.asyncio
async def test_run_analysis_marks_failed_on_timeout():
    backend = MagicMock()
    backend.upsert_rca_report = AsyncMock()
    fake_rca = MagicMock()
    fake_rca.ainvoke = AsyncMock(side_effect=TimeoutError())

    with (
        patch.object(agent_module.RCA_AGENT, "create", AsyncMock(return_value=(fake_rca, None))),
        patch("src.agent.agent.get_report_backend", return_value=backend),
        patch("src.agent.agent.get_oauth2_auth", return_value=MagicMock()),
        patch("src.agent.agent.render", return_value="CONTENT"),
    ):
        await run_analysis(report_id="r1", alert_id="a1", alert={}, scope=SCOPE)

    kw = backend.upsert_rca_report.await_args.kwargs
    assert kw["status"] == "failed"
    assert "timed out" in kw["summary"]


@pytest.mark.asyncio
async def test_run_analysis_marks_failed_on_error():
    backend = MagicMock()
    backend.upsert_rca_report = AsyncMock()
    fake_rca = MagicMock()
    fake_rca.ainvoke = AsyncMock(side_effect=RuntimeError("boom"))

    with (
        patch.object(agent_module.RCA_AGENT, "create", AsyncMock(return_value=(fake_rca, None))),
        patch("src.agent.agent.get_report_backend", return_value=backend),
        patch("src.agent.agent.get_oauth2_auth", return_value=MagicMock()),
        patch("src.agent.agent.render", return_value="CONTENT"),
    ):
        await run_analysis(report_id="r1", alert_id="a1", alert={}, scope=SCOPE)

    kw = backend.upsert_rca_report.await_args.kwargs
    assert kw["status"] == "failed"
    assert "failed" in kw["summary"].lower()


@pytest.mark.asyncio
async def test_run_analysis_enriches_with_remediation_when_enabled():
    backend = MagicMock()
    backend.upsert_rca_report = AsyncMock(return_value={"result": "created"})
    remed = make_remediation_result()
    patches = _patched_run(make_rca_report(), backend, remed_result=remed, remed_enabled=True)

    with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5]:
        await run_analysis(report_id="r1", alert_id="a1", alert={}, scope=SCOPE)

    saved = backend.upsert_rca_report.await_args.kwargs["report"]
    actions = saved["result"]["recommendations"]["recommended_actions"]
    assert actions[0]["description"] == remed.recommended_actions[0].description


@pytest.mark.asyncio
async def test_run_analysis_gives_the_remediation_agent_the_hints_memory_has_for_the_root_causes():
    backend = MagicMock()
    backend.upsert_rca_report = AsyncMock(return_value={"result": "created"})
    report = make_rca_report()
    hints = [{"root_cause": "Memory limit too low", "hints": [{"report_ids": ["r-old"]}]}]
    patches = _patched_run(report, backend, remed_enabled=True)

    with (
        patches[0],
        patches[1] as remed_create,
        patches[2],
        patches[3],
        patches[4],
        patches[5],
        patch("src.agent.agent.cause_hints", AsyncMock(return_value=hints)) as search,
    ):
        await run_analysis(report_id="r1", alert_id="a1", alert={}, scope=SCOPE)

    search.assert_awaited_once_with(SCOPE, report)
    context = remed_create.await_args.kwargs["context"]
    assert json.loads(context["cause_hints"]) == hints


@pytest.mark.asyncio
async def test_run_analysis_gives_the_remediation_agent_no_hints_when_memory_has_none():
    backend = MagicMock()
    backend.upsert_rca_report = AsyncMock(return_value={"result": "created"})
    patches = _patched_run(make_rca_report(), backend, remed_enabled=True)

    with (
        patches[0],
        patches[1] as remed_create,
        patches[2],
        patches[3],
        patches[4],
        patches[5],
        patch("src.agent.agent.cause_hints", AsyncMock(return_value=[])),
    ):
        await run_analysis(report_id="r1", alert_id="a1", alert={}, scope=SCOPE)

    assert not remed_create.await_args.kwargs["context"].get("cause_hints")


# ------------------------------------------------------------- stream_chat


@pytest.mark.asyncio
async def test_stream_chat_emits_error_on_failure():
    with patch.object(
        agent_module.CHAT_AGENT, "create", AsyncMock(side_effect=RuntimeError("boom"))
    ):
        events = [
            json.loads(line)
            async for line in stream_chat(messages=[{"role": "user", "content": "hi"}], token="t")
        ]

    assert len(events) == 1
    assert events[0]["type"] == "error"


@pytest.mark.asyncio
async def test_stream_chat_streams_message_and_done():
    payload = '{"message": "Hello"}'

    class FakeChunk:
        content = payload
        content_blocks = [{"type": "text", "text": payload}]

    async def fake_astream(*args, **kwargs):
        yield (FakeChunk(), {})

    fake_agent = MagicMock()
    fake_agent.astream = fake_astream

    with patch.object(
        agent_module.CHAT_AGENT, "create", AsyncMock(return_value=(fake_agent, None))
    ):
        events = [
            json.loads(line)
            async for line in stream_chat(messages=[{"role": "user", "content": "hi"}], token="t")
        ]

    types = [e["type"] for e in events]
    assert "message_chunk" in types
    assert events[-1]["type"] == "done"
    assert events[-1]["message"] == "Hello"


@pytest.mark.asyncio
async def test_stream_chat_streams_list_content_and_skips_tool_messages():
    payload = '{"message": "Hello"}'

    async def fake_astream(*args, **kwargs):
        yield (ToolMessage(content='{"message": "tool output"}', tool_call_id="call-1"), {})
        yield (AIMessageChunk(content=[{"type": "text", "text": payload, "index": 0}]), {})

    fake_agent = MagicMock()
    fake_agent.astream = fake_astream

    with patch.object(
        agent_module.CHAT_AGENT, "create", AsyncMock(return_value=(fake_agent, None))
    ):
        events = [
            json.loads(line)
            async for line in stream_chat(messages=[{"role": "user", "content": "hi"}], token="t")
        ]

    assert events[-1]["type"] == "done"
    assert events[-1]["message"] == "Hello"


# ----------------------------------------------------------- incident memory


@pytest.mark.asyncio
async def test_the_rca_agent_has_no_memory_middleware_when_memory_is_off():
    captured = {}

    def fake_create_agent(**kwargs):
        captured.update(kwargs)
        return MagicMock()

    with (
        patch("src.agent.agent.create_agent", fake_create_agent),
        patch("src.agent.agent.render", lambda *a, **k: "PROMPT"),
        patch("src.agent.agent.MCPClient") as mcp_client,
    ):
        mcp_client.return_value.get_tools = AsyncMock(return_value=[])
        await RCA_AGENT.create(auth=AUTH, context={"scope": SCOPE}, report_id="r1")

    assert not [m for m in captured["middleware"] if isinstance(m, MemoryMiddleware)]
    assert "search_by_symptoms" not in {
        t.name for m in captured["middleware"] for t in getattr(m, "tools", [])
    }


def test_memory_off_gives_no_investigation_middleware(monkeypatch):
    monkeypatch.setattr(settings, "memory_enabled", False)

    assert memory_investigation_middleware() == []


@pytest.mark.asyncio
async def test_memory_on_binds_search_to_the_investigations_project(monkeypatch, memory_store):
    monkeypatch.setattr(settings, "memory_enabled", True)
    for project in ("p", "other"):
        draft = SignatureDraft(
            agent="sre-agent",
            kind="incident",
            namespace="ns",
            project=project,
            origins=["c"],
            keys={"alerting_component": "c"},
            symptom_text="s",
            cause_text="x",
        )
        ref = Ref(
            source="manual",
            alert_id=None,
            report_id=f"report-{project}",
            outcome="remediation_applied",
            by="u",
            at=datetime(2026, 12, 1, tzinfo=UTC),
        )
        await record_outcome(memory_store, draft, ref)

    with patch("src.memory.service.get_memory_store", return_value=memory_store):
        [build] = memory_investigation_middleware()
        middleware = build(SCOPE, "r1")
    [search] = [t for t in middleware.tools if t.name == "search_by_symptoms"]
    result = json.loads(await search.ainvoke({"symptoms": "s", "component": "c"}))

    assert [h["report_ids"] for h in result["hints"]] == [["report-p"]]


@pytest.mark.asyncio
async def test_memory_on_binds_propose_stale_to_the_investigations_report(
    monkeypatch, memory_store
):
    monkeypatch.setattr(settings, "memory_enabled", True)
    draft = SignatureDraft(
        agent="sre-agent",
        kind="incident",
        namespace=SCOPE.namespace,
        project=SCOPE.project,
        origins=["c"],
        keys={"alerting_component": "c"},
        symptom_text="s",
        cause_text="x",
    )
    ref = Ref(
        source="manual",
        alert_id=None,
        report_id="report-old",
        outcome="remediation_applied",
        by="u",
        at=datetime(2026, 12, 1, tzinfo=UTC),
    )
    signature = await record_outcome(memory_store, draft, ref)

    with patch("src.memory.service.get_memory_store", return_value=memory_store):
        [build] = memory_investigation_middleware()
        middleware = build(SCOPE, "r1")
    [propose] = [t for t in middleware.tools if t.name == "propose_stale"]
    await propose.ainvoke({"signature_id": signature.id, "reason": "c was deleted"})

    [proposal] = await memory_store.pending_proposals(
        MemoryScope(namespace=SCOPE.namespace, project=SCOPE.project)
    )
    assert (proposal.signature_ids, proposal.raised_by_report) == ([signature.id], "r1")
