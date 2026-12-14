# Copyright 2026 The OpenChoreo Authors
# SPDX-License-Identifier: Apache-2.0

"""What MemoryStore does only on Postgres: how embeddings are stored, locks and the Refs index.

The memory suites run on Postgres too, with and without pgvector: see memory_store in conftest.
"""

import asyncio
import logging
from datetime import UTC, datetime

import pytest
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from common.memory import MemoryScope, MemoryStore, Ref, Signature
from tests.conftest import POSTGRES_URL, postgres_engine

pytestmark = pytest.mark.skipif(not POSTGRES_URL, reason="MEMORY_TEST_POSTGRES_URL is not set")

AT = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
SHOP = MemoryScope(namespace="ns", project="shop")


def _ref(report_id: str) -> Ref:
    return Ref(
        source="alert",
        alert_id=f"alert-{report_id}",
        report_id=report_id,
        outcome="remediation_applied",
        by="alice",
        at=AT,
    )


def _signature(id_: str = "sig-1", **overrides) -> Signature:
    return Signature(
        **{
            "id": id_,
            "agent": "sre-agent",
            "kind": "incident",
            "namespace": "ns",
            "project": "shop",
            "origins": ["orders-db"],
            "keys": {},
            "symptom_text": "connection refused",
            "symptom_embedding": [0.8, 0.6],
            "cause_text": "connection limit reached",
            "cause_embedding": [0.6, 0.8],
            "embedding_model": "m",
            "remediation": None,
            "refs": [_ref("report-1")],
            "body": {},
            "created_at": AT,
            "last_seen_at": AT,
            **overrides,
        }
    )


async def _schema(engine: AsyncEngine) -> str:
    async with engine.connect() as conn:
        return await conn.scalar(text("SELECT current_schema()"))


async def _embedding_types(store: MemoryStore) -> set[str]:
    async with store.engine.connect() as conn:
        rows = await conn.execute(
            text(
                "SELECT format_type(atttypid, atttypmod) FROM pg_attribute "
                "WHERE attrelid = 'memory_signatures'::regclass AND attname LIKE '%_embedding'"
            )
        )
        return set(rows.scalars())


async def _similarity(store: MemoryStore) -> float | None:
    [(_, similarity)] = await store.symptom_similarities(SHOP, "incident", [1.0, 0.0], "m")
    return similarity


async def test_embeddings_are_stored_in_unsized_vector_columns():
    async with postgres_engine(pgvector=True) as engine:
        store = MemoryStore(engine)
        await store.initialize()

        assert await _embedding_types(store) == {"vector"}


async def test_without_the_extension_embeddings_are_blobs_and_a_warning_is_logged(caplog):
    async with postgres_engine(pgvector=False) as engine:
        store = MemoryStore(engine)
        with caplog.at_level(logging.WARNING):
            await store.initialize()
        await store.add(_signature())

        assert await _embedding_types(store) == {"bytea"}
        assert "pgvector" in caplog.text
        assert await _similarity(store) == pytest.approx(0.8)


async def test_a_catalog_started_without_the_extension_stays_readable_once_it_is_there(caplog):
    async with postgres_engine(pgvector=False) as engine:
        before = MemoryStore(engine)
        await before.initialize()
        await before.add(_signature())
        schema = engine.url.username

        # An administrator installs the extension where the agent's role finds it.
        async with postgres_engine(pgvector=True) as admin, admin.begin() as conn:
            await conn.execute(text(f"CREATE EXTENSION vector SCHEMA {schema}"))
        after = MemoryStore(engine)
        await after.initialize()
        await after.add(_signature("sig-2"))

        assert (await after.get("sig-1")).symptom_embedding == pytest.approx([0.8, 0.6])
        similarities = await after.symptom_similarities(SHOP, "incident", [1.0, 0.0], "m")
        assert {s.id: sim for s, sim in similarities} == {
            "sig-1": pytest.approx(0.8),
            "sig-2": pytest.approx(0.8),
        }


async def test_an_extension_an_administrator_installed_is_used_by_a_role_that_cannot_create_it():
    async with postgres_engine(pgvector=False) as engine, postgres_engine(pgvector=True) as admin:
        async with admin.begin() as conn:
            await conn.execute(text(f"CREATE EXTENSION vector SCHEMA {engine.url.username}"))
        store = MemoryStore(engine)
        await store.initialize()
        await store.add(_signature())

        assert await _embedding_types(store) == {"vector"}
        assert await _similarity(store) == pytest.approx(0.8)


@pytest.mark.parametrize("pgvector", [True, False])
async def test_outcomes_attaching_at_once_lose_no_report(pgvector):
    async with postgres_engine(pgvector=pgvector) as engine:
        store = MemoryStore(engine)
        await store.initialize()
        await store.add(_signature())

        reports = [f"report-{i}" for i in range(2, 12)]
        await asyncio.gather(*(store.attach("sig-1", _ref(report)) for report in reports))

        refs = (await store.get("sig-1")).refs
        assert {ref.report_id for ref in refs} == {"report-1", *reports}


async def test_an_agent_with_its_own_role_shares_the_tables_another_agent_created():
    async with postgres_engine(pgvector=True) as engine, postgres_engine(pgvector=False) as other:
        sre = MemoryStore(engine)
        await sre.initialize()
        await sre.add(_signature("sig-1"))
        schema, role = await _schema(engine), other.url.username
        async with engine.begin() as conn:
            await conn.execute(text(f"GRANT USAGE ON SCHEMA {schema} TO {role}"))
            await conn.execute(
                text(f"GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA {schema} TO {role}")
            )
        shared = create_async_engine(
            other.url, connect_args={"server_settings": {"search_path": schema}}
        )
        try:
            finops = MemoryStore(shared)
            await finops.initialize()
            await finops.add(_signature("sig-2", agent="finops-agent", kind="cost"))
        finally:
            await shared.dispose()

        assert (await sre.get("sig-1")).agent == "sre-agent"
        assert (await sre.get("sig-2")).agent == "finops-agent"
        assert [s.id for s in await sre.candidates(SHOP, "incident")] == ["sig-1"]


@pytest.mark.parametrize("pgvector", [True, False])
async def test_agents_can_start_on_an_empty_database_at_once(pgvector):
    async with postgres_engine(pgvector=pgvector) as engine:
        stores = [MemoryStore(engine) for _ in range(4)]
        await asyncio.gather(*(store.initialize() for store in stores))

        for i, store in enumerate(stores):
            await store.add(_signature(f"sig-{i}"))
        assert len(await stores[0].candidates(SHOP, "incident")) == 4


async def test_vector_tables_whose_extension_is_off_the_search_path_are_refused_at_startup():
    async with (
        postgres_engine(pgvector=True) as engine,
        postgres_engine(pgvector=True) as elsewhere,
    ):
        await MemoryStore(engine).initialize()
        async with engine.begin() as conn:
            await conn.execute(
                text(f"ALTER EXTENSION vector SET SCHEMA {await _schema(elsewhere)}")
            )

        with pytest.raises(RuntimeError, match="search_path"):
            await MemoryStore(engine).initialize()


async def test_signatures_of_a_report_are_found_through_an_index():
    async with postgres_engine(pgvector=True) as engine:
        store = MemoryStore(engine)
        await store.initialize()
        executed = []
        event.listen(
            engine.sync_engine,
            "before_cursor_execute",
            lambda _conn, _cursor, statement, parameters, *_: executed.append(
                (statement, parameters)
            ),
        )
        await store.by_report("report-1")
        statement, parameters = executed[-1]

        async with engine.connect() as conn:
            await conn.execute(text("SET enable_seqscan = off"))
            plan = await conn.exec_driver_sql(f"EXPLAIN {statement}", parameters)
            assert "idx_memory_signatures_refs" in "\n".join(plan.scalars())
