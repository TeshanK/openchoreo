# Copyright 2026 The OpenChoreo Authors
# SPDX-License-Identifier: Apache-2.0

"""An OpenAI-compatible embeddings endpoint as incident memory's Embedder."""

from langchain_core.embeddings import Embeddings
from langchain_openai import OpenAIEmbeddings

from common.llm_auth import get_llm_api_key
from src.config import settings

# Embedding requests run inside report updates and Investigations; on failure,
# memory falls back to structured keys, so fail fast rather than retry long.
_TIMEOUT_SECONDS = 15
_MAX_RETRIES = 1


class LangChainEmbedder:
    def __init__(self, embeddings: Embeddings, model: str) -> None:
        self.embeddings = embeddings
        self.model = model

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return await self.embeddings.aembed_documents(texts)


def openai_compatible_embedder() -> LangChainEmbedder:
    """The embedder for `memory_embedding_model`, by default on the RCA model's endpoint and key."""
    model = settings.memory_embedding_model.removeprefix("openai:")
    embeddings = OpenAIEmbeddings(
        model=model,
        api_key=get_llm_api_key(
            settings, settings.memory_embedding_api_key or settings.rca_llm_api_key
        ),
        base_url=settings.memory_embedding_base_url or settings.rca_llm_base_url or None,
        # Send texts as they are: tokenizing with tiktoken fits only OpenAI's own models.
        check_embedding_ctx_length=False,
        timeout=_TIMEOUT_SECONDS,
        max_retries=_MAX_RETRIES,
    )
    return LangChainEmbedder(embeddings, model)
