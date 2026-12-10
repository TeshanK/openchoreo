# Copyright 2026 The OpenChoreo Authors
# SPDX-License-Identifier: Apache-2.0

"""Reading memory from outside an Investigation, with the caller's own permissions."""

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from common.memory.embeddings import Embedder
from common.memory.models import CauseVerdict, MemoryScope, Signature
from common.memory.retrieval import (
    ALERTING_COMPONENT_KEY,
    SearchResult,
    SymptomQuery,
    search_by_symptoms,
)
from common.memory.store import MemoryStore

# Checks one action on one project for the caller; raises when it is denied.
Authorize = Callable[[str, str, MemoryScope], Awaitable[None]]


class MemoryAccessDenied(Exception):
    """Refused without asking the PDP: no project, or a kind without permissions (fail closed)."""


@dataclass(frozen=True)
class KindPermissions:
    """The PDP resource type and actions that guard one kind of Signature: view to read it,
    update to change it (Outcomes, Remediation results, notes, Proposal decisions)."""

    resource_type: str
    view: str
    update: str


class MemoryReader:
    """Reads for one caller. Every read is authorized on exactly one project before it runs."""

    def __init__(
        self,
        store: MemoryStore,
        permissions: Mapping[str, KindPermissions],
        authorize: Authorize,
        *,
        top_k: int = 3,
        embedder: Embedder | None = None,
    ) -> None:
        self._store = store
        self._permissions = permissions
        self._authorize = authorize
        self._top_k = top_k
        self._embedder = embedder

    async def list_signatures(
        self,
        scope: MemoryScope,
        kind: str,
        *,
        component: str | None = None,
        since: datetime | None = None,
        cause_verdict: CauseVerdict | None = None,
    ) -> list[Signature]:
        """The project's Signatures, Stale ones included, last seen newest first.

        component matches an Origin or the alerting component; since keeps those
        last seen at or after it (a time without a zone is UTC).
        """
        await self._authorize_view(scope, kind)
        signatures = [
            s
            for s in await self._store.candidates(scope, kind, include_stale=True)
            if (
                not component
                or component in s.origins
                or component == s.keys.get(ALERTING_COMPONENT_KEY)
            )
            and (since is None or _utc(s.last_seen_at) >= _utc(since))
            and (cause_verdict is None or s.cause_verdict == cause_verdict)
        ]
        signatures.sort(key=lambda s: _utc(s.last_seen_at), reverse=True)
        return signatures

    async def search(self, scope: MemoryScope, kind: str, query: SymptomQuery) -> SearchResult:
        """Free-text search of one project, ranked as the agent's search_by_symptoms tool."""
        await self._authorize_view(scope, kind)
        return await search_by_symptoms(
            self._store, scope, kind, query, top_k=self._top_k, embedder=self._embedder
        )

    async def get_signature(self, signature_id: str) -> Signature | None:
        """One Signature, checked on its own project; denied if it has none."""
        signature = await self._store.get(signature_id)
        if signature is not None:
            await self._authorize_own_projects([signature])
        return signature

    async def by_report(self, report_id: str) -> list[Signature]:
        """The Signatures with a Ref to an RCA report, checked on their own project."""
        signatures = await self._store.by_report(report_id)
        await self._authorize_own_projects(signatures)
        return signatures

    async def _authorize_own_projects(self, signatures: list[Signature]) -> None:
        """One check per project and kind among the Signatures; none without a project."""
        checked: set[tuple[str, str, str]] = set()
        for signature in signatures:
            if not signature.namespace or not signature.project:
                raise MemoryAccessDenied(f"Signature {signature.id} has no project")
            key = (signature.namespace, signature.project, signature.kind)
            if key not in checked:
                checked.add(key)
                await self._authorize_view(
                    MemoryScope(namespace=signature.namespace, project=signature.project),
                    signature.kind,
                )

    async def _authorize_view(self, scope: MemoryScope, kind: str) -> None:
        permissions = self._permissions.get(kind)
        if permissions is None:
            raise MemoryAccessDenied(f"No permissions configured for kind {kind!r}")
        await self._authorize(permissions.view, permissions.resource_type, scope)


def signature_view(signature: Signature) -> dict[str, Any]:
    """A Signature as readers see it: everything but its embeddings."""
    return signature.model_dump(
        mode="json", exclude={"symptom_embedding", "cause_embedding", "embedding_model"}
    )


def signatures_view(signatures: list[Signature]) -> dict[str, Any]:
    return {"signatures": [signature_view(s) for s in signatures]}


def _utc(at: datetime) -> datetime:
    return at.replace(tzinfo=UTC) if at.tzinfo is None else at
