# Agent Memory: First Slice

Phases 1–2 of [agent-memory-plan.md](agent-memory-plan.md): the shared memory module on SQLite and the SRE agent using it. When this works, phase 3 moves the backend to Postgres with pgvector. Terms are in [agent-memory/GLOSSARY.md](agent-memory/GLOSSARY.md). Rewritten 2026-12-08 after a design review.

Evaluation, and the run-reliability fixes it needs (retry on `APIConnectionError` / `StructuredOutputValidationError`, a model request timeout, a strict report schema), are planned separately.

## Scope

| In | Out (later phases) |
|---|---|
| `Signature`, `Occurrence`, `Proposal` models; SQLite store in the report DB | pgvector store (phase 3) |
| Matching at record time: same Origin + LLM same-cause judge; attach, new Signature, or attach + merge Proposal | Deciding Proposals, feedback REST/MCP, authz for users (phase 4) |
| `search_by_symptoms`, `search_by_cause`, `propose_stale` via `MemoryMiddleware` | Report action sync (`applied` / `dismissed`) (phase 4) |
| Recording `root_cause_identified` reports | Portal assistant (phase 5), Backstage (phase 6), Helm values (phase 3) |
| `memory_hints` on the report, prompt rules | Kubernetes event/condition reasons as boosts |

Proposals are created in this slice (merge on record, `propose_stale` from the agent) but stay pending: nothing can decide them until phase 4, and pending Proposals don't change search.

## 1. Library: `agents/common/src/common/memory/`

The files in [plan §2](agent-memory-plan.md#2-library-agentscommonsrccommonmemory), with these limits:
- `store.py`: SQLAlchemy over the agent's engine; `create_all` on init. Embeddings as float32 BLOBs, similarity with numpy over the scope-filtered candidates. Index on `(namespace, project, kind)` for Signatures and on `signature_id`, `report_id` for Occurrences.
- `feedback.py` is not needed yet, except removing a Signature left with no Occurrences (used by tests and phase 4).
- Optional extra `common[memory]` (`sqlalchemy[asyncio]`, `numpy`, `langchain`). The SRE agent already depends on all three.

Ranking and the hit format are as in [plan §4](agent-memory-plan.md#ranking). Starting weights:
- Symptoms: best Occurrence's cosine (0–1). Boosts: query component is an Origin +0.10; is the alerting component +0.05; same alert +0.05; same environment +0.05; same release line +0.05; Signature confirmed +0.05.
- Cause: cosine with `cause_embedding`, plus the Origin boost.
- Minimum: semantic ≥ 0.35 when a text was given and embeddings worked; otherwise at least one boost key must match. Ties: newest `last_occurred_at`.
- k = 3. Stale never returned; Rejected in a separate "ruled out" list.

Tests (fake embedder, in-memory SQLite):
- store round trip for all three models
- matching: same Origin + same cause attaches; same alert + different Origin creates a new Signature; two matches attach to the best and raise one merge Proposal; a Stale match becomes current again; a Rejected match is never attached to
- semantic ranking beats boosts; a strong symptom match from another alerting component still returns; structured fallback without embeddings; minimum score
- Rejected Signatures appear only in "ruled out"; Stale never appear
- `propose_stale` twice on one Signature gives one pending Proposal
- scope isolation: another project's Signatures never return or match

## 2. Middleware

`MemoryMiddleware(store, embedder, converter, same_cause, scope, config)`:
- registers the three tools, bound to the run's namespace + project
- `after_agent`: converter → matching → insert. Embedding failure stores without embeddings; any failure logs a warning and never fails the run.

`Agent.create` (`agents/sre-agent/src/agent/agent.py:103`) instantiates middleware classes with no arguments; it gets a way to add per-run middleware instances (scope, report id).

## 3. SRE agent integration

As in [plan §5](agent-memory-plan.md#5-sre-agent-integration-agentssre-agent): converter (`src/memory/incident.py`), same-cause judge, `memory_hints` on `RCAReport`, prompt rules, and config (`memory_enabled`, `memory_record`, `memory_db_url`, `memory_top_k`, `memory_embedding_model`, `memory_embedding_api_key`, `memory_embedding_base_url`). Embedder: `OpenAIEmbeddings` from `langchain-openai` (already a dependency), wrapped to the `Embedder` protocol.

Tests: converter on a stored `root_cause_identified` report (and `None` for the other outcomes), tools' scope binding, recording with and without embeddings, recording off.

## 4. Tickets

Tickets live in Linear, team **Agent-memory-oc** (`AGE`), as vertical slices with native "blocked by" links; the issues are the source of truth. All on branch `agent-memory-mvp` off `main`.

This slice (phases 1–2):

| Ticket | Blocked by |
|---|---|
| [AGE-5](https://linear.app/agent-memory-oc/issue/AGE-5) Per-run middleware in the SRE agent | – |
| [AGE-6](https://linear.app/agent-memory-oc/issue/AGE-6) Tracer bullet: record and recall by structured keys | AGE-5 |
| [AGE-7](https://linear.app/agent-memory-oc/issue/AGE-7) Semantic symptom search | AGE-6 |
| [AGE-8](https://linear.app/agent-memory-oc/issue/AGE-8) `propose_stale` tool | AGE-6 |
| [AGE-9](https://linear.app/agent-memory-oc/issue/AGE-9) `search_by_cause` with remediations | AGE-7 |
| [AGE-11](https://linear.app/agent-memory-oc/issue/AGE-11) Record-time matching and merge Proposals | AGE-9 |
| [AGE-12](https://linear.app/agent-memory-oc/issue/AGE-12) `memory_hints` and prompt rules | AGE-9 |

Later phases: AGE-16 (pgvector + Helm), AGE-10, AGE-13, AGE-14, AGE-17, AGE-18 (feedback, Proposals, authz), AGE-15, AGE-19 (portal assistant), AGE-20, AGE-21 (Backstage).

## Open questions

- Starting weights and minimum score are guesses: check them against the stored scenario reports in `sre-scenarios/results/` before relying on the ranking.
- Recording a cause that matches a Rejected Signature: see the plan's open questions.
