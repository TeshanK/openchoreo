# Copyright 2026 The OpenChoreo Authors
# SPDX-License-Identifier: Apache-2.0

"""Reading incident memory, with the caller's own token: each read covers one project."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from common.auth.authz_models import ResourceHierarchy, SubjectContext
from common.memory import (
    CauseVerdict,
    MemoryAccessDenied,
    MemoryReader,
    MemoryScope,
    signature_view,
    signatures_view,
)
from src.auth import auth, require_authn
from src.memory import service
from src.memory.incident import KIND

router = APIRouter(prefix="/api/v1/memory", tags=["Incident Memory"])


def _reader(request: Request, subject: SubjectContext) -> MemoryReader:
    async def check(action: str, resource_type: str, hierarchy: ResourceHierarchy) -> None:
        await auth.authorize_hierarchy(
            request, subject, action=action, resource_type=resource_type, hierarchy=hierarchy
        )

    return service.memory_reader(check)


@contextmanager
def _memory_errors() -> Iterator[None]:
    """Memory off is 404; a read refused without asking the PDP (fail closed) is 403."""
    try:
        yield
    except service.MemoryNotEnabled as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except MemoryAccessDenied as e:
        raise HTTPException(
            status_code=403, detail={"error": "FORBIDDEN", "message": "Access denied"}
        ) from e


@router.get("/signatures")
async def list_signatures(
    request: Request,
    subject: Annotated[SubjectContext, Depends(require_authn)],
    namespace: Annotated[str, Query(min_length=1)],
    project: Annotated[str, Query(min_length=1)],
    component: str | None = None,
    since: datetime | None = None,
    cause_verdict: CauseVerdict | None = None,
) -> dict[str, Any]:
    """The project's Signatures, Stale ones included, last seen newest first."""
    with _memory_errors():
        signatures = await _reader(request, subject).list_signatures(
            MemoryScope(namespace=namespace, project=project),
            KIND,
            component=component,
            since=since,
            cause_verdict=cause_verdict,
        )
    return signatures_view(signatures)


@router.get("/signatures/by-report/{report_id}")
async def signatures_for_report(
    report_id: str,
    request: Request,
    subject: Annotated[SubjectContext, Depends(require_authn)],
) -> dict[str, Any]:
    """The Signatures recorded from an RCA report's Outcomes."""
    with _memory_errors():
        signatures = await _reader(request, subject).by_report(report_id)
    return signatures_view(signatures)


@router.get("/signatures/{signature_id}")
async def get_signature(
    signature_id: str,
    request: Request,
    subject: Annotated[SubjectContext, Depends(require_authn)],
) -> dict[str, Any]:
    """One Signature with the alerts and reports it came from (its refs)."""
    with _memory_errors():
        signature = await _reader(request, subject).get_signature(signature_id)
    if signature is None:
        raise HTTPException(status_code=404, detail="Signature not found")
    return signature_view(signature)
