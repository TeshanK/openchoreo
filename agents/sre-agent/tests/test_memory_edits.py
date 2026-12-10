# Copyright 2026 The OpenChoreo Authors
# SPDX-License-Identifier: Apache-2.0

"""Engineers' edits to a Signature: its Remediation result and notes, authorized on its project."""

from datetime import UTC, datetime

import pytest

from common.memory import (
    CauseQuery,
    KindPermissions,
    MemoryAccessDenied,
    MemoryEditor,
    MemoryScope,
    Ref,
    Remediation,
    RemediationResultRefused,
    Signature,
    hints_view,
    search_by_cause,
)

AT = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
PERMISSIONS = {
    "incident": KindPermissions(
        resource_type="rcareport", view="rcareport:view", update="rcareport:update"
    )
}


class Denied(Exception):
    pass


class FakePDP:
    """Allows the given action on project shop only; records every check."""

    def __init__(self, allowed: str = "rcareport:update") -> None:
        self.allowed = allowed
        self.checks: list[tuple[str, str, str, str]] = []

    async def __call__(self, action, resource_type, scope) -> None:
        self.checks.append((action, resource_type, scope.namespace, scope.project))
        if action != self.allowed or scope.project != "shop":
            raise Denied(f"{action} on {scope.project}")


def _signature(sig_id: str = "sig-1", **overrides) -> Signature:
    defaults = {
        "id": sig_id,
        "agent": "sre-agent",
        "kind": "incident",
        "namespace": "ns",
        "project": "shop",
        "origins": ["orders-db"],
        "keys": {"alerting_component": "orders-api"},
        "symptom_text": "orders-api returns 500: too many connections",
        "cause_text": "orders-db max_connections too low",
        "remediation": Remediation(
            action="Raise max_connections", target={"name": "orders-db"}, decision="applied"
        ),
        "refs": [
            Ref(
                source="alert",
                alert_id="alert-1",
                report_id="report-1",
                outcome="remediation_applied",
                by="alice",
                at=AT,
            )
        ],
        "created_at": AT,
        "last_seen_at": AT,
    }
    defaults.update(overrides)
    return Signature(**defaults)


def _editor(store, pdp: FakePDP) -> MemoryEditor:
    return MemoryEditor(store, PERMISSIONS, pdp)


async def test_an_applied_remediation_is_marked_as_not_having_worked(memory_store):
    await memory_store.add(_signature())
    pdp = FakePDP()

    updated = await _editor(memory_store, pdp).set_remediation_result("sig-1", "didnt_work")

    assert updated.remediation_result == "didnt_work"
    assert (await memory_store.get("sig-1")).remediation_result == "didnt_work"
    assert pdp.checks == [("rcareport:update", "rcareport", "ns", "shop")]


@pytest.mark.parametrize(
    "remediation",
    [
        Remediation(
            action="Raise max_connections", target={"name": "orders-db"}, decision="dismissed"
        ),
        None,
    ],
    ids=["dismissed", "no-remediation"],
)
async def test_a_result_is_refused_for_a_remediation_not_applied(memory_store, remediation):
    await memory_store.add(_signature(remediation=remediation))

    with pytest.raises(RemediationResultRefused):
        await _editor(memory_store, FakePDP()).set_remediation_result("sig-1", "worked")

    assert (await memory_store.get("sig-1")).remediation_result == "unknown"


async def test_a_result_with_view_only_access_is_denied_and_changes_nothing(memory_store):
    await memory_store.add(_signature())

    with pytest.raises(Denied):
        await _editor(memory_store, FakePDP(allowed="rcareport:view")).set_remediation_result(
            "sig-1", "worked"
        )

    assert (await memory_store.get("sig-1")).remediation_result == "unknown"


async def test_a_result_in_another_project_is_denied(memory_store):
    await memory_store.add(_signature(project="billing"))
    pdp = FakePDP()

    with pytest.raises(Denied):
        await _editor(memory_store, pdp).set_remediation_result("sig-1", "worked")

    assert pdp.checks == [("rcareport:update", "rcareport", "ns", "billing")]


async def test_a_result_on_a_signature_without_a_project_fails_closed(memory_store):
    await memory_store.add(_signature(project=""))
    pdp = FakePDP()

    with pytest.raises(MemoryAccessDenied):
        await _editor(memory_store, pdp).set_remediation_result("sig-1", "worked")

    assert pdp.checks == []


async def test_a_result_for_an_unknown_signature_is_none(memory_store):
    assert (
        await _editor(memory_store, FakePDP()).set_remediation_result("missing", "worked") is None
    )


async def test_a_note_is_added_with_its_author_and_time_and_nothing_else_changes(memory_store):
    await memory_store.add(_signature())
    pdp = FakePDP()
    editor = _editor(memory_store, pdp)

    await editor.add_note("sig-1", "Raised to 200; watch it through Friday's peak", by="alice")
    updated = await editor.add_note("sig-1", "Held through the peak", by="bob")

    stored = await memory_store.get("sig-1")
    assert stored == updated
    assert [(note.author, note.text) for note in stored.notes] == [
        ("alice", "Raised to 200; watch it through Friday's peak"),
        ("bob", "Held through the peak"),
    ]
    assert all(note.at > AT for note in stored.notes)
    assert stored.model_dump(exclude={"notes"}) == _signature().model_dump(exclude={"notes"})
    assert pdp.checks == [("rcareport:update", "rcareport", "ns", "shop")] * 2


async def test_a_note_with_view_only_access_is_denied(memory_store):
    await memory_store.add(_signature())

    with pytest.raises(Denied):
        await _editor(memory_store, FakePDP(allowed="rcareport:view")).add_note(
            "sig-1", "a note", by="alice"
        )

    assert (await memory_store.get("sig-1")).notes == []


async def test_a_note_for_an_unknown_signature_is_none(memory_store):
    assert await _editor(memory_store, FakePDP()).add_note("missing", "a note", by="a") is None


async def test_a_remediation_that_didnt_work_comes_back_from_search_by_cause_as_a_negative_hint(
    memory_store,
):
    await memory_store.add(_signature())
    await _editor(memory_store, FakePDP()).set_remediation_result("sig-1", "didnt_work")

    result = hints_view(
        await search_by_cause(
            memory_store,
            MemoryScope(namespace="ns", project="shop"),
            "incident",
            CauseQuery(cause="orders-db max_connections too low", origin="orders-db"),
        )
    )

    [hint] = result["hints"]
    assert hint["remediations"] == [
        {"action": "Raise max_connections", "decision": "applied", "result": "didn't work"}
    ]
    assert "A Remediation that didn't work is a negative Hint" in result["note"]
