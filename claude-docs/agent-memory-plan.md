# Agent Memory Layer: Plan

A shared memory module for OpenChoreo agents. The SRE agent is the first user: it records each completed Investigation and looks up similar past failures during new ones. The portal assistant is the second user: it answers "has this happened before?" and "how did we fix it last time?" through the SRE agent. Terms are defined in [agent-memory/GLOSSARY.md](agent-memory/GLOSSARY.md); the model is explained in [ADR 0001](agent-memory/docs/adr/0001-signatures-with-engineer-approved-lifecycle.md). Rewritten 2026-12-08 after a design review.

Evaluation is planned separately and is not part of this plan.

## Decisions

| Topic | Decision |
|---|---|
| Unit of memory | A **Signature**: one distinct pairing of symptom and root cause, with a list of **Occurrences** (one per Investigation). Not one record per Investigation. |
| Matching | An Occurrence joins a Signature only when the **Origin** is the same and an LLM judges the root cause the same. Similar symptoms alone never decide. Otherwise it starts a new Signature. |
| What is recorded | Only `root_cause_identified` reports. `no_issue` and `insufficient_data` have no cause, so there is no Signature to record. |
| Lifecycle | Merging two Signatures and marking one **Stale** are **Proposals** that an engineer approves. Nothing is deleted for being old. Older Signatures don't rank lower (can be added later). |
| Feedback | Given on an Occurrence (what engineers review is an RCA report): confirm, correct, reject, annotate. Remediation results are set only by engineers. |
| Rejected causes | Returned by search, but only as "engineers ruled this out; don't conclude it without new evidence", never as a candidate cause. |
| Search tools | Two tools: `search_by_symptoms` (early, once symptoms are seen) and `search_by_cause` (once there is a hypothesis; returns remediations that worked and didn't). No prefetch. |
| Hints, not evidence | Search hits are hypotheses to verify. The report records a verdict for each hint (`memory_hints`). |
| Scope | Exactly one project for every read, search, change and Proposal. Nothing crosses projects. |
| Permissions | Reuse `rcareport:view` (read, search) and `rcareport:update` (feedback, Proposal decisions). No new roles. |
| Code location | `agents/common/src/common/memory/`: library and a LangChain middleware. An agent supplies only a converter and its run's project scope. |
| Readers without a store | The portal assistant reads and gives feedback through the SRE agent's MCP tools, with the user's own token. |
| Storage | SQLite first. Once phases 1–2 work, Postgres with pgvector is the backend from then on; SQLite stays for local dev and tests. |

## 1. Data model (`common/memory/models.py`)

The library is agnostic of what is remembered: `kind` says what a Signature is about (`"incident"` for the SRE agent), and the kind-specific payload is in `body`.

```python
class Signature(BaseModel):
    id: str
    agent: str                       # recording agent, e.g. "sre-agent"
    kind: str                        # "incident"
    namespace: str; project: str     # scope: authz and filtering
    origins: list[str]               # components/Resources where the cause lives
    cause_text: str                  # what gets embedded for search_by_cause
    cause_embedding: list[float] | None
    embedding_model: str | None
    body: dict[str, Any]             # kind-specific (see below)
    status: Literal["unreviewed", "confirmed", "rejected", "stale"]
    notes: list[Note]                # author, time, text
    created_at: datetime; last_occurred_at: datetime

class Occurrence(BaseModel):
    id: str
    signature_id: str
    report_id: str                   # the Investigation's RCA report
    alert_id: str                    # links to the observer Incident
    occurred_at: datetime
    environment: str | None
    component: str | None            # alerting component
    keys: dict[str, str]             # exact-match keys: alert, release_line
    symptom_text: str                # what gets embedded for search_by_symptoms
    symptom_embedding: list[float] | None
    evidence: list[str]              # 2–5 short observations from the report
    review: Literal["unreviewed", "confirmed"]
    notes: list[Note]

class Proposal(BaseModel):
    id: str
    namespace: str; project: str
    action: Literal["merge", "stale"]
    signature_ids: list[str]         # merge: [keep, *absorb]; stale: [target]
    reason: str
    raised_by_report: str | None
    status: Literal["pending", "approved", "declined"]
    decided_by: str | None; decided_at: datetime | None
```

`body` for `kind="incident"` (defined in the SRE agent, not the library):

| Field | Contents |
|---|---|
| `root_cause` | summary + short analysis (the engineer's text after a correction) |
| `remediations` | `[{action, result: worked \| didnt_work \| unknown, source: report \| engineer}]` |

Status rules:
- A Signature is **confirmed** as soon as any of its Occurrences is confirmed; **unreviewed** until then.
- **Rejected** Signatures hold Occurrences whose cause an engineer ruled out: the symptom paired with the wrong cause.
- **Stale** is set only by an approved Proposal. A new Occurrence attaching to a Stale Signature makes it current again (back to confirmed or unreviewed by the rule above).
- A Signature left with no Occurrences is removed.

## 2. Library (`agents/common/src/common/memory/`)

| File | Contents |
|---|---|
| `models.py` | `Signature`, `Occurrence`, `Proposal`, `Note`, `SearchHit` |
| `store.py` | `MemoryStore` interface + SQLAlchemy implementation: `memory_signatures`, `memory_occurrences`, `memory_proposals` tables, CRUD, candidate queries by `(namespace, project, kind)`. JSON columns as text. |
| `vectors.py` | Embedding storage per backend (see Storage). |
| `embeddings.py` | An `Embedder` protocol (`async embed(texts) -> list[vector]`). No provider dependency; the agent supplies it. |
| `matching.py` | Record-time matching: which Signature an Occurrence joins (see §3). Takes an agent-supplied `same_cause(a, b) -> bool` judge. |
| `retrieval.py` | `search_by_symptoms`, `search_by_cause`: scope filter → score → minimum score → top-k. |
| `feedback.py` | confirm, correct, reject, annotate, remediation results; moving Occurrences; removing empty Signatures. |
| `proposals.py` | Raising, deduplicating and deciding Proposals. |
| `middleware.py` | `MemoryMiddleware` (see §4). |

Optional extra `common[memory]`: `sqlalchemy[asyncio]`, `numpy`, `langchain`; `pgvector` for the Postgres store. Agents that don't use memory don't pull them in.

### Storage

| Backend | Embeddings stored as | Similarity computed |
|---|---|---|
| SQLite (first, then dev and tests) | float32 BLOB | numpy, brute force over the scope-filtered candidates |
| Postgres with pgvector (from phase 3 on) | unsized `vector` column | in SQL with `<=>`, scope filter in `WHERE`, top ~50 returned |
| Postgres without pgvector | float32 BLOB | as SQLite; a warning is logged at startup |

- The store returns candidates with their raw similarities; boosts, minimum score and top-k are applied by one shared ranking function, so all backends rank the same.
- Postgres is the user's own DB (`SQL_BACKEND_URI`): the store runs `CREATE EXTENSION IF NOT EXISTS vector` at startup and falls back to BLOB mode if that fails.
- No ANN index: one project's history is small and an exact scan is correct. The `vector` column is unsized, so changing the embedding model needs no migration; `embedding_model` keeps comparisons within one model. After a model change, a backfill re-embeds from the stored texts.
- Default DB is the recording agent's existing report DB. Several agents can share one Postgres by pointing at the same URL (rows are told apart by `agent`).

## 3. Recording and matching

At the end of a run, the middleware calls the agent's converter (`final_state -> (Signature draft, Occurrence) | None`) and then:

1. **Candidates**: Signatures in the same project and kind, except Rejected, whose `origins` overlap the new Origin. Stale Signatures are included (a match brings them back).
2. **Shortlist** by cause similarity (embeddings), then the agent's `same_cause` LLM judge yes/no on each shortlisted Signature.
3. **No match**: create a new unreviewed Signature with this Occurrence.
4. **One match**: attach the Occurrence; update `last_occurred_at`; add the report's remediations not already listed.
5. **Several matches**: attach to the best and raise a merge Proposal for the others.
6. **The new cause matches a Rejected Signature**: still record a new Signature, with a note "same cause as a Signature engineers rejected" (see Open questions).

Embedding failures don't block recording: the entry is stored without embeddings and is still found by structured matching. Any failure logs a warning and never fails the run.

## 4. Middleware

- **Tools** (bound to the run's project; the model can't pass namespace or project):
  - `search_by_symptoms(symptoms, component?, alert?)`
  - `search_by_cause(cause, origin?)`
  - `propose_stale(signature_id, reason)`: for a hit whose Origin or configuration no longer exists. One pending Proposal per Signature; a second call adds the reason to it.
- **`after_agent`**: recording, as in §3.
- `Agent.create` builds middleware with no arguments today (`agents/sre-agent/src/agent/agent.py:103`); it needs per-run arguments (scope, report id).

### Ranking

- **Symptoms**: cosine between the query and each Occurrence's `symptom_embedding`; a Signature scores by its best Occurrence. Boosts: query component is an Origin; query component is the alerting component; same alert; same environment; same release line; Signature confirmed.
- **Cause**: cosine between the query and `cause_embedding`, plus the Origin boost.
- **Minimum**: a semantic floor when a text was given and embeddings worked; otherwise at least one boost key must match. Weights and floor are tuned on real data, then fixed.
- **Fallback**: without embeddings (not configured, failed, or no text), the boosts alone rank.
- Stale Signatures are never returned. Rejected ones are returned in a separate "ruled out" list, never ranked as candidates.
- k = 3.

A hit: Signature id, status, occurrence count and last date, short symptoms, root cause, Origin, remediations with results ("result unknown" until an engineer sets it), and report links.

## 5. SRE agent integration (`agents/sre-agent`)

- **Converter** (`src/memory/incident.py`): `RCAReport` + report id → Signature draft + Occurrence, only for `root_cause_identified`.
  - `origins`: components/Resources of the top root cause's findings. `component`/`environment`: from the alert. `keys`: `alert`, `release_line`.
  - `symptom_text`: alert name and description, source query/metric, key error lines as logged. Observations only, no conclusions.
  - `cause_text`: top root cause summary + Origin.
  - `body.root_cause`: summary + analysis. `body.remediations`: `recommended_actions`, each with `result: unknown`, `source: report`. `evidence`: up to 3 observations.
- **Same-cause judge**: one cheap LLM call with the two causes and Origins.
- **Report actions**: when an action's status changes (`PUT /api/v1/rca-agent/reports/{id}`), a `dismissed` action is dropped from the Signature's remediations and an `applied` one is kept. Neither sets `result`.
- **Report model**: `RCAReport.memory_hints: list[MemoryHint]`, `MemoryHint{signature_id, verdict: confirmed | ruled_out | stale | not_checked, note}`.
- **Prompt** (`rca_agent_prompt.j2`, only when memory is on):
  - Once you have seen the symptoms, call `search_by_symptoms` with them in your own words plus a key error line. With a candidate cause, call `search_by_cause` to see how it was fixed and what didn't work.
  - Past Signatures are hypotheses, never evidence. The same symptoms can have a different Origin: check the past Origin's current state before naming it.
  - A "ruled out" hit is a cause engineers rejected: don't conclude it without new evidence.
  - If a hit's Origin or configuration no longer exists, call `propose_stale`.
  - If a hint is ruled out, list it in `excluded_causes`. Record a verdict for every hint in `memory_hints`.
- **Config** (`src/config.py`): `memory_enabled` (default false), `memory_record` (default true), `memory_db_url` (default: report DB), `memory_top_k` (3), `memory_embedding_model` (empty = structured only), `memory_embedding_api_key`, `memory_embedding_base_url` (default: the RCA model's).
- **Helm** (`install/helm/openchoreo-observability-plane`): `rca.memory.*` values → env vars.

## 6. Feedback and Proposals

Feedback on an **Occurrence**:
- **confirm**: the Occurrence is confirmed, so its Signature becomes confirmed.
- **correct** `{root_cause, origin}`: the Occurrence moves to the Signature that matches the corrected cause (§3 matching) or to a new one; it counts as confirmed there. If the move leaves two Signatures that are the same, a merge Proposal is raised.
- **reject**: the Occurrence moves to a Rejected Signature for its symptom and the wrong cause.
- **annotate**: adds a note; nothing else changes.
- A Signature left with no Occurrences is removed.

Remediations on a **Signature**: set `worked` / `didnt_work` on one, or add one done outside the report (`source: engineer`).

**Proposals**: list pending ones for a project; approve or decline.
- Approving a merge moves the absorbed Signatures' Occurrences, notes and remediations into the kept one and removes the absorbed ones.
- Approving stale sets the status to Stale.
- Pending Proposals change nothing in search.

REST (`src/api/memory_routes.py`):
- `GET /api/v1/memory/signatures?namespace&project&component&since&status`
- `GET /api/v1/memory/signatures/{id}` (with Occurrences)
- `GET /api/v1/memory/occurrences/by-report/{report_id}`
- `POST /api/v1/memory/occurrences/{id}/feedback` `{action: confirm|correct|reject|annotate, root_cause?, origin?, note?}`
- `POST /api/v1/memory/signatures/{id}/remediations` `{index?, action?, result}`
- `GET /api/v1/memory/proposals?namespace&project&status`
- `POST /api/v1/memory/proposals/{id}/decision` `{decision: approve|decline}`

MCP (`src/mcp_server.py`): `list_incident_signatures`, `get_incident_signature`, `search_incident_signatures` (free text), `give_incident_feedback`, `set_remediation_result`, `list_memory_proposals`, `decide_memory_proposal`. `namespace` and `project` are required on every list and search.

## 7. Authorization

*The agent's own identity.* Background runs use the `openchoreo-rca-agent` OAuth client with the cluster-wide, view-only `rca-agent` role. The agent reads its memory tables directly, so scope is enforced in code: every search, match and Proposal during a run is filtered to the alert's namespace + project. A hint from another project would leak it into a report, so there is no namespace-wide option.

*Users* (REST, MCP, portal assistant, Backstage): the existing PDP check with the caller's own token (`common.auth`, as for RCA report routes).

| Operation | Check |
|---|---|
| Get a Signature or Occurrence | `rcareport:view` on its project; deny if it has no project (fail closed) |
| List or search in a project | one `rcareport:view` check on that project before the query |
| Feedback, remediation results, Proposal decisions | `rcareport:update` on the project |

- Every search and list covers exactly one project, even for a user with access to several.
- Merges and moves never cross projects, so every report linked from a Signature is visible to anyone who can see it.
- The library takes the view/update action names as config per `kind`, so another agent (for example FinOps) can use its own.

## 8. Portal assistant

- Add the SRE MCP memory tools to the tool tiers in `src/agent/builder.py`.
- Add `search_incident_signatures` to `READ_OVERRIDES` in `src/agent/tool_registry.py` (`search_*` isn't a read prefix). Feedback and Proposal decisions are writes and go through the assistant's existing write confirmation.
- Prompt: for "has this happened before?", "how did we fix it?" or "recent incidents in my project", call these tools for the project in context (ask if none). Answer grouped by Signature: cause, how many times and when, remediations that worked, and links to each Occurrence's report.

## 9. Backstage (`openchoreo/backstage-plugins`, RCA report page)

- A **Memory** panel for the report's Occurrence: Confirm / Mark wrong / Correct / Add note, and remediation results.
- **Similar past incidents**: the report's `memory_hints` with their verdicts and links.
- **Pending Proposals** for the project, with approve/decline.

## 10. Phases

1. **Shared module on SQLite**: models, store, structured and semantic retrieval, matching, middleware with the tools and recording, tests with a fake embedder.
2. **SRE agent integration**: converter, same-cause judge, prompt rules, `memory_hints`, config.
3. **pgvector store**: the backend from here on; Helm values.
4. **Feedback and Proposals**: REST and MCP, authz, `propose_stale`, merge Proposals, report action sync.
5. **Portal assistant**: MCP tools and prompt.
6. **Backstage panel**.

The first slice is phases 1–2: see [agent-memory-mvp.md](agent-memory-mvp.md).

## Open questions

- An Investigation concludes a cause that matches a Rejected Signature (the agent ignored the "ruled out" hint, or the cause is right this time). The plan records a new Signature with a note so an engineer sees it; confirm this is the wanted behaviour.
- Ranking weights and minimum score: set from real data before the memory is relied on.
- Kubernetes event/condition reasons (`OOMKilled`, `CrashLoopBackOff`) as boosts: decide once ranking is seen on real data.
