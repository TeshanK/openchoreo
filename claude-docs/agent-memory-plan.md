# Agent Memory Layer: Plan

A shared memory module for OpenChoreo agents. The SRE agent is the first user: it records each completed investigation and looks up similar past incidents during new ones. The portal assistant is the second user: it answers "has this happened before?" through the SRE agent.

## Decisions

| Topic | Decision |
|---|---|
| Data model | Generic `MemoryEntry`. Incidents are one `kind`. The RCA-specific mapping lives in the SRE agent. |
| Code location | `agents/common/src/common/memory/` (library + LangChain middleware). |
| Storage | The memory store is any SQLAlchemy URL (one `memory_entries` table). By default it is the recording agent's existing DB, so the SRE agent adds the table to its SQLite/Postgres report DB. Several agents can share one Postgres DB by pointing at the same URL (rows are told apart by `agent`); SQLite can't be shared across pods. |
| Sharing | Only agents that record need store access. Read-only agents need no DB: they use the recording agent's MCP tools (the portal assistant already uses the SRE agent's MCP). |
| Retrieval | `structured`, `semantic` or `hybrid` (config). Embeddings are optional; without them only structured works. |
| Delivery | `tool` (agent calls `search_memory`), `prefetch` (`before_agent` hook adds top matches to the first message) or `both` (config). |
| Hints, not evidence | Past entries are presented as hypotheses to verify, never as evidence. |
| Feedback | REST + MCP in this repo, plus a Backstage UI on the RCA report page (backstage-plugins repo). |
| Evaluation | Fixed fault scenarios deployed in k3d; real alerts trigger the SRE agent; compare arms. |

## 1. Data model (`common/memory/models.py`)

```python
class MemoryEntry(BaseModel):
    id: str
    agent: str                      # recording agent, e.g. "sre-agent"
    kind: str                       # "incident" (others later)
    # scope: used for authz and structured matching
    namespace: str; project: str
    environment: str | None; component: str | None
    keys: dict[str, str]            # exact-match keys, e.g. {"alert": ..., "error_signature": ...}
    text: str                       # short symptom text; what gets embedded
    body: dict[str, Any]            # kind-specific payload (see below)
    source_refs: list[str]          # e.g. RCA report ids; grows on merge
    # feedback
    status: Literal["auto", "confirmed", "corrected", "rejected", "stale"]
    notes: list[Note]               # author, time, text
    # lifecycle
    occurred_at: datetime; last_seen_at: datetime
    occurrences: int = 1
    stale_flags: list[StaleFlag]    # run id, time, reason; one per run (see §6)
    expires_at: datetime | None
    embedding: list[float] | None
    embedding_model: str | None     # model that produced `embedding`
```

`body` for `kind="incident"` (defined in the SRE agent, not the library):

| Incident field | Stored in | Returned by search |
|---|---|---|
| Symptoms | `text` (embedded) + `keys` (alert, error signature) | Yes (short summary) |
| Affected resources | scope + `body.affected_resources: [{kind, name}]` | No |
| Root cause | `body.root_cause` (engineer's correction if `corrected`) | Yes |
| Evidence | `body.evidence` (2–5 short lines) | No; via `get_past_incident(id)` |
| Remediation | `body.remediation: [{action, worked: bool \| null}]` | Yes |
| Outcome | `body.outcome` (`resolved` / `not_resolved` / `unknown`) | Yes |

A search hit: `id, when, occurrences, status, symptoms, root_cause, remediation, outcome, report link`. Evidence and affected resources stay out to keep hits to a few lines; the agent fetches them with `get_past_incident(id)` when needed.

## 2. Library (`agents/common/src/common/memory/`)

| File | Contents |
|---|---|
| `models.py` | `MemoryEntry`, `Note`, `SearchQuery`, `SearchHit` |
| `store.py` | SQLAlchemy `memory_entries` table (SQLite + Postgres), CRUD, candidate query by scope/kind/time. Indexes on `(namespace, project, kind)`, `component`, `last_seen_at`. `keys`, `body`, `notes` as JSON text; `embedding` as a float32 BLOB (numpy `tobytes`/`frombuffer`, ~6 KB at 1536 dims). |
| `signature.py` | `normalize_error(msg)`: strips ids, UUIDs, hex, IPs, numbers and timestamps so the same error matches across incidents. |
| `embeddings.py` | Optional OpenAI-compatible embeddings client. Disabled when no model is configured. |
| `retrieval.py` | Filter (scope, kind, not `rejected`, not expired) → score → top-k. |
| `middleware.py` | `MemoryMiddleware(store, converter, scope, config)`, a LangChain `AgentMiddleware` (see §3). |
| `lifecycle.py` | Expiry and duplicate merging (see §6). |

Scoring (kept simple, weights in config):
- **Structured**: same component +, same alert key +, same error signature ++, same environment +.
- **Semantic**: cosine similarity between the query embedding and each candidate's `embedding`, computed with numpy over the SQL-filtered candidates. No vector extension is needed: brute force over hundreds to thousands of entries per project takes milliseconds. If scale ever requires it, `sqlite-vec` (SQLite) or pgvector (Postgres) can be added behind the `store.py` search interface without other changes.
- **Query embedding**: the search query is embedded at search time with the same model:
  1. The agent passes `alert`, `error` and/or a free-text `description` to `search_memory`.
  2. `symptom_text()`, the same function the converter uses to build an entry's `text`, turns them into text: same layout, and errors go through `normalize_error`. Stored and query text then look alike.
  3. One embeddings API call (a few ms) gives the query vector, which is compared with cosine as above.
  - Prefetch does the same with the alert fields.
  - Only entries whose `embedding_model` equals the configured model are compared. After a model change, a backfill task re-embeds old entries from their stored `text`.
  - If the embeddings call fails or no model is configured, search falls back to structured scoring.
- **Hybrid**: weighted sum of both.
- **Both modes**: `confirmed`/`corrected` boosted, recency decay, small boost for `occurrences`.

Dependencies: the library needs `sqlalchemy`, and the middleware needs `langchain`. Add them as an optional `common[memory]` extra so agents that don't use memory don't pull them in.

## 3. Middleware

One middleware gives an agent memory:
- **`tools`**: registers `search_memory(component?, alert?, error?, description?)`. Returns compact hits (see §1): symptoms, root cause, remediation, outcome, plus id, when, occurrences, status and report link.
- **`tools`**: also registers `flag_stale_memory(entry_id, reason)`, for when a past entry no longer matches the current topology (see §6).
- **`before_agent`** (prefetch mode): runs one search from the alert/component and appends up to 3 matches to the first message, labelled as hints to verify.
- **`after_agent`**: calls the agent-supplied `converter(final_state) -> MemoryEntry | None` and records the result (merging into a duplicate if one is found).
- Every search during a run is hard-filtered to the run's namespace + project (see §6, Authorization).

Config (env): `MEMORY_ENABLED`, `MEMORY_DB_URL` (defaults to the agent's report DB URL), `MEMORY_RETRIEVAL=structured|semantic|hybrid`, `MEMORY_DELIVERY=tool|prefetch|both`, `MEMORY_EMBEDDING_MODEL`, `MEMORY_EMBEDDING_API_KEY`, `MEMORY_EMBEDDING_BASE_URL`, `MEMORY_TTL_DAYS`, `MEMORY_STALE_THRESHOLD` (default 3), `MEMORY_MERGE_SIMILARITY` (default 0.9).

## 4. SRE agent integration (`agents/sre-agent`)

- **Converter** (`src/memory/incident.py`): `RCAReport` → `MemoryEntry`. Only `root_cause_identified` reports are recorded. `text` comes from the alert name/description, alert query/metric, normalized key log lines, and metric/trace summaries. `keys` comes from the alert name and the top error signature.
- **Agent wiring** (`src/agent/agent.py`): add `MemoryMiddleware` to `RCA_AGENT` when enabled. `Agent.create` builds middleware with no arguments today, so it needs to accept per-run arguments (scope, report id).
- **Prompt** (`templates/prompts/rca_agent_prompt.j2`): past incidents are hypotheses. Check the most likely one early, confirm it with current evidence, and list it under `excluded_causes` if it's ruled out. Never cite a past incident as evidence. If a past incident refers to resources or dependencies that no longer exist or have changed, call `flag_stale_memory`.
- **Report model**: add `memory_hints: list[{entry_id, verdict: confirmed|ruled_out|stale|not_checked}]` to `RCAReport`. It shows in the UI and is what the evaluation uses to measure misleading.
- **REST** (`src/api/memory_routes.py`):
  - `GET /api/v1/memory/entries?namespace&project&component&since`
  - `GET /api/v1/memory/entries/{id}`
  - `GET /api/v1/memory/entries/by-report/{report_id}`
  - `POST /api/v1/memory/entries/{id}/feedback` with `{action: confirm|correct|reject|annotate|set_outcome, root_cause?, note?, remediation?, outcome?}`
- **MCP** (`src/mcp_server.py`): `list_past_incidents(namespace, project, component?, since?)` and `get_past_incident(id)`, plus `search_past_incidents(namespace, project, ...)` for free-text questions. `namespace` and `project` are required on every list/search tool and endpoint.
- **Authz**: see §6, Authorization.
- **Helm** (`install/helm/openchoreo-observability-plane`): `rca.memory.*` values → env vars.

## 5. Feedback

- **confirm**: status → `confirmed` (ranked higher, expires later).
- **correct**: the engineer's root cause replaces the agent's in `body`; status → `corrected`.
- **reject**: status → `rejected`; the entry is never returned again.
- **annotate**: adds a note; status unchanged.
- **set_outcome**: records what was done and whether it worked: `remediation: [{action, worked}]` and `outcome`. Status unchanged.

Remediation and outcome come from engineers, because the RCA agent can't know whether a fix worked:
- When the entry is recorded, each recommended action becomes a remediation with `worked: null`, and `outcome` is `unknown`.
- The existing report action statuses (`PUT /api/v1/rca-agent/reports/{id}`, applied/dismissed) are copied over: dismissed actions are dropped, applied ones are kept. This shows what was tried but not whether it worked.
- The engineer sets `worked` on each remediation (or adds one that was done outside the agent's recommendations) and sets `outcome`. Until then, search hits show the remediation as "result unknown".

Backstage (`openchoreo/backstage-plugins`, RCA report page):
- A **Memory** panel showing the recorded entry, with Confirm / Mark wrong / Correct / Add note, and a **Resolution** form: per remediation "worked / didn't work", add a remediation, and the outcome.
- A **Similar past incidents** list with links to their reports.
- `memory_hints` shown with their verdicts.

## 6. Keeping memory accurate

**Expiry**
- `expires_at = last_seen_at + MEMORY_TTL_DAYS` (default 180; ×2 for `confirmed`).
- Refreshed when the incident happens again (a merge updates `last_seen_at`) or an engineer confirms it.
- Search always filters out `expires_at < now`, so results are correct before cleanup runs.
- A daily task in the agent deletes expired rows. Repeated deletes do nothing, so it's safe with several replicas.

**Merging duplicates** (when recording)
1. Candidates: same `agent`, kind, namespace, project and component; not expired, `rejected` or `stale`; **same error signature** (or, with embeddings, symptom similarity ≥ `MEMORY_MERGE_SIMILARITY`).
2. Same root cause? One cheap LLM yes/no check between the new root cause and the top candidate's (the corrected one if `corrected`). Same symptoms with a different cause (the decoy case) must not merge.
3. If yes: `occurrences += 1`, update `last_seen_at`, append to `source_refs`, union remediations, take the latest outcome, and keep the feedback status.
4. If no: record a new entry.
5. If the new cause matches a `rejected` entry: record it with a note "same cause as a previously rejected entry", so an engineer can confirm or reject it.

**Stale topology**
Past entries can refer to a project layout that no longer exists, for example a removed component, a replaced database, or a changed dependency.
- When an agent finds that a past entry doesn't match the current topology, it calls `flag_stale_memory(entry_id, reason)`. This appends a `StaleFlag`, at most one per run per entry.
- When the flags reach `MEMORY_STALE_THRESHOLD` (default 3), the status becomes `stale`. Stale entries are left out of search and merging, and are shown as stale in the UI and REST.
- A threshold of more than one stops a single wrong flag from hiding a valid entry.
- The flags are cleared when the incident happens again and merges into the entry (it's still current), or when an engineer confirms it. Confirming a `stale` entry restores it.
- Stale entries still expire normally.

**Authorization**

*The agent's own identity.* Background runs use the `openchoreo-rca-agent` OAuth client, bound to the cluster-wide, view-only `rca-agent` role (`install/helm/openchoreo-control-plane/values.yaml`, `rca-agent` role and `rca-agent-binding`). The agent reads its memory table directly, so no memory permission is involved, and its cluster-wide view means scoping must be enforced in code:
- During a run, search is hard-filtered to the alert's namespace + project.
- Hints end up in a report that anyone who can view the project can read; a hint from another project would leak it. So there is no namespace-wide option.

*Users* (REST, MCP, Backstage, portal assistant): the existing PDP check with the caller's own token (`common.auth`, same as RCA report routes).

| Operation | Check |
|---|---|
| Get one entry | `rcareport:view` on the entry's `{namespace, project}`; deny if the entry has no project (fail closed, like reports) |
| List for a project | one `rcareport:view` check before the query |
| Search within a project | one `rcareport:view` check on that project before the query |
| Feedback (confirm/correct/reject/annotate/set_outcome) | `rcareport:update` on the entry's project |

- **One project only.** Every search and list is scoped to exactly one project, everywhere: RCA runs, report chat, REST, MCP and the portal assistant. There is no cross-project search, even for a user with access to several projects. This avoids mixing incidents across projects and keeps unrelated incidents out of an investigation.
- The portal assistant already forwards the user's bearer token to the SRE agent's MCP server, so every check runs as the user, not as the assistant.
- Merges never cross projects, so every report in an entry's `source_refs` is visible to anyone who can see the entry.
- Actions are reused (`rcareport:*`) because incident entries come from RCA reports and should have the same visibility. Existing roles work, with no Go or Helm changes. The library takes the view/update action names as config per `kind`, so another agent (for example FinOps) can use its own actions.

## 7. Portal assistant

- Add the new SRE MCP tools to the tool tiers in `src/agent/builder.py`.
- Add them to `READ_OVERRIDES` in `src/agent/tool_registry.py`. `search_*` isn't a read prefix, so it would otherwise be treated as a write.
- Prompt: for "has this happened before?" / "how did we fix it?" / "recent incidents in my project", call these tools for the project in context (ask the user if none) and answer with a short summary plus links to the reports.

## 8. Evaluation

**Scenarios**: a fixed set of sample apps and faults deployed in k3d, each with a known root cause. Include:
- **repeats**: the same fault more than once (does memory help?)
- **cross-component**: the same cause behind a different service, e.g. a shared DB connection limit
- **decoys**: the same symptoms with a different cause (does memory mislead?)
- **rejected history**: a past entry marked wrong (is it suppressed?)
- **changed topology**: a past cause that refers to a removed or replaced resource (is it flagged stale and not followed?)

**Procedure**:
1. **History phase**: run each scenario once and correct entries to match the ground truth where needed. Snapshot the `memory_entries` table.
2. **Test phase**: for each arm, restore the snapshot, deploy each scenario, let the alert trigger the SRE agent, and repeat each scenario 3× (LLM runs vary).

**Arms**:
- Baseline: no memory.
- Step 1: delivery `tool` vs `prefetch` vs `both`, with hybrid retrieval.
- Step 2: retrieval `structured` vs `semantic` vs `hybrid`, with the winning delivery mode.

**Metrics** (per run, gathered from the report, logs and token usage):
- root-cause accuracy vs ground truth (LLM judge + manual spot check)
- tool calls, tokens and wall time until the report is done
- mislead rate: decoy runs where a past cause is reported as the root cause
- memory use: whether and when `search_memory` was called, and the `memory_hints` verdicts

**Runner**: `agents/sre-agent/eval/`, a script that deploys or resets scenarios, waits for the reports, scores them and writes a results table.

## 9. Phases

1. **Baseline eval**: scenarios and runner, run with no memory to get a baseline.
2. **Core library**: models, store, signature, structured retrieval, middleware (tool mode), tests.
3. **SRE integration**: converter, recording, prompt, `memory_hints`, prefetch mode, config, Helm.
4. **Semantic**: embeddings, semantic and hybrid retrieval.
5. **Feedback + lifecycle**: REST/MCP feedback, authz, expiry, merging.
6. **Portal assistant**: MCP tools, prompt.
7. **Backstage UI**: memory panel, similar incidents, feedback actions.
8. **Full eval**: all arms, results write-up.

## Open questions

- Timeline and number of scenarios.
