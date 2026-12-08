# Issue tracker: Linear

Issues and specs for this repo live in Linear, team **Agent-memory-oc** (key `AGE`). Use the Linear MCP tools (`mcp__linear__*`), not `gh`: GitHub Issues are disabled on the `TeshanK/openchoreo` fork, and the upstream `openchoreo/openchoreo` tracker is not used for this work.

## Conventions

- **Create an issue**: `save_issue` with `team: "AGE"`, `title`, `description` (markdown, real newlines). Check `list_issues` with `query` first to avoid duplicates.
- **Read an issue**: `get_issue` with the identifier (e.g. `AGE-12`); comments come from `list_comments`.
- **List issues**: `list_issues` with `team: "AGE"` plus `label`, `state`, `assignee` or `query` filters. Follow `cursor` while `hasNextPage` is true.
- **Make an issue a sub-issue of a parent**: `save_issue` with `parentId` set to the parent identifier.
- **Comment on an issue**: `save_comment` with the issue identifier and `body`.
- **Apply / remove labels**: `save_issue` with `id` and `addLabels` / `removeLabels` (never `labels`, which replaces the full set).
- **Close**: comment with the reason, then `save_issue` with `state: "Done"` (or `"Canceled"` for won't-do, `"Duplicate"` for duplicates).

Team statuses: Backlog, Todo, In Progress, Done, Canceled, Duplicate.

Put agent-only detail (file lists, plans, repro logs) in a collapsible `>>> Agent notes` section at the end of the description.

## Pull requests as a triage surface

**PRs as a request surface: no.** _(Set to `yes` if this repo treats external PRs as feature requests; `/triage` reads this flag.)_

## When a skill says "publish to the issue tracker"

Create a Linear issue in team `AGE`.

## When a skill says "fetch the relevant ticket"

Read it as in **Read an issue** above. A bare `AGE-<n>` is a Linear identifier.

## Wayfinding operations

Used by `/wayfinder`. The **map** is a single issue with **child** issues as tickets.

- **Map**: a single `AGE` issue labelled `wayfinder:map`, holding the Notes / Decisions-so-far / Fog body.
- **Child ticket**: an issue with `parentId` set to the map. Labels: `wayfinder:<type>` (`research`/`prototype`/`grilling`/`task`). Once claimed, assigned to the driving dev.
- **Blocking**: Linear's native "blocked by" relation (`save_issue` with `blockedBy`). A ticket is unblocked when every blocker is Done/Canceled/Duplicate.
- **Frontier query**: list the map's open children (`list_issues` with `parentId`), drop any with an open blocker or an assignee; first in map order wins.
- **Claim**: `save_issue` with `assignee: "me"`, the session's first write.
- **Resolve**: `save_comment` with the answer, set `state: "Done"`, then append a context pointer (gist + link) to the map's Decisions-so-far.
