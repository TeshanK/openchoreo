# Copyright 2026 The OpenChoreo Authors
# SPDX-License-Identifier: Apache-2.0

"""A whole chat turn about incident memory: only the LLM and the MCP servers are faked."""

import json

import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, AIMessageChunk
from langchain_core.outputs import ChatGenerationChunk
from langchain_core.tools import StructuredTool, ToolException

from src.agent import builder, orchestrator
from src.clients import mcp as mcp_module

_SCOPE = {"namespace": "default", "project": "shop"}
_ANSWER = "Yes: redis ran out of memory once before."


class _ScriptedModel(GenericFakeChatModel):
    """Streams the scripted messages in turn and keeps what it was sent."""

    profile: dict = {"max_input_tokens": 100_000}  # read by SummarizationMiddleware
    sent: list
    bound: list

    def bind_tools(self, tools, **_kwargs):
        self.bound.append([t.name for t in tools])
        return self

    def _stream(self, messages, *_args, **_kwargs):
        self.sent.append(messages)
        reply = next(self.messages)
        yield ChatGenerationChunk(
            message=AIMessageChunk(content=reply.content, tool_calls=reply.tool_calls)
        )


@pytest.fixture
def memory(monkeypatch):
    """The SRE agent's memory tools as the MCP client lists them: the calls made, each with
    the bearer token it ran with, and only project shop readable."""
    calls = []

    class _MCPClient:
        def __init__(self, auth, **_kwargs):
            self._auth = auth

        def _tool(self, name):
            async def call(namespace: str, project: str, query: str = "") -> str:
                calls.append((name, project, self._auth._token))
                if (namespace, project) != ("default", "shop"):
                    raise ToolException("FORBIDDEN: missing entitlement for 'rcareport:view'")
                return json.dumps({"hints": [], "signatures": [], "query": query})

            # As the SRE agent describes its search: no read verb the registry knows.
            return StructuredTool.from_function(
                coroutine=call, name=name, description="Search a project's incident memory."
            )

        async def get_tools(self):
            return [
                self._tool(name)
                for name in (
                    "search_incident_signatures",
                    "list_incident_signatures",
                    "get_incident_signature",
                    "set_remediation_result",
                )
            ]

    monkeypatch.setattr(mcp_module, "MCPClient", _MCPClient)
    return calls


async def _turn(monkeypatch, *replies, scope=_SCOPE):
    model = _ScriptedModel(messages=iter(replies), sent=[], bound=[])
    monkeypatch.setattr(builder, "get_model", lambda: model)
    events = [
        json.loads(line)
        async for line in orchestrator.stream_chat(
            messages=[{"role": "user", "content": "Has this happened before?"}],
            token="user-token",
            user_sub="",
            scope=scope,
        )
    ]
    return model, events


def _calls(*calls):
    return AIMessage(
        content="",
        tool_calls=[
            {"name": name, "args": args, "id": f"call_{i}"} for i, (name, args) in enumerate(calls)
        ],
    )


def _reply(message):
    return AIMessage(content=json.dumps({"message": message}))


@pytest.mark.parametrize("case_type", [None, "runtime_debug", "dependency_pending"])
async def test_a_turn_reads_memory_as_the_user(monkeypatch, memory, case_type):
    model, events = await _turn(
        monkeypatch,
        _calls(
            ("search_incident_signatures", {**_SCOPE, "query": "OOMKilled"}),
            ("list_incident_signatures", _SCOPE),
        ),
        _reply(_ANSWER),
        scope={**_SCOPE, **({"case_type": case_type} if case_type else {})},
    )

    # Both got past the write guard, with the user's own token.
    assert sorted(memory) == [
        ("list_incident_signatures", "shop", "user-token"),
        ("search_incident_signatures", "shop", "user-token"),
    ]
    assert events[-1] == {"type": "done", "message": _ANSWER}
    assert "set_remediation_result" not in model.bound[0]


@pytest.mark.usefixtures("memory")
async def test_a_refused_project_reaches_the_model_as_forbidden(monkeypatch):
    model, events = await _turn(
        monkeypatch,
        _calls(("list_incident_signatures", {"namespace": "default", "project": "billing"})),
        _reply("You have no access to that project's incident memory."),
    )

    assert [m.content for m in model.sent[-1] if m.type == "tool"] == [
        "Error: FORBIDDEN: missing entitlement for 'rcareport:view'"
    ]
    assert events[-1]["type"] == "done"
