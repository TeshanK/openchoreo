# Copyright 2026 The OpenChoreo Authors
# SPDX-License-Identifier: Apache-2.0

"""Reading incident memory, with the caller's own token: each read covers one project."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Annotated, Any, Literal, Self

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field, StringConstraints, model_validator

from common.auth.authz_models import ResourceHierarchy, SubjectContext
from common.memory import (
    CauseVerdict,
    MemoryAccessDenied,
    MemoryReader,
    MemoryScope,
    RemediationResultRefused,
    SettableRemediationResult,
    signature_view,
    signatures_view,
)
from src.auth import auth, outcome_author, require_authn
from src.clients import get_report_backend
from src.memory import service
from src.memory.incident import KIND

router = APIRouter(prefix="/api/v1/memory", tags=["Incident Memory"])


def _check(request: Request, subject: SubjectContext) -> service.HierarchyCheck:
    async def check(action: str, resource_type: str, hierarchy: ResourceHierarchy) -> None:
        await auth.authorize_hierarchy(
            request, subject, action=action, resource_type=resource_type, hierarchy=hierarchy
        )

    return check


def _reader(request: Request, subject: SubjectContext) -> MemoryReader:
    return service.memory_reader(_check(request, subject))


@contextmanager
def _memory_errors() -> Iterator[None]:
    """Memory off is 404; a read or change refused without asking the PDP (fail closed) is
    403; an Outcome on a report memory can't record, or a Remediation result for a Signature
    without an applied Remediation, is 409."""
    try:
        yield
    except service.MemoryNotEnabled as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except (service.NotRecordable, RemediationResultRefused) as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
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


class RemediationResultRequest(BaseModel):
    result: SettableRemediationResult


@router.post("/signatures/{signature_id}/remediation-result")
async def set_remediation_result(
    signature_id: str,
    body: RemediationResultRequest,
    request: Request,
    subject: Annotated[SubjectContext, Depends(require_authn)],
) -> dict[str, Any]:
    """Set whether a Signature's applied Remediation worked, once its effect is known."""
    with _memory_errors():
        signature = await service.memory_editor(_check(request, subject)).set_remediation_result(
            signature_id, body.result
        )
    if signature is None:
        raise HTTPException(status_code=404, detail="Signature not found")
    return signature_view(signature)


class NoteRequest(BaseModel):
    note: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


@router.post("/signatures/{signature_id}/notes")
async def add_note(
    signature_id: str,
    body: NoteRequest,
    request: Request,
    subject: Annotated[SubjectContext, Depends(require_authn)],
) -> dict[str, Any]:
    """Add a note to a Signature, by the caller; nothing else about it changes."""
    with _memory_errors():
        signature = await service.memory_editor(_check(request, subject)).add_note(
            signature_id, body.note, by=outcome_author(request)
        )
    if signature is None:
        raise HTTPException(status_code=404, detail="Signature not found")
    return signature_view(signature)


class CauseOutcomeRequest(BaseModel):
    verdict: Literal["correct", "incorrect"]
    # The right cause and where it lives, when the report's cause is marked wrong.
    root_cause: str | None = Field(default=None, min_length=1)
    origin: str | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def _correction_is_whole(self) -> Self:
        if (self.root_cause is None) != (self.origin is None):
            raise ValueError("root_cause and origin are given together")
        if self.root_cause is not None and self.verdict == "correct":
            raise ValueError("a corrected root_cause goes with verdict incorrect")
        return self


@router.post("/reports/{report_id}/cause")
async def record_cause_outcome(
    report_id: str,
    body: CauseOutcomeRequest,
    request: Request,
    subject: Annotated[SubjectContext, Depends(require_authn)],
) -> dict[str, Any]:
    """Confirm an RCA report's root cause or mark it wrong, optionally with the right one.

    Returns the Signatures it set the Cause verdict on or recorded.
    """
    with _memory_errors():
        service.require_recording()
    stored = await get_report_backend().get_rca_report(report_id)
    if not stored:
        raise HTTPException(status_code=404, detail="Report not found")
    await auth.authorize_result(
        request, subject, action="rcareport:update", resource_type="rcareport", result=stored
    )
    with _memory_errors():
        signatures = await service.record_cause(
            stored,
            body.verdict,
            by=outcome_author(request),
            root_cause=body.root_cause,
            origin=body.origin,
        )
    return signatures_view(signatures)
