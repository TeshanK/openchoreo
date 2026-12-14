# Copyright 2026 The OpenChoreo Authors
# SPDX-License-Identifier: Apache-2.0

"""The SRE agent's memory store, and recording engineer Outcomes on RCA reports."""

import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any, Literal

from langchain.agents.middleware import AgentMiddleware, AgentState
from langgraph.runtime import Runtime
from sqlalchemy.ext.asyncio import create_async_engine

from common.auth.authz_models import ResourceHierarchy
from common.memory import (
    CauseQuery,
    Embedder,
    MemoryEditor,
    MemoryMiddleware,
    MemoryReader,
    MemoryScope,
    MemoryStore,
    SearchResult,
    Signature,
    hints_view,
    record_cause_outcome,
    record_outcome,
    search_by_cause,
)
from common.memory.retrieval import entity_name
from src.config import settings
from src.helpers import AlertScope
from src.memory.incident import (
    KIND,
    PERMISSIONS,
    cause_outcome,
    confirmed_hints,
    remediation_outcome,
)
from src.models.rca_report import (
    HintVerdict,
    MemoryHint,
    RCAReport,
    RCAReportWithMemory,
    RootCauseIdentified,
    RootCauseWithMemory,
)

logger = logging.getLogger(__name__)

_store: MemoryStore | None = None
_embedder: Embedder | None = None

# Notes on the memory_hints entries added for the agent: they say it gave no verdict itself.
_NOT_CHECKED_NOTE = "The Investigation recorded no verdict for these Signatures."
_RULED_OUT_NOTE = (
    "Engineers marked this cause wrong. The Investigation recorded no verdict for these Signatures."
)


def get_memory_store() -> MemoryStore:
    global _store
    if _store is None:
        if settings.memory_db_url:
            engine = create_async_engine(settings.memory_db_url)
        else:
            from src.clients.backend.sql_backend import get_sql_backend

            engine = get_sql_backend().engine
        _store = MemoryStore(engine)
    return _store


def get_embedder() -> Embedder | None:
    """The symptom embedder, or None when no embedding model is configured."""
    global _embedder
    if not settings.memory_embedding_model:
        return None
    if _embedder is None:
        from src.memory import embedder

        try:
            _embedder = embedder.openai_compatible_embedder()
        except Exception:
            # A bad embedding config must not fail Investigations or report updates.
            logger.exception("Could not build the memory embedder; searching by structured keys")
            return None
    return _embedder


class InvestigationMemoryMiddleware(MemoryMiddleware):
    """The memory tools, and a report that accounts for every Hint they returned."""

    def after_agent(
        self,
        state: AgentState,
        runtime: Runtime,  # noqa: ARG002
    ) -> dict[str, Any] | None:
        report = state.get("structured_response")
        if not isinstance(report, RCAReportWithMemory):
            return None
        missing = _missing_hints(report, self.search_results)
        if not missing:
            return None
        logger.info("Adding %d Hints the report's memory_hints left out", len(missing))
        return {
            "structured_response": report.model_copy(
                update={"memory_hints": [*report.memory_hints, *missing]}
            )
        }


def _missing_hints(
    report: RCAReportWithMemory, search_results: list[SearchResult]
) -> list[MemoryHint]:
    """An entry for each Hint returned with Signatures the report's memory_hints leaves out.

    The model doesn't always follow the prompt's rule to give every Hint a verdict. An entry
    lists only the Signatures left out: a verdict on others of the Hint isn't assumed for them.
    """
    listed = {id_ for hint in report.memory_hints for id_ in hint.signature_ids}
    missing = []
    for result in search_results:
        returned = [(hit, HintVerdict.NOT_CHECKED, _NOT_CHECKED_NOTE) for hit in result.hints]
        returned += [(hit, HintVerdict.RULED_OUT, _RULED_OUT_NOTE) for hit in result.ruled_out]
        for hit, verdict, note in returned:
            signature_ids = [id_ for id_ in hit.signature_ids if id_ not in listed]
            if signature_ids:
                listed.update(signature_ids)
                missing.append(MemoryHint(signature_ids=signature_ids, verdict=verdict, note=note))
    return missing


def memory_investigation_middleware() -> list[Callable[[AlertScope, str], AgentMiddleware]]:
    """Per-Investigation middleware giving the RCA agent memory tools, bound to its project."""
    if not settings.memory_enabled:
        return []

    def build(scope: AlertScope, report_id: str) -> AgentMiddleware:
        return InvestigationMemoryMiddleware(
            get_memory_store(),
            MemoryScope(namespace=scope.namespace, project=scope.project),
            report_id=report_id,
            kind=KIND,
            top_k=settings.memory_top_k,
            embedder=get_embedder(),
        )

    return [build]


async def cause_hints(scope: AlertScope, report: RCAReport) -> list[dict[str, Any]]:
    """Memory's Hints for each of the report's root causes, from search_by_cause.

    Gives the remediation agent the Remediations engineers applied or dismissed
    for the same cause and whether they worked, without relying on the RCA agent
    to have searched by cause.
    """
    if not settings.memory_enabled or not isinstance(report.result, RootCauseIdentified):
        return []
    found = []
    for root_cause in report.result.root_causes:
        # Untagged, as memory stores Origins, so they compare with the Hints' as written.
        origins = (
            [entity_name(o) for o in root_cause.origins]
            if isinstance(root_cause, RootCauseWithMemory)
            else []
        )
        try:
            hits = await search_by_cause(
                get_memory_store(),
                MemoryScope(namespace=scope.namespace, project=scope.project),
                KIND,
                CauseQuery(cause=root_cause.summary, origin=origins[0] if origins else None),
                top_k=settings.memory_top_k,
                embedder=get_embedder(),
            )
        except Exception:
            # A memory failure must not fail the remediation.
            logger.exception("search_by_cause failed for root cause %r", root_cause.summary)
            continue
        if hits.hints or hits.ruled_out:
            found.append({"root_cause": root_cause.summary, "origins": origins, **hints_view(hits)})
    logger.info(
        "Memory has Hints for %d of %d root causes", len(found), len(report.result.root_causes)
    )
    return found


class MemoryNotEnabled(Exception):
    """A memory read while memory_enabled is off, or an Outcome while recording is off."""


class NotRecordable(Exception):
    """An Outcome on a report memory can't record: it has no identified root cause."""


# The caller's PDP check of one action on one resource hierarchy; raises when denied.
HierarchyCheck = Callable[[str, str, ResourceHierarchy], Awaitable[Any]]


def memory_reader(check: HierarchyCheck) -> MemoryReader:
    """Reads for one caller, each checked on its project with check; refused while memory is off."""
    if not settings.memory_enabled:
        raise MemoryNotEnabled("Incident memory is not enabled")
    return MemoryReader(
        get_memory_store(),
        PERMISSIONS,
        _on_project(check),
        top_k=settings.memory_top_k,
        embedder=get_embedder(),
    )


def memory_editor(check: HierarchyCheck) -> MemoryEditor:
    """Remediation results and notes for one caller, each checked on the Signature's project
    with check; refused while recording is off."""
    require_recording()
    return MemoryEditor(get_memory_store(), PERMISSIONS, _on_project(check))


def _on_project(check: HierarchyCheck) -> Callable[[str, str, MemoryScope], Awaitable[None]]:
    async def authorize(action: str, resource_type: str, scope: MemoryScope) -> None:
        await check(
            action,
            resource_type,
            ResourceHierarchy(namespace=scope.namespace, project=scope.project),
        )

    return authorize


def recording_enabled() -> bool:
    return settings.memory_enabled and settings.memory_record


def require_recording() -> None:
    if not recording_enabled():
        raise MemoryNotEnabled("Recording incident memory is not enabled")


async def record_cause(
    stored: dict[str, Any],
    verdict: Literal["correct", "incorrect"],
    *,
    by: str,
    root_cause: str | None = None,
    origin: str | None = None,
) -> list[Signature]:
    """Record an engineer's cause Outcome on a stored report: the Signatures it set or recorded.

    Unlike a report action update, a failure is raised to the caller: recording
    is all this Outcome does.
    """
    require_recording()
    outcome = cause_outcome(
        stored, verdict, by=by, at=datetime.now(UTC), root_cause=root_cause, origin=origin
    )
    if outcome is None:
        raise NotRecordable(
            f"Report {stored.get('reportId')} has no identified root cause to confirm or mark wrong"
        )
    draft, ref, correction = outcome
    signatures = await record_cause_outcome(
        get_memory_store(),
        draft,
        ref,
        get_embedder(),
        correction=correction,
        confirmed_hints=confirmed_hints(stored),
    )
    logger.info(
        "Recorded %s on report %s in Signatures %s",
        ref.outcome,
        ref.report_id,
        [signature.id for signature in signatures],
    )
    return signatures


async def record_action_outcomes(
    stored: dict[str, Any], action_indices: list[int], by: str
) -> None:
    """Record each applied or dismissed action as a Remediation Outcome.

    Never raises: a recording failure is logged and must not fail the report update.
    """
    if not recording_enabled():
        return
    at = datetime.now(UTC)
    for index in action_indices:
        try:
            outcome = remediation_outcome(stored, index, by=by, at=at)
            if outcome is None:
                continue
            signature = await record_outcome(
                get_memory_store(),
                *outcome,
                embedder=get_embedder(),
                confirmed_hints=confirmed_hints(stored),
            )
            logger.info(
                "Recorded report %s action %d in Signature %s",
                stored.get("reportId"),
                index,
                signature.id,
            )
        except Exception:
            logger.exception(
                "Failed to record memory for report %s action %d", stored.get("reportId"), index
            )
