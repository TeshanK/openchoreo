# Copyright 2026 The OpenChoreo Authors
# SPDX-License-Identifier: Apache-2.0

"""SQLAlchemy store for Signatures and Proposals, on the agent's own engine (SQLite or Postgres).

Postgres is shared by several agents when they use one database: each Signature
names the agent that recorded it.
"""

import json
import logging
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

import numpy as np
from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    Boolean,
    Column,
    ColumnElement,
    Double,
    Index,
    MetaData,
    String,
    Table,
    Text,
    and_,
    case,
    cast,
    exists,
    func,
    or_,
    select,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from sqlalchemy.types import TypeEngine

from common.memory.embeddings import cosine
from common.memory.models import (
    CAUSE_OUTCOMES,
    MemoryScope,
    Note,
    Proposal,
    Ref,
    Remediation,
    RemediationResult,
    Signature,
    cause_verdict_of,
    is_cause_outcome_of,
    lists_report,
)
from common.memory.vectors import VectorBlob, ensure_pgvector

logger = logging.getLogger(__name__)

metadata = MetaData()

memory_proposals = Table(
    "memory_proposals",
    metadata,
    Column("id", String, primary_key=True),
    Column("namespace", String, nullable=False),
    Column("project", String, nullable=False),
    Column("action", String, nullable=False),
    Column("signature_ids", Text, nullable=False),
    Column("reason", Text, nullable=False),
    Column("raised_by_report", String, nullable=True),
    Column("status", String, nullable=False),
    Column("created_at", String, nullable=False),
    Column("decided_by", String, nullable=True),
    Column("decided_at", String, nullable=True),
    Index("idx_memory_proposals_scope_status", "namespace", "project", "status"),
)

# Postgres only; its expression is the one by_report's containment query searches. Not part of
# the table, so that a table created before it gets it too.
_REFS_INDEX = "idx_memory_signatures_refs"
_CREATE_REFS_INDEX = (
    f"CREATE INDEX {_REFS_INDEX} ON memory_signatures "
    "USING gin (CAST(refs AS JSONB) jsonb_path_ops)"
)

# Key of the Postgres advisory lock held while the tables are created: any fixed number.
_INITIALIZE_LOCK = 0x6D656D6F7279  # "memory"

# How many Signatures compared by embedding a search ranks, the most alike first. Far more
# than a search returns, so that boosts and grouping by cause have enough to choose from.
_MOST_ALIKE = 50


def _signatures_table(embedding: TypeEngine[Any]) -> Table:
    return Table(
        "memory_signatures",
        MetaData(),
        Column("id", String, primary_key=True),
        Column("agent", String, nullable=False),
        Column("kind", String, nullable=False),
        Column("namespace", String, nullable=False),
        Column("project", String, nullable=False),
        Column("origins", Text, nullable=False),
        Column("keys", Text, nullable=False),
        Column("symptom_text", Text, nullable=False),
        Column("symptom_embedding", embedding, nullable=True),
        Column("cause_text", Text, nullable=False),
        Column("cause_embedding", embedding, nullable=True),
        Column("embedding_model", String, nullable=True),
        Column("remediation", Text, nullable=True),
        Column("cause_verdict", String, nullable=False),
        Column("remediation_result", String, nullable=False),
        Column("stale", Boolean, nullable=False),
        Column("refs", Text, nullable=False),
        Column("body", Text, nullable=False),
        Column("notes", Text, nullable=False),
        Column("created_at", String, nullable=False),
        Column("last_seen_at", String, nullable=False),
        Index("idx_memory_signatures_scope_kind", "namespace", "project", "kind"),
    )


class MemoryStore:
    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine
        self._is_sqlite = engine.dialect.name == "sqlite"
        self._use_vectors(False)

    def _use_vectors(self, pgvector: bool) -> None:
        self._pgvector = pgvector
        self._signatures = _signatures_table(Vector() if pgvector else VectorBlob())

    async def initialize(self) -> None:
        """Create the tables that are missing, and find out how this database stores embeddings."""
        if self._is_sqlite and (db_path := str(self.engine.url.database or "")) not in (
            "",
            ":memory:",
        ):
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        async with self.engine.begin() as conn:
            if not self._is_sqlite:
                # One at a time: agents sharing the database may start together.
                await conn.execute(select(func.pg_advisory_xact_lock(_INITIALIZE_LOCK)))
                self._use_vectors(await ensure_pgvector(conn, self._signatures.name))
            await conn.run_sync(metadata.create_all)
            await conn.run_sync(self._signatures.metadata.create_all)
            # Looked up first: IF NOT EXISTS still fails for a role that doesn't own the table.
            if not self._is_sqlite and not await conn.scalar(select(func.to_regclass(_REFS_INDEX))):
                await conn.execute(text(_CREATE_REFS_INDEX))
        logger.info(
            "Memory store initialized on %s, embeddings as %s",
            self.engine.dialect.name,
            "pgvector vectors" if self._pgvector else "blobs",
        )

    async def add(self, signature: Signature) -> None:
        async with self.engine.begin() as conn:
            await conn.execute(self._signatures.insert().values(**_to_row(signature)))

    async def get(self, signature_id: str) -> Signature | None:
        stmt = select(self._signatures).where(self._signatures.c.id == signature_id)
        async with self.engine.connect() as conn:
            row = (await conn.execute(stmt)).mappings().fetchone()
        return _from_row(row) if row else None

    async def by_report(self, report_id: str) -> list[Signature]:
        """Signatures with a Ref to this RCA report."""
        stmt = select(self._signatures).where(self._has_ref_to(report_id))
        async with self.engine.connect() as conn:
            rows = (await conn.execute(stmt)).mappings().fetchall()
        return [_from_row(row) for row in rows]

    async def attach(self, signature_id: str, *refs: Ref) -> Signature:
        """Add a report's Refs to a Signature, which is seen then and is current again.

        A report already listed with the same Outcome is not listed twice, and
        a report's cause Outcome replaces its earlier one; the Cause verdict is
        then derived again from the cause Outcomes listed (cause_verdict_of). The
        row is read and rewritten in one transaction, locked on Postgres, so two
        Outcomes attaching at once can't lose a Ref. SQLite has no row locks:
        there two simultaneous attaches to one Signature may lose one.
        """
        async with self.engine.begin() as conn:
            row = (
                (
                    await conn.execute(
                        select(self._signatures)
                        .where(self._signatures.c.id == signature_id)
                        .with_for_update()
                    )
                )
                .mappings()
                .one()
            )
            signature = _from_row(row)
            for ref in refs:
                _add_ref(signature, ref)
            signature.cause_verdict = cause_verdict_of(signature.refs)
            signature.stale = False
            await conn.execute(
                self._signatures.update()
                .where(self._signatures.c.id == signature_id)
                .values(
                    refs=_to_row(signature)["refs"],
                    cause_verdict=signature.cause_verdict,
                    last_seen_at=signature.last_seen_at.isoformat(),
                    stale=False,
                )
            )
        return signature

    async def withdraw_cause_outcome(self, signature_id: str, report_id: str) -> None:
        """Take a report's cause Outcome off a Signature and derive its Cause verdict again.

        A Signature left listing no other report keeps that Ref, marked withdrawn:
        it is no longer a Hint, but its history stays. Locked as in attach.
        """
        async with self.engine.begin() as conn:
            row = await self._locked(conn, signature_id)
            if row is None:
                return
            signature = _from_row(row)
            taken = [ref for ref in signature.refs if is_cause_outcome_of(ref, report_id)]
            signature.refs = [ref for ref in signature.refs if ref not in taken]
            if not signature.refs and taken:
                signature.refs = [taken[-1].model_copy(update={"withdrawn": True})]
            await conn.execute(
                self._signatures.update()
                .where(self._signatures.c.id == signature_id)
                .values(
                    refs=_to_row(signature)["refs"],
                    cause_verdict=cause_verdict_of(signature.refs),
                )
            )

    async def update(
        self, signature_id: str, change: Callable[[Signature], None]
    ) -> Signature | None:
        """Change a Signature's Refs, Remediation and Remediation result in one locked write.

        Its Cause verdict is then derived again from the Refs. None if there is
        no such Signature. Locked as in attach.
        """
        async with self.engine.begin() as conn:
            row = await self._locked(conn, signature_id)
            if row is None:
                return None
            signature = _from_row(row)
            change(signature)
            signature.cause_verdict = cause_verdict_of(signature.refs)
            changed = _to_row(signature)
            await conn.execute(
                self._signatures.update()
                .where(self._signatures.c.id == signature_id)
                .values(
                    {
                        column: changed[column]
                        for column in (
                            "refs",
                            "cause_verdict",
                            "remediation",
                            "remediation_result",
                            "last_seen_at",
                        )
                    }
                )
            )
        return signature

    async def set_remediation_result(
        self, signature_id: str, result: RemediationResult
    ) -> Signature | None:
        """Set a Signature's Remediation result; None if there is no such Signature."""
        async with self.engine.begin() as conn:
            row = await self._locked(conn, signature_id)
            if row is None:
                return None
            signature = _from_row(row)
            signature.remediation_result = result
            await conn.execute(
                self._signatures.update()
                .where(self._signatures.c.id == signature_id)
                .values(remediation_result=result)
            )
        return signature

    async def add_note(self, signature_id: str, note: Note) -> Signature | None:
        """Add a note to a Signature; None if there is no such Signature."""
        async with self.engine.begin() as conn:
            row = await self._locked(conn, signature_id)
            if row is None:
                return None
            signature = _from_row(row)
            signature.notes.append(note)
            await conn.execute(
                self._signatures.update()
                .where(self._signatures.c.id == signature_id)
                .values(notes=_to_row(signature)["notes"])
            )
        return signature

    async def candidates(
        self, scope: MemoryScope, kind: str, *, include_stale: bool = False
    ) -> list[Signature]:
        """Signatures of one kind in one project; current ones only unless include_stale."""
        stmt = select(self._signatures).where(*self._in_scope(scope, kind))
        if not include_stale:
            stmt = stmt.where(self._signatures.c.stale.is_(False))
        async with self.engine.connect() as conn:
            rows = (await conn.execute(stmt)).mappings().fetchall()
        return [_from_row(row) for row in rows]

    async def symptom_similarities(
        self,
        scope: MemoryScope,
        kind: str,
        query_vector: list[float] | None,
        embedding_model: str | None,
    ) -> list[tuple[Signature, float | None]]:
        """Current Signatures of one kind in one project, each with its raw symptom similarity.

        The similarity is the cosine between the query vector and the Signature's
        symptom embedding, or None when either is missing or the embedding came
        from another model or has another size. Of those with one, only the
        _MOST_ALIKE most alike are returned. Ranking is left to the caller.
        """
        return await self._similarities(
            scope, kind, query_vector, embedding_model, "symptom_embedding"
        )

    async def cause_similarities(
        self,
        scope: MemoryScope,
        kind: str,
        query_vector: list[float] | None,
        embedding_model: str | None,
    ) -> list[tuple[Signature, float | None]]:
        """As symptom_similarities, against each Signature's cause embedding."""
        return await self._similarities(
            scope, kind, query_vector, embedding_model, "cause_embedding"
        )

    async def _similarities(
        self,
        scope: MemoryScope,
        kind: str,
        query_vector: list[float] | None,
        embedding_model: str | None,
        column: Literal["symptom_embedding", "cause_embedding"],
    ) -> list[tuple[Signature, float | None]]:
        if query_vector is not None and self._pgvector:
            return await self._vector_similarities(
                scope, kind, query_vector, embedding_model, column
            )
        # A Signature backed only by withdrawn Outcomes is no Hint.
        candidates = [s for s in await self.candidates(scope, kind) if lists_report(s)]
        if query_vector is None:
            return [(signature, None) for signature in candidates]
        compared, not_compared = [], []
        for signature in candidates:
            similarity = (
                cosine(query_vector, getattr(signature, column))
                if signature.embedding_model == embedding_model
                else None
            )
            if similarity is None:
                not_compared.append((signature, None))
            else:
                compared.append((signature, similarity))
        compared.sort(key=lambda pair: (pair[1], pair[0].last_seen_at), reverse=True)
        return [*compared[:_MOST_ALIKE], *not_compared]

    async def _vector_similarities(
        self,
        scope: MemoryScope,
        kind: str,
        query_vector: list[float],
        embedding_model: str | None,
        column: Literal["symptom_embedding", "cause_embedding"],
    ) -> list[tuple[Signature, float | None]]:
        """_similarities computed by pgvector: the same Signatures with the same similarities."""
        signatures = self._signatures.c
        embedding = signatures[column]
        cosine_similarity = 1 - embedding.cosine_distance(query_vector)
        # A CASE, because comparing vectors of different sizes is an error. An all-zero vector
        # has no direction: pgvector gives NaN, cosine() 0.
        similarity = case(
            (
                and_(
                    signatures.embedding_model == embedding_model,
                    func.vector_dims(embedding) == len(query_vector),
                ),
                func.coalesce(func.nullif(cosine_similarity, cast(float("nan"), Double)), 0.0),
            ),
        )
        candidates = (
            select(self._signatures, similarity.label("similarity"))
            .where(
                *self._in_scope(scope, kind),
                signatures.stale.is_(False),
                # As lists_report: a Signature backed only by withdrawn Outcomes is no Hint.
                cast(signatures.refs, JSONB).path_exists("$[*] ? (!(@.withdrawn == true))"),
            )
            .subquery()
        )
        position = func.row_number().over(
            order_by=(
                candidates.c.similarity.desc().nulls_last(),
                candidates.c.last_seen_at.desc(),
            )
        )
        ranked = select(candidates, position.label("position")).subquery()
        stmt = (
            select(ranked)
            .where(or_(ranked.c.position <= _MOST_ALIKE, ranked.c.similarity.is_(None)))
            .order_by(ranked.c.position)
        )
        async with self.engine.connect() as conn:
            rows = (await conn.execute(stmt)).mappings().fetchall()
        return [(_from_row(row), row["similarity"]) for row in rows]

    def _in_scope(self, scope: MemoryScope, kind: str) -> tuple[ColumnElement[bool], ...]:
        return (
            self._signatures.c.namespace == scope.namespace,
            self._signatures.c.project == scope.project,
            self._signatures.c.kind == kind,
        )

    async def add_proposal(self, proposal: Proposal) -> None:
        async with self.engine.begin() as conn:
            await conn.execute(memory_proposals.insert().values(**_proposal_to_row(proposal)))

    async def raise_proposal(self, proposal: Proposal) -> Proposal:
        """Add a pending Proposal, or add its reason to the pending one for the same change.

        A change is the same when the scope, action and Signature ids match. On
        Postgres the Signatures' rows are locked, so two Proposals for one change
        raised at once can't both be added. SQLite has no row locks: there the
        second of two simultaneous calls may fail with "database is locked".
        """
        signature_ids = json.dumps(proposal.signature_ids)
        async with self.engine.begin() as conn:
            await conn.execute(
                select(self._signatures.c.id)
                .where(self._signatures.c.id.in_(proposal.signature_ids))
                .with_for_update()
            )
            row = (
                (
                    await conn.execute(
                        select(memory_proposals).where(
                            memory_proposals.c.namespace == proposal.namespace,
                            memory_proposals.c.project == proposal.project,
                            memory_proposals.c.action == proposal.action,
                            memory_proposals.c.signature_ids == signature_ids,
                            memory_proposals.c.status == "pending",
                        )
                    )
                )
                .mappings()
                .fetchone()
            )
            if row is None:
                await conn.execute(memory_proposals.insert().values(**_proposal_to_row(proposal)))
                return proposal
            pending = _proposal_from_row(row)
            pending.reason = f"{pending.reason}\n{proposal.reason}"
            await conn.execute(
                memory_proposals.update()
                .where(memory_proposals.c.id == pending.id)
                .values(reason=pending.reason)
            )
            return pending

    async def pending_proposals(self, scope: MemoryScope) -> list[Proposal]:
        """Pending Proposals in one project, oldest first."""
        stmt = (
            select(memory_proposals)
            .where(
                memory_proposals.c.namespace == scope.namespace,
                memory_proposals.c.project == scope.project,
                memory_proposals.c.status == "pending",
            )
            .order_by(memory_proposals.c.created_at)
        )
        async with self.engine.connect() as conn:
            rows = (await conn.execute(stmt)).mappings().fetchall()
        return [_proposal_from_row(row) for row in rows]

    async def get_proposal(self, proposal_id: str) -> Proposal | None:
        stmt = select(memory_proposals).where(memory_proposals.c.id == proposal_id)
        async with self.engine.connect() as conn:
            row = (await conn.execute(stmt)).mappings().fetchone()
        return _proposal_from_row(row) if row else None

    async def _locked(self, conn: AsyncConnection, signature_id: str) -> Any:
        """A Signature's row, locked until the transaction ends (Postgres; SQLite serializes
        writes)."""
        return (
            (
                await conn.execute(
                    select(self._signatures)
                    .where(self._signatures.c.id == signature_id)
                    .with_for_update()
                )
            )
            .mappings()
            .fetchone()
        )

    def _has_ref_to(self, report_id: str) -> Any:
        if self._is_sqlite:
            refs = func.json_each(self._signatures.c.refs).table_valued("value")
            return exists(
                select(1)
                .select_from(refs)
                .where(func.json_extract(refs.c.value, "$.report_id") == report_id)
            )
        return cast(self._signatures.c.refs, JSONB).contains([{"report_id": report_id}])


def _add_ref(signature: Signature, ref: Ref) -> None:
    """A report backs the Signature again: withdrawn Refs go, and its latest cause Outcome
    replaces its earlier one."""
    signature.refs = [listed for listed in signature.refs if not listed.withdrawn]
    if ref.outcome in CAUSE_OUTCOMES:
        signature.refs = [
            listed for listed in signature.refs if not is_cause_outcome_of(listed, ref.report_id)
        ]
    if not any(
        (listed.report_id, listed.outcome) == (ref.report_id, ref.outcome)
        for listed in signature.refs
    ):
        signature.refs.append(ref)
    signature.last_seen_at = max(signature.last_seen_at, ref.at)


def _to_row(signature: Signature) -> dict[str, Any]:
    return {
        "id": signature.id,
        "agent": signature.agent,
        "kind": signature.kind,
        "namespace": signature.namespace,
        "project": signature.project,
        "origins": json.dumps(signature.origins),
        "keys": json.dumps(signature.keys),
        "symptom_text": signature.symptom_text,
        "symptom_embedding": signature.symptom_embedding,
        "cause_text": signature.cause_text,
        "cause_embedding": signature.cause_embedding,
        "embedding_model": signature.embedding_model,
        "remediation": signature.remediation.model_dump_json() if signature.remediation else None,
        "cause_verdict": signature.cause_verdict,
        "remediation_result": signature.remediation_result,
        "stale": signature.stale,
        "refs": json.dumps([ref.model_dump(mode="json") for ref in signature.refs]),
        "body": json.dumps(signature.body),
        "notes": json.dumps([note.model_dump(mode="json") for note in signature.notes]),
        "created_at": signature.created_at.isoformat(),
        "last_seen_at": signature.last_seen_at.isoformat(),
    }


def _from_row(row: Any) -> Signature:
    return Signature(
        id=row["id"],
        agent=row["agent"],
        kind=row["kind"],
        namespace=row["namespace"],
        project=row["project"],
        origins=json.loads(row["origins"]),
        keys=json.loads(row["keys"]),
        symptom_text=row["symptom_text"],
        symptom_embedding=_to_list(row["symptom_embedding"]),
        cause_text=row["cause_text"],
        cause_embedding=_to_list(row["cause_embedding"]),
        embedding_model=row["embedding_model"],
        remediation=(
            Remediation.model_validate_json(row["remediation"]) if row["remediation"] else None
        ),
        cause_verdict=row["cause_verdict"],
        remediation_result=row["remediation_result"],
        stale=row["stale"],
        refs=[Ref.model_validate(ref) for ref in json.loads(row["refs"])],
        body=json.loads(row["body"]),
        notes=[Note.model_validate(note) for note in json.loads(row["notes"])],
        created_at=datetime.fromisoformat(row["created_at"]),
        last_seen_at=datetime.fromisoformat(row["last_seen_at"]),
    )


def _proposal_to_row(proposal: Proposal) -> dict[str, Any]:
    return {
        "id": proposal.id,
        "namespace": proposal.namespace,
        "project": proposal.project,
        "action": proposal.action,
        "signature_ids": json.dumps(proposal.signature_ids),
        "reason": proposal.reason,
        "raised_by_report": proposal.raised_by_report,
        "status": proposal.status,
        "created_at": proposal.created_at.isoformat(),
        "decided_by": proposal.decided_by,
        "decided_at": proposal.decided_at.isoformat() if proposal.decided_at else None,
    }


def _proposal_from_row(row: Any) -> Proposal:
    return Proposal(
        id=row["id"],
        namespace=row["namespace"],
        project=row["project"],
        action=row["action"],
        signature_ids=json.loads(row["signature_ids"]),
        reason=row["reason"],
        raised_by_report=row["raised_by_report"],
        status=row["status"],
        created_at=datetime.fromisoformat(row["created_at"]),
        decided_by=row["decided_by"],
        decided_at=datetime.fromisoformat(row["decided_at"]) if row["decided_at"] else None,
    )


def _to_list(vector: Any) -> list[float] | None:
    return None if vector is None else np.asarray(vector, dtype=np.float32).tolist()
