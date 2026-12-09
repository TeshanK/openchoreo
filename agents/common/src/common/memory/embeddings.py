# Copyright 2026 The OpenChoreo Authors
# SPDX-License-Identifier: Apache-2.0

"""Embedding texts for memory search. No provider dependency: the agent supplies one."""

import logging
from typing import Protocol

import numpy as np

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
    [vector] = await embed_all_or_none(embedder, [text])
    return vector


async def embed_all_or_none(
    embedder: Embedder | None, texts: list[str]
) -> list[list[float] | None]:
    """Each text's embedding, in one call: None for a blank text, and for all when it fails."""
    to_embed = [text for text in texts if text.strip()]
    if embedder is None or not to_embed:
        return [None] * len(texts)
    try:
        vectors = iter(await embedder.embed(to_embed))
    except Exception:
        logger.warning("Embedding failed; falling back to structured keys", exc_info=True)
        return [None] * len(texts)
    return [next(vectors) if text.strip() else None for text in texts]


def cosine(a: list[float] | None, b: list[float] | None) -> float | None:
    """Cosine similarity, or None when either is missing or their sizes differ."""
    if a is None or b is None or len(a) != len(b):
        return None
    left = np.asarray(a, dtype=np.float32)
    right = np.asarray(b, dtype=np.float32)
    norms = float(np.linalg.norm(left) * np.linalg.norm(right))
    return float(np.dot(left, right) / norms) if norms else 0.0
