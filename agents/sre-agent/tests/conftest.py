# Copyright 2026 The OpenChoreo Authors
# SPDX-License-Identifier: Apache-2.0

# Set env before importing any `src` module: config.Settings() and the
# module-level agents in src.agent.agent (each calls get_model()) are built at
# import time. Assigned directly, not via setdefault, so an ambient
# REPORT_BACKEND / SQL_BACKEND_URI can't leak in and break config validation.
import os

os.environ["RCA_MODEL_NAME"] = "openai:gpt-4o-mini"
os.environ["RCA_LLM_API_KEY"] = "test-key"
os.environ["REPORT_BACKEND"] = "sqlite"
os.environ["SQL_BACKEND_URI"] = ""

from collections.abc import AsyncIterator  # noqa: E402
from contextlib import asynccontextmanager  # noqa: E402
from uuid import uuid4  # noqa: E402

import pytest  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine  # noqa: E402

from common.memory import MemoryStore  # noqa: E402

# A superuser's postgresql+asyncpg:// URL on a Postgres server that has pgvector
# available, e.g. the pgvector/pgvector image. Without it the Postgres tests are skipped.
POSTGRES_URL = os.environ.get("MEMORY_TEST_POSTGRES_URL", "")

_POSTGRES = pytest.mark.skipif(not POSTGRES_URL, reason="MEMORY_TEST_POSTGRES_URL is not set")
MEMORY_BACKENDS = [
    "sqlite",
    pytest.param("postgres-pgvector", marks=_POSTGRES),
    pytest.param("postgres-without-pgvector", marks=_POSTGRES),
]


@asynccontextmanager
async def postgres_engine(*, pgvector: bool) -> AsyncIterator[AsyncEngine]:
    """An engine on a schema of its own, dropped afterwards.

    Without pgvector, it connects as a role that may not create extensions, as
    an agent's database user usually may not.
    """
    name = f"memory_test_{uuid4().hex}"
    url = make_url(POSTGRES_URL)
    admin = create_async_engine(url)
    try:
        async with admin.begin() as conn:
            await conn.execute(text(f"CREATE ROLE {name} LOGIN PASSWORD '{name}'"))
            await conn.execute(text(f"CREATE SCHEMA {name} AUTHORIZATION {name}"))
        engine = create_async_engine(
            url if pgvector else url.set(username=name, password=name),
            connect_args={"server_settings": {"search_path": name}},
        )
        try:
            yield engine
        finally:
            await engine.dispose()
            async with admin.begin() as conn:
                await conn.execute(text(f"DROP SCHEMA {name} CASCADE"))
                await conn.execute(text(f"DROP OWNED BY {name}"))  # privileges it was granted
                await conn.execute(text(f"DROP ROLE {name}"))
    finally:
        await admin.dispose()


@pytest.fixture(params=MEMORY_BACKENDS)
async def memory_store(request):
    """An initialized, empty incident-memory store, on each backend."""
    if request.param == "sqlite":
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        store = MemoryStore(engine)
        await store.initialize()
        yield store
        await engine.dispose()
        return
    async with postgres_engine(pgvector=request.param == "postgres-pgvector") as engine:
        store = MemoryStore(engine)
        await store.initialize()
        yield store
