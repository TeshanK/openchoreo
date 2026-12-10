# Copyright 2026 The OpenChoreo Authors
# SPDX-License-Identifier: Apache-2.0

"""An engineer's Remediation result and notes on a Signature."""

from collections.abc import Mapping
from datetime import UTC, datetime

from common.memory.models import MemoryScope, Note, SettableRemediationResult, Signature
from common.memory.reads import Authorize, KindPermissions, MemoryAccessDenied
from common.memory.store import MemoryStore


class RemediationResultRefused(Exception):
    """A Remediation result for a Signature whose Remediation wasn't applied, or that has none."""


class MemoryEditor:
    """Changes for one caller, each authorized with update on the Signature's own project."""

    def __init__(
        self,
        store: MemoryStore,
        permissions: Mapping[str, KindPermissions],
        authorize: Authorize,
    ) -> None:
        self._store = store
        self._permissions = permissions
        self._authorize = authorize

    async def set_remediation_result(
        self, signature_id: str, result: SettableRemediationResult
    ) -> Signature | None:
        """Set whether the Signature's Remediation worked; None if there is no such Signature."""
        signature = await self._store.get(signature_id)
        if signature is None:
            return None
        await self._authorize_update(signature)
        if signature.remediation is None or signature.remediation.decision != "applied":
            raise RemediationResultRefused(
                f"Signature {signature_id} has no applied Remediation to give a result"
            )
        return await self._store.set_remediation_result(signature_id, result)

    async def add_note(self, signature_id: str, text: str, *, by: str) -> Signature | None:
        """Add a note to the Signature, by its author and now; nothing else changes.

        None if there is no such Signature.
        """
        signature = await self._store.get(signature_id)
        if signature is None:
            return None
        await self._authorize_update(signature)
        return await self._store.add_note(
            signature_id, Note(author=by, at=datetime.now(UTC), text=text)
        )

    async def _authorize_update(self, signature: Signature) -> None:
        """update on the Signature's own project; denied without a project or permissions."""
        if not signature.namespace or not signature.project:
            raise MemoryAccessDenied(f"Signature {signature.id} has no project")
        permissions = self._permissions.get(signature.kind)
        if permissions is None:
            raise MemoryAccessDenied(f"No permissions configured for kind {signature.kind!r}")
        await self._authorize(
            permissions.update,
            permissions.resource_type,
            MemoryScope(namespace=signature.namespace, project=signature.project),
        )
