# Copyright 2026 The OpenChoreo Authors
# SPDX-License-Identifier: Apache-2.0

"""Memory tools for one Investigation, bound to its project and RCA report."""

import json
import logging
from typing import Annotated

from langchain.agents.middleware import AgentMiddleware
from langchain_core.tools import BaseTool, StructuredTool
from pydantic import Field

from common.memory.embeddings import Embedder
from common.memory.models import MemoryScope
from common.memory.proposals import ProposalRefused, propose_stale
from common.memory.retrieval import (
    CauseQuery,
    SearchResult,
    SymptomQuery,
    hints_view,
    search_by_cause,
    search_by_symptoms,
)
from common.memory.store import MemoryStore

logger = logging.getLogger(__name__)


class MemoryMiddleware(AgentMiddleware):
    """Registers the memory tools. Never records: only engineer Outcomes do.

    `search_results` holds what the Investigation's memory searches returned, in order,
    because summarization can drop their tool messages from the conversation.
    """

    def __init__(
        self,
        store: MemoryStore,
        scope: MemoryScope,
        *,
        report_id: str,
        kind: str,
        top_k: int,
        embedder: Embedder | None = None,
    ) -> None:
        super().__init__()
        self.search_results: list[SearchResult] = []
        self.tools = [
            _search_by_symptoms_tool(store, scope, kind, top_k, embedder, self.search_results),
            _search_by_cause_tool(store, scope, kind, top_k, embedder, self.search_results),
            _propose_stale_tool(store, scope, kind, report_id),
        ]


def _search_by_symptoms_tool(
    store: MemoryStore,
    scope: MemoryScope,
    kind: str,
    top_k: int,
    embedder: Embedder | None,
    search_results: list[SearchResult],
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
        search_results.append(hits)
        logger.info(
            "search_by_symptoms returned %d hints, %d ruled out",
            len(hits.hints),
            len(hits.ruled_out),
        )
        return json.dumps(hints_view(hits))

    return StructuredTool.from_function(
        coroutine=search,
        name="search_by_symptoms",
        description=(
            "Search this project's incident memory for past failures with similar symptoms. "
            "Call it once you have seen the symptoms. Returns up to "
            f"{top_k} Hints with their root cause, Origin, Remediations and RCA report ids, "
            "and apart from them, under ruled_out, causes engineers marked wrong."
        ),
    )


def _search_by_cause_tool(
    store: MemoryStore,
    scope: MemoryScope,
    kind: str,
    top_k: int,
    embedder: Embedder | None,
    search_results: list[SearchResult],
) -> BaseTool:
    async def search(
        cause: Annotated[str, Field(description="Your candidate root cause, in your own words.")],
        origin: Annotated[
            str | None,
            Field(description="Component or Resource where you think the cause lives."),
        ] = None,
    ) -> str:
        hits = await search_by_cause(
            store,
            scope,
            kind,
            CauseQuery(cause=cause, origin=origin),
            top_k=top_k,
            embedder=embedder,
        )
        search_results.append(hits)
        logger.info(
            "search_by_cause returned %d hints, %d ruled out", len(hits.hints), len(hits.ruled_out)
        )
        return json.dumps(hints_view(hits))

    return StructuredTool.from_function(
        coroutine=search,
        name="search_by_cause",
        description=(
            "Search this project's incident memory for a candidate root cause. Call it once "
            f"you have a hypothesis. Returns up to {top_k} Hints, one per past cause, each "
            "listing the Remediations engineers applied or dismissed and whether they worked, "
            "with RCA report ids. A Remediation that didn't work is a negative Hint, and so is "
            "a cause engineers marked wrong, returned apart under ruled_out."
        ),
    )


def _propose_stale_tool(
    store: MemoryStore, scope: MemoryScope, kind: str, report_id: str
) -> BaseTool:
    async def propose(
        signature_id: Annotated[str, Field(description="A Signature id from a Hint.")],
        reason: Annotated[
            str,
            Field(description="What no longer exists, and how you checked its current state."),
        ],
    ) -> str:
        try:
            proposal = await propose_stale(
                store,
                scope,
                kind=kind,
                signature_id=signature_id,
                reason=reason,
                report_id=report_id,
            )
        except ProposalRefused as e:
            return json.dumps({"error": str(e)})
        except Exception:
            # A memory failure must not fail the Investigation.
            logger.exception("propose_stale failed for %s", signature_id)
            return json.dumps({"error": "Could not raise the Proposal; carry on without it."})
        logger.info("propose_stale raised Proposal %s for %s", proposal.id, signature_id)
        return json.dumps(
            {
                "proposal_id": proposal.id,
                "status": proposal.status,
                "note": "An engineer will approve or decline it. Until then search is unchanged.",
            }
        )

    return StructuredTool.from_function(
        coroutine=propose,
        name="propose_stale",
        description=(
            "Propose marking a Hint's Signature Stale when its Origin or configuration no "
            "longer exists. An engineer approves or declines it; it changes nothing until then."
        ),
    )
