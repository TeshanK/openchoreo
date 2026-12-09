# Copyright 2026 The OpenChoreo Authors
# SPDX-License-Identifier: Apache-2.0

"""The SRE agent's memory store, and recording engineer Outcomes on RCA reports."""

import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from langchain.agents.middleware import AgentMiddleware
from sqlalchemy.ext.asyncio import create_async_engine

from common.memory import MemoryMiddleware, MemoryScope, MemoryStore, record_outcome
from src.config import settings
from src.helpers import AlertScope
from src.memory.incident import KIND, remediation_outcome

logger = logging.getLogger(__name__)

_store: MemoryStore | None = None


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


def memory_investigation_middleware() -> list[Callable[[AlertScope, str], AgentMiddleware]]:
    """Per-Investigation middleware giving the RCA agent memory search, bound to its project."""
    if not settings.memory_enabled:
        return []

    def build(scope: AlertScope, _report_id: str) -> AgentMiddleware:
        return MemoryMiddleware(
            get_memory_store(),
            MemoryScope(namespace=scope.namespace, project=scope.project),
            kind=KIND,
            top_k=settings.memory_top_k,
        )

    return [build]


def recording_enabled() -> bool:
    return settings.memory_enabled and settings.memory_record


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
            signature = await record_outcome(get_memory_store(), *outcome)
            logger.info(
                "Recorded Signature %s from report %s action %d",
                signature.id,
                stored.get("reportId"),
                index,
            )
        except Exception:
            logger.exception(
                "Failed to record memory for report %s action %d", stored.get("reportId"), index
            )
