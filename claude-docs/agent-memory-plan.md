# Agent Memory Layer: Plan

A shared memory module for OpenChoreo agents. Memory is a catalog of failures engineers have dealt with: each **Signature** is one symptom + root cause + Remediation combination, with whether the cause was right and whether the Remediation worked. The SRE agent searches it during an Investigation; engineers' **Outcomes** on RCA reports fill it. The portal assistant answers "has this happened before?" and "how did we fix it last time?" through the SRE agent. Terms are defined in [agent-memory/GLOSSARY.md](agent-memory/GLOSSARY.md); the model is explained in [ADR 0002](agent-memory/docs/adr/0002-catalog-of-signatures-recorded-from-engineer-outcomes.md), which supersedes [ADR 0001](agent-memory/docs/adr/0001-signatures-with-engineer-approved-lifecycle.md). Rewritten 2026-12-08 for the catalog design.

Evaluation is planned separately and is not part of this plan.

## Decisions

| Topic | Decision |
|---|---|
| What memory is | A catalog of **Signatures**, not a log of Investigations. The RCA report is the per-Investigation record; a Signature lists the alerts and reports it came from. One table. |
| Unit of memory | A **Signature**: one distinct combination of symptom, root cause and Remediation (or none). Kept whether right or wrong. |
| Judgements | Two separate fields: **Cause verdict** (unreviewed / correct / incorrect / disputed) and **Remediation result** (unknown / worked / didn't work). |
| When it is recorded | Only on an engineer **Outcome** on an RCA report: Remediation applied, Remediation dismissed, cause confirmed, cause marked wrong. Never at the end of an Investigation. |
| Remediation result | Set later by an engineer, separately from the Outcome that recorded the Remediation. |
| Matching | Structured (project, kind, Origin, alert rule, Remediation target and change) plus fuzzy (symptom and cause embeddings). The same cause is the rule `search_by_cause` groups by, so one rule decides it in search and recording; no LLM call. |
| Lifecycle | Merging two Signatures and marking one **Stale** are **Proposals** that an engineer approves. Nothing is deleted for being old. |
| Hints | Search hits are hypotheses, never evidence. Positive Hints (cause not ruled out, Remediation not failed) and negative Hints (cause incorrect, Remediation didn't work) are both returned, labelled. The report records a verdict for each Hint (`memory_hints`). |
| Search tools | `search_by_symptoms` (once symptoms are seen) and `search_by_cause` (once there is a hypothesis; returns the cause's Remediations and results). No prefetch. |
| Scope | Exactly one project for every read, search, change and Proposal. Nothing crosses projects. |
| Permissions | Reuse `rcareport:view` (read, search) and `rcareport:update` (Outcomes, Remediation results, Proposal decisions). No new roles. |
| Code location | `agents/common/src/common/memory/`: library, recording entry point and a LangChain middleware for search. An agent supplies a converter and its run's project scope. |
| Readers without a store | The portal assistant reads and gives Outcomes through the SRE agent's MCP tools, with the user's own token. |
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
    keys: dict[str, str]             # structured symptom keys, e.g. alert rule (alert-started only), alerting component
    symptom_text: str                # embedded for search_by_symptoms
    symptom_embedding: list[float] | None
    cause_text: str                  # embedded for search_by_cause
    cause_embedding: list[float] | None
    embedding_model: str | None
    remediation: Remediation | None  # None when recorded from a cause Outcome alone
    cause_verdict: Literal["unreviewed", "correct", "incorrect", "disputed"]
    remediation_result: Literal["unknown", "worked", "didnt_work"]
    stale: bool
    refs: list[Ref]                  # the alerts and reports it came from
    body: dict[str, Any]             # kind-specific (see below)
    notes: list[Note]                # author, time, text
    created_at: datetime; last_seen_at: datetime

class Remediation(BaseModel):
    action: str                      # what was done, in words
    target: dict[str, str]           # structured match key, e.g. target kind + name + changed fields
    decision: Literal["applied", "dismissed"]

class Ref(BaseModel):
    source: Literal["alert", "manual"]  # observer alert, or a manual RCA from the portal assistant
    alert_id: str | None             # the observer's alert entry (its Incident, if any, is found through it); None for manual
    report_id: str                   # its RCA report
    outcome: Literal["remediation_applied", "remediation_dismissed", "cause_confirmed", "cause_marked_wrong"]
    by: str; at: datetime
    change: dict[str, Any] | None    # what the report's Remediation changes, with its values
    correction: bool                 # listed on the cause given as the right one when marking the report's wrong: its cause_confirmed, and the report's Remediation Outcomes
    withdrawn: bool                  # taken back by the report's later cause Outcome; kept only as the last Ref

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

`body` for `kind="incident"` (defined in the SRE agent, not the library): `root_cause` (summary + short analysis; the engineer's text after a correction) and `evidence` (2–5 short observations from the first report).

Rules:
- A Signature exists only because of an Outcome; every Outcome adds a `Ref`.
- `cause_verdict` is derived from the cause Outcomes on the Signature's Refs, one per report (a report's latest replaces its earlier one): `correct` when they confirm, `incorrect` when they mark it wrong, `disputed` when they disagree, `unreviewed` when there are none. (Decided 2026-12-10, AGE-13: show the split rather than let the latest Outcome win.)
- `remediation_result` starts `unknown` and only an engineer sets it.
- **Stale** is set only by an approved Proposal. A new Outcome attaching to a Stale Signature makes it current again.

## 2. Library (`agents/common/src/common/memory/`)

| File | Contents |
|---|---|
| `models.py` | `Signature`, `Remediation`, `Ref`, `Proposal`, `Note`, `Outcome`, `SearchHit` |
| `store.py` | `MemoryStore` interface + SQLAlchemy implementation: `memory_signatures` and `memory_proposals` tables, CRUD, candidate queries by `(namespace, project, kind)`, lookup by `report_id`. JSON columns as text. |
| `vectors.py` | Embedding storage per backend (see Storage). |
| `embeddings.py` | An `Embedder` protocol (`async embed(texts) -> list[vector]`). No provider dependency; the agent supplies it. |
| `recording.py` | `record_outcome(outcome, draft)`: applies an Outcome (see §3). |
| `matching.py` | Which Signature a draft matches (see §3). |
| `retrieval.py` | `search_by_symptoms`, `search_by_cause`: scope filter → score → minimum score → top-k, positive and negative Hints labelled. |
| `edits.py` | `MemoryEditor`: an engineer's Remediation result and notes on a Signature, each checked with the kind's update action on the Signature's project. A result is refused for a Signature without an applied Remediation. |
| `proposals.py` | Raising, deduplicating and deciding Proposals. |
| `middleware.py` | `MemoryMiddleware` (search tools only, see §4). |

Optional extra `common[memory]`: `sqlalchemy[asyncio]`, `numpy`, `langchain`; `pgvector` for the Postgres store. Agents that don't use memory don't pull them in.

### Storage

| Backend | Embeddings stored as | Similarity computed |
|---|---|---|
| SQLite (first, then dev and tests) | float32 BLOB | numpy, brute force over the scope-filtered candidates |
| Postgres with pgvector (from phase 3 on) | unsized `vector` column | in SQL with `<=>`, scope filter in `WHERE`, the 50 most alike returned |
| Postgres without pgvector | float32 BLOB | as SQLite; a warning is logged at startup |

- The store returns candidates with their raw similarities; boosts, minimum score and top-k are applied by one shared ranking function, so all backends rank the same. Every backend, SQLite too, returns the 50 most alike Signatures plus every one that can't be compared (no embedding, or another model's), which only the boosts can rank (decided 2026-12-14, AGE-16).
- Postgres is the user's own DB (`SQL_BACKEND_URI`): the store runs `CREATE EXTENSION IF NOT EXISTS vector` at startup and falls back to BLOB mode if that fails. The extension isn't trusted, so usually an administrator has to create it first. A table keeps the storage it was created with: one created in BLOB mode stays so, with a warning, once pgvector is there. It ranks the same; converting it can be a follow-up (decided 2026-12-14, AGE-16).
- No ANN index: one project's catalog is small and an exact scan is correct. The `vector` column is unsized, so changing the embedding model needs no migration; `embedding_model` keeps comparisons within one model. After a model change, a backfill re-embeds from the stored texts.
- `refs` is a JSON list on the Signature row, not a separate table. Lookup by report id searches it (`json_each` on SQLite, a JSONB containment index on Postgres, over the text column cast to JSONB). Adding a Ref reads and rewrites the row inside one transaction with the row locked (`SELECT … FOR UPDATE` on Postgres; SQLite serializes writes), so two Outcomes arriving at once can't lose one.
- Default DB is the recording agent's existing report DB. Several agents can share one Postgres by pointing at the same URL (rows are told apart by `agent`).

## 3. Recording Outcomes and matching

An Outcome arrives (§6) with the report id. The agent's converter turns the stored RCA report (plus the Remediation, for Remediation Outcomes) into a Signature draft; `record_outcome` then applies it.

**Matching a draft to an existing Signature** (all must hold):
1. **Structured**: same project and kind; `origins` overlap; for a Remediation draft, the same Remediation `target` (target kind, name and changed fields), or both without a Remediation.
2. **Symptom**: same alert rule key (alert-started reports only), or symptom similarity above the floor.
3. **Cause**: the same cause as `search_by_cause` groups: cause embeddings of one model at least 0.75 alike, or without them the same cause text ignoring case and spacing. (Changed 2026-12-09 from an LLM same-cause judge: Origin and Remediation target already have to match, the rule is the one search uses, and report updates make no LLM call.) A Signature the report's Investigation confirmed as a Hint (`memory_hints`, verdict `confirmed`) has the same symptoms and cause whatever the similarity, and is preferred: the agent judged its cause holds here. Embeddings can't always see this: in the e2e run the agent's "crash-looping productcatalog" was 0.51 alike to the engineer's correction "memory limit 5Mi too low, OOMKilled" and 0.76 to the cause marked wrong (decided 2026-12-11, AGE-23).

Stale Signatures are candidates (a match brings them back). A cause engineers confirmed and one they marked wrong are never the same cause, however alike; a Signature whose Cause verdict is `incorrect` matches an unreviewed draft only when no other Signature does, so a cause alike to both a cause marked wrong and its correction goes with the correction, and no merge Proposal pairs them (decided 2026-12-11, AGE-23).

**By Outcome:**
- **Remediation applied / dismissed**: match the (symptom, cause, Remediation) draft. No match: new Signature, `remediation_result: unknown`. Match: add the Ref, update `last_seen_at`. If the report already has a cause Outcome on its own Signatures, its Ref comes along, so the Cause verdict counts that report. If the report's cause was marked wrong with a correction, the draft takes the corrected cause instead, and the correction's `cause_confirmed` comes along (decided 2026-12-11, AGE-23). If the report's only Signature is its cause-only one, backed by no other report, and the draft matches nothing, it is filled in instead of creating another; when the draft joins another Signature, which then lists the report's cause Outcome, the cause-only one is withdrawn (built 2026-12-11, AGE-23).
- **Cause confirmed / marked wrong**: add the cause Outcome's Ref to every Signature that lists this report with the report's own cause (the same cause rule as matching), replacing that report's earlier cause Outcome, and derive `cause_verdict` again. If there is none, record a (symptom, cause) Signature without a Remediation. Marked wrong with a corrected cause and Origin also records a (symptom, corrected cause) Signature through matching, its Ref a `cause_confirmed` from the same report marked `correction`; it never matches the report's own Signatures (those listing the report other than for a correction), however alike. A report's earlier cause Outcome on any other Signature (an earlier correction) is withdrawn; a Signature left listing no other report keeps that Ref marked `withdrawn` instead of being removed: it counts for no Cause verdict and is never a Hint, and a new Outcome attaching to it replaces it (decided 2026-12-10, AGE-13). Other reports' Signatures with the same symptom and cause are not changed (decided 2026-12-10, AGE-13).
  - **The report's Remediation Outcomes go with the cause the engineer holds right** (decided 2026-12-11, AGE-23). Marked wrong with a correction: each is recorded with the corrected cause (Refs marked `correction`, with the correction's `cause_confirmed`) and taken off the report's own Signature. Confirmed after a correction: they come back to the report's own Signature with that Remediation, else fill in its cause-only Signature if no other report backs it, else are recorded through matching. A Signature they leave that then lists no Remediation Outcome becomes cause-only: its Remediation and its Remediation result go with them (the result only onto a Signature that has none). So a Remediation that worked is found under the right cause, not under the cause marked wrong. A Signature other reports applied or dismissed the same Remediation on keeps it and its result: those reports never rejected that cause. A Remediation Outcome given after a correction goes with the corrected cause, filling in the correction's cause-only Signature when only this report backs it.
- **Several matches**: attach to the best and raise a merge Proposal for the others.
- Only `root_cause_identified` reports can be recorded; an Outcome on any other report is refused.
- **Manual RCAs** (started from the portal assistant with `analyze_runtime_state`) are recorded like any other report. They have no observer alert, so their Ref has `source: manual` and no `alert_id`, and they never match or boost on "same alert": their synthetic rule `manual-rca-trigger` is the same for all of them. They match on Origin, cause and symptom similarity only.

Embedding failures don't block recording: the Signature is stored without embeddings and is still found by structured matching. A recording failure is reported to the caller; it never changes the RCA report.

## 4. Middleware (search during an Investigation)

- **Tools** (bound to the run's project; the model can't pass namespace or project):
  - `search_by_symptoms(symptoms, component?, alert?)`
  - `search_by_cause(cause, origin?)`
  - `propose_stale(signature_id, reason)`: for a hit whose Origin or configuration no longer exists. One pending Proposal per Signature; a second call adds the reason to it. The Proposal records the run's report id.
- No recording in the run (ADR 0002).
- `Agent.create` builds middleware per Investigation with the run's scope and report id (AGE-5).

### Ranking

- **Symptoms**: cosine between the query and `symptom_embedding`. Boosts: query component is an Origin; query component is the alerting component; same alert (alert-started refs only); cause correct; Remediation worked.
- **Cause**: cosine between the query and `cause_embedding`, plus the Origin boost.
- **Minimum**: a semantic floor when a text was given and embeddings worked; otherwise at least one boost key must match. Weights and floor are tuned on real data, then fixed.
- **Fallback**: without embeddings (not configured, failed, or no text), the boosts alone rank.
- **Negative Hints**: Signatures with `cause_verdict: incorrect` are returned in a separate `ruled_out` list (ranked and grouped the same way, k each), never ranked as candidates. A `disputed` cause stays a candidate; each hit's `cause_outcomes` counts the reports that confirmed it and marked it wrong. A `didnt_work` Remediation is shown on its hit as "didn't work".
- Signatures with the same cause are grouped into one hit, listing each Remediation with its result.
- Stale Signatures are never returned. k = 3.

A hit: Signature ids, Cause verdict with `cause_outcomes` (how many reports confirmed the cause and how many marked it wrong), how many reports (labelled alert or manual) and the last date, short symptoms, root cause, Origin, Remediations with decision, result ("result unknown" until an engineer sets it) and `changes` (each different change applied or dismissed with its values and last time, newest first; `null` for Outcomes recorded without it, left out when none was kept; the one result doesn't say which of several worked; AGE-28), report links, and `evidence`: what proved the cause, from the best Signature's `body["evidence"]` (added in AGE-12, so the agent knows what to look for).

## 5. SRE agent integration (`agents/sre-agent`)

- **Converter** (`src/memory/incident.py`): stored RCA report (+ Remediation) → Signature draft, only for `root_cause_identified`.
  - `origins`: components/Resources of the top root cause's findings. `keys`: alert rule (alert-started reports only), alerting component.
  - `symptom_text`: alert name and description, source query/metric, key error lines as logged. Observations only, no conclusions.
  - `cause_text`: top root cause summary + Origin.
  - `Ref.alert_id` comes from the stored report row's `alert_id`, which the observer supplied, not from the LLM's echo. The RCA receives the observer's alert id, not the Incident's own id. A manual RCA's report row holds a locally made `manual-…` id: the converter sets `source: manual` and leaves `alert_id` empty instead of storing it.
  - `remediation.target`: from the report's `recommended_actions` change (target kind, release binding, changed fields).
  - `Ref.change`: the same change with its values. On the Ref, not the Remediation, because other values for the same fields are still the same Remediation: each report keeps its own (decided 2026-12-14, AGE-28). It is part of the engineer's Outcome, so copying it from the report is within ADR-0002.
- **Report actions**: when an action's status changes to `applied` or `dismissed` (`PUT /api/v1/rca-agent/reports/{id}`), that is a Remediation Outcome and is recorded (§3).
- **Report model**: `RCAReportWithMemory(RCAReport).memory_hints: list[MemoryHint]`, `MemoryHint{signature_ids, verdict: confirmed | ruled_out | stale | not_checked, note}`, one entry per Hint (a hit can group several Signatures). The subclass is the RCA agent's response format only when memory is on, so with memory off the schema and report are unchanged. The memory middleware adds an entry for each Hint its searches returned that the agent left out: `ruled_out` for one returned under `ruled_out`, `not_checked` for any other, with a note that the agent gave no verdict (decided 2026-12-14, AGE-26: the model skips entries despite the prompt).
- **Prompt** (`rca_agent_prompt.j2`, only when memory is on):
  - Once you have seen the symptoms, call `search_by_symptoms` with them in your own words plus a key error line. With a candidate cause, call `search_by_cause` to see what worked and what didn't.
  - Hints are hypotheses, never evidence. The same symptoms can have a different Origin: check the past Origin's current state before naming it.
  - A Hint's `evidence` is what proved its cause last time: look for the same signs in this alert window first.
  - Judge a Hint on alert-window evidence, like any other cause: its configuration may have been changed back since, so a value that looks right now does not rule it out. (Added after scenario 09 on 2026-12-10, where Hints were ruled out on current state.)
  - A Hint under `ruled_out` is a cause engineers marked wrong for these symptoms: don't conclude it without new evidence. A `disputed` Hint is one engineers disagreed on: treat it as unreviewed. Don't recommend a Remediation that didn't work without saying why it would work now.
  - If a hit's Origin or configuration no longer exists, call `propose_stale`.
  - A Hint under `ruled_out` goes in `excluded_causes` with that verdict as the rationale; it is the one cause that may be excluded without alert-window evidence. Record a verdict for every Hint in `memory_hints`.
- **Config** (`src/config.py`): `memory_enabled` (default false), `memory_record` (default true), `memory_db_url` (default: report DB), `memory_top_k` (3), `memory_embedding_model` (empty = structured only), `memory_embedding_api_key`, `memory_embedding_base_url` (default: the RCA model's).
- **Helm** (`install/helm/openchoreo-observability-plane`): `rca.memory.{enabled, record, topK, embedding.model, embedding.baseUrl}` → env vars. `MEMORY_DB_URL` and `MEMORY_EMBEDDING_API_KEY` hold credentials, so they come from the Secret `rca.secretName`, like `SQL_BACKEND_URI` (AGE-16).

## 6. Outcomes, Remediation results and Proposals

**Outcomes** (each records or updates Signatures, §3):
- Remediation applied / dismissed: the existing report action update.
- `POST /api/v1/memory/reports/{report_id}/cause` `{verdict: correct|incorrect, root_cause?, origin?}`.

**On a Signature**:
- `POST /api/v1/memory/signatures/{id}/remediation-result` `{result: worked|didnt_work}`: only for a Signature with an applied Remediation.
- `POST /api/v1/memory/signatures/{id}/notes` `{note}`: by the caller, timestamped now; nothing else changes.
- Both need recording on (404 otherwise), like the cause Outcome. A Remediation result can be changed later; it never goes back to `unknown`. (Built 2026-12-10, AGE-14.)

**Proposals**: list pending ones for a project; approve or decline.
- Approving a merge moves the absorbed Signatures' Refs and notes into the kept one and removes the absorbed ones.
- Approving stale sets `stale`.
- Pending Proposals change nothing in search.

Reads (`common.memory.MemoryReader`, shared by REST and MCP; a Signature is returned without its embeddings):
- `GET /api/v1/memory/signatures?namespace&project&component&since&cause_verdict`: Stale Signatures included and flagged, last seen newest first; `component` matches an Origin or the alerting component.
- `GET /api/v1/memory/signatures/{id}`: with its `refs`, the alerts and reports it came from.
- `GET /api/v1/memory/signatures/by-report/{report_id}`: through the Signatures' `refs`, not the report store.
- `GET /api/v1/memory/proposals?namespace&project&status`
- `POST /api/v1/memory/proposals/{id}/decision` `{decision: approve|decline}`

MCP (`src/mcp_server.py`): `list_incident_signatures`, `get_incident_signature`, `search_incident_signatures` (free text), `record_cause_outcome`, `set_remediation_result`, `list_memory_proposals`, `decide_memory_proposal`. `namespace` and `project` are required on every list and search.

## 7. Authorization

*The agent's own identity.* Background runs use the `openchoreo-rca-agent` OAuth client with the cluster-wide, view-only `rca-agent` role. The agent reads its memory tables directly, so scope is enforced in code: every search and Proposal during a run is filtered to the alert's namespace + project. A Hint from another project would leak it into a report, so there is no namespace-wide option.

*Users* (REST, MCP, portal assistant, Backstage): the existing PDP check with the caller's own token (`common.auth`, as for RCA report routes).

| Operation | Check |
|---|---|
| Get a Signature | `rcareport:view` on its project; deny if it has no project (fail closed) |
| Signatures for a report | as a get, on the Signatures' own project (one check per project) |
| List or search in a project | one `rcareport:view` check on that project before the query |
| Outcomes, Remediation results, notes, Proposal decisions | `rcareport:update` on the project |

- Every search and list covers exactly one project, even for a user with access to several.
- Matching and merges never cross projects, so every report linked from a Signature is visible to anyone who can see it.
- The library takes the view/update action names as config per `kind`, so another agent (for example FinOps) can use its own.

## 8. Portal assistant

- Add the SRE MCP memory tools to the tool tiers in `src/agent/builder.py`.
- Add `search_incident_signatures` to `READ_OVERRIDES` in `src/agent/tool_registry.py` (`search_*` isn't a read prefix). Outcomes, Remediation results and Proposal decisions are writes and go through the assistant's existing write confirmation.
- Prompt: for "has this happened before?", "how did we fix it?" or "recent incidents in my project", call these tools for the project in context (ask if none). Answer grouped by cause: how many times and when, Remediations that worked and didn't, causes ruled out, and links to the reports.

## 9. Backstage (`openchoreo/backstage-plugins`, RCA report page)

- A **Memory** panel for the report: Confirm cause / Mark cause wrong (with an optional corrected cause) / Add note; the report's Signatures with their Remediation results, settable once applied.
- **Similar past incidents**: the report's `memory_hints` with their verdicts and links.
- **Pending Proposals** for the project, with approve/decline.

## 10. Phases

1. **Shared module on SQLite**: models, store, recording Outcomes and matching, structured and semantic retrieval, middleware with the search tools, tests with a fake embedder.
2. **SRE agent integration**: converter, recording on report action updates, the cause Outcome endpoint with authz, prompt rules, `memory_hints`, config.
3. **pgvector store**: the backend from here on; Helm values.
4. **Results and Proposals**: Remediation results, notes, `propose_stale` decisions and merge Proposal decisions, read REST and MCP with authz.
5. **Portal assistant**: MCP tools and prompt.
6. **Backstage panel**.

The first slice is phases 1–2: see [agent-memory-mvp.md](agent-memory-mvp.md).

## Open questions

- **Symptom text source**: the stored report's alert name and description are the LLM's echo of the alert. Decide whether to store the observer's alert payload with the report so the converter can use it.
- **Dismissed Remediations as Hints**: shown with their decision, ranked like any other; decide whether they should rank lower.
- Ranking weights and minimum score: set from real data before memory is relied on.
- Kubernetes event/condition reasons (`OOMKilled`, `CrashLoopBackOff`) as boosts: decide once ranking is seen on real data.
