# Copyright 2026 The OpenChoreo Authors
# SPDX-License-Identifier: Apache-2.0

"""Applying an engineer Outcome to memory."""

import uuid

from common.memory.models import Ref, Signature, SignatureDraft
from common.memory.store import MemoryStore


async def record_outcome(store: MemoryStore, draft: SignatureDraft, ref: Ref) -> Signature:
    """Record a Remediation Outcome as a new Signature.

    No matching yet: every Outcome starts its own Signature, with Cause verdict
    unreviewed and Remediation result unknown.
    """
    signature = Signature(
        **draft.model_dump(),
        id=uuid.uuid4().hex,
        refs=[ref],
        created_at=ref.at,
        last_seen_at=ref.at,
    )
    await store.add(signature)
    return signature
