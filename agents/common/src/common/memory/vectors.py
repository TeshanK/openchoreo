# Copyright 2026 The OpenChoreo Authors
# SPDX-License-Identifier: Apache-2.0

"""How embeddings are stored: pgvector's vector type on Postgres, float32 blobs without it."""

import logging
from typing import Any

import numpy as np
from pgvector.sqlalchemy import Vector
from sqlalchemy import Connection, Dialect, LargeBinary, inspect, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection
from sqlalchemy.types import TypeDecorator

logger = logging.getLogger(__name__)


class VectorBlob(TypeDecorator[Any]):
    """An embedding as float32 bytes."""

    impl = LargeBinary
    cache_ok = True

    def process_bind_param(
        self,
        value: list[float] | None,
        dialect: Dialect,  # noqa: ARG002
    ) -> bytes | None:
        return None if value is None else np.asarray(value, dtype=np.float32).tobytes()

    def process_result_value(
        self,
        value: bytes | None,
        dialect: Dialect,  # noqa: ARG002
    ) -> Any:
        return None if value is None else np.frombuffer(value, dtype=np.float32)


async def ensure_pgvector(conn: AsyncConnection, table: str) -> bool:
    """Whether the table's embeddings are, or when it is created should be, pgvector vectors.

    A table that exists keeps the type it was created with. For a new one, the
    vector extension is created if it is missing; without it (not installed on the
    server, or the database user may not create it) a warning is logged.
    """
    existing = await conn.run_sync(_embedding_type, table)
    if isinstance(existing, Vector):
        return True
    if isinstance(existing, LargeBinary):
        logger.warning(
            "%s was created without pgvector: its embeddings stay blobs, compared in the agent",
            table,
        )
        return False
    if existing is not None:
        raise RuntimeError(
            f"Can't read the embeddings in {table}: their type is not one this connection "
            "knows. If they are pgvector vectors, add the vector extension's schema to the "
            "database user's search_path."
        )
    try:
        async with conn.begin_nested():  # a failure must not end the caller's transaction
            await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        # It may be installed in a schema this connection's search_path leaves out.
        if await conn.scalar(text("SELECT to_regtype('vector') IS NOT NULL")):
            return True
        reason: object = "the vector extension's schema is not on the search_path"
    except DBAPIError as e:
        reason = e.orig
    logger.warning(
        "pgvector is not available: storing embeddings as blobs, compared in the agent (%s)",
        reason,
    )
    return False


def _embedding_type(conn: Connection, table: str) -> Any:
    """The type of an existing table's embeddings, None if there is no such table."""
    inspector = inspect(conn)
    if not inspector.has_table(table):
        return None
    return next(
        column["type"]
        for column in inspector.get_columns(table)
        if column["name"] == "symptom_embedding"
    )
