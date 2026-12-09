# Copyright 2026 The OpenChoreo Authors
# SPDX-License-Identifier: Apache-2.0

"""Memory search tools for one Investigation, bound to its project."""

import json
import logging
from typing import Annotated

from langchain.agents.middleware import AgentMiddleware
from langchain_core.tools import BaseTool, StructuredTool
from pydantic import Field

from common.memory.embeddings import Embedder
from common.memory.models import MemoryScope
from common.memory.retrieval import SymptomQuery, search_by_symptoms
from common.memory.store import MemoryStore

logger = logging.getLogger(__name__)

_HINTS_NOTE = (
    "Hints are past Signatures from this project: hypotheses to check, never evidence. "
    "The same symptoms can have a different Origin."
)


class MemoryMiddleware(AgentMiddleware):
    """Registers the memory search tools. Never records: only engineer Outcomes do."""

    def __init__(
        self,
        store: MemoryStore,
        scope: MemoryScope,
        *,
        kind: str,
        top_k: int,
        embedder: Embedder | None = None,
    ) -> None:
        super().__init__()
        self.tools: list[BaseTool] = [_search_by_symptoms_tool(store, scope, kind, top_k, embedder)]


def _search_by_symptoms_tool(
    store: MemoryStore, scope: MemoryScope, kind: str, top_k: int, embedder: Embedder | None
) -> BaseTool:
    async def search(
        symptoms: Annotated[
            str, Field(description="The symptoms seen, in your own words, plus a key error line.")
        ],
        component: Annotated[
            str | None, Field(description="Component showing the symptoms, or a suspected Origin.")
        ] = None,
        alert: Annotated[
            str | None, Field(description="Name of the alert rule that fired.")
        ] = None,
    ) -> str:
        hits = await search_by_symptoms(
            store,
            scope,
            kind,
            SymptomQuery(symptoms=symptoms, component=component, alert=alert),
            top_k=top_k,
            embedder=embedder,
        )
        logger.info("search_by_symptoms returned %d hints", len(hits))
        return json.dumps(
            {"note": _HINTS_NOTE, "hints": [hit.model_dump(mode="json") for hit in hits]}
        )

    return StructuredTool.from_function(
        coroutine=search,
        name="search_by_symptoms",
        description=(
            "Search this project's incident memory for past failures with similar symptoms. "
            "Call it once you have seen the symptoms. Returns up to "
            f"{top_k} Hints with their root cause, Origin, Remediations and RCA report ids."
        ),
    )
