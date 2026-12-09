# Copyright 2026 The OpenChoreo Authors
# SPDX-License-Identifier: Apache-2.0

"""Raising Proposals. Deciding them comes later; pending Proposals change nothing in search."""

import uuid
from datetime import UTC, datetime

from common.memory.models import MemoryScope, Proposal
from common.memory.store import MemoryStore


class ProposalRefused(Exception):
    """The Proposal is not allowed, e.g. its Signature is not in the Investigation's project."""


async def propose_stale(
    store: MemoryStore,
    scope: MemoryScope,
    *,
    kind: str,
    signature_id: str,
    reason: str,
    report_id: str,
    at: datetime | None = None,
) -> Proposal:
    """Propose marking a Signature Stale, for an engineer to approve or decline.

    One pending Proposal per Signature: proposing it again adds the reason to
    the pending one, which keeps the report that first raised it. A Signature
    that is not of this kind in this project is refused as if it did not exist.
    """
    signature = await store.get(signature_id)
    if (
        signature is None
        or signature.kind != kind
        or (signature.namespace, signature.project) != (scope.namespace, scope.project)
    ):
        raise ProposalRefused(f"No Signature {signature_id} in this project")
    proposal = Proposal(
        id=uuid.uuid4().hex,
        namespace=scope.namespace,
        project=scope.project,
        action="stale",
        signature_ids=[signature_id],
        reason=reason,
        raised_by_report=report_id,
        created_at=at or datetime.now(UTC),
    )
    return await store.raise_proposal(proposal)
