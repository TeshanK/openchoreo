# Copyright 2026 The OpenChoreo Authors
# SPDX-License-Identifier: Apache-2.0

"""Embedding texts for memory search. No provider dependency: the agent supplies one."""

import logging
from typing import Protocol

logger = logging.getLogger(__name__)


class Embedder(Protocol):
    # Stored on each Signature; only embeddings from the same model are compared.
    model: str

    async def embed(self, texts: list[str]) -> list[list[float]]: ...


async def embed_or_none(embedder: Embedder | None, text: str) -> list[float] | None:
    """The text's embedding, or None without an embedder or text, or when embedding fails.

    Memory falls back to structured keys without an embedding, so a failure is
    logged and never raised.
    """
    if embedder is None or not text.strip():
        return None
    try:
        [vector] = await embedder.embed([text])
    except Exception:
        logger.warning("Embedding failed; falling back to structured keys", exc_info=True)
        return None
    return vector
