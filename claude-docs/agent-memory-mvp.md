# Agent Memory: First Slice

Phases 1–2 of [agent-memory-plan.md](agent-memory-plan.md): the shared memory module on SQLite, recording engineer Outcomes as Signatures, and the SRE agent searching them. When this works, phase 3 moves the backend to Postgres with pgvector. Terms are in [agent-memory/GLOSSARY.md](agent-memory/GLOSSARY.md); the model is [ADR 0002](agent-memory/docs/adr/0002-catalog-of-signatures-recorded-from-engineer-outcomes.md). Rewritten 2026-12-08 for the catalog design.

Evaluation, and the run-reliability fixes it needs (retry on `APIConnectionError` / `StructuredOutputValidationError`, a model request timeout, a strict report schema), are planned separately.

## Scope

| In | Out (later phases) |
|---|---|
| `Signature`, `Proposal` models; SQLite store in the report DB | pgvector store (phase 3) |
| Recording Outcomes: Remediation applied/dismissed (report action update), cause confirmed/marked wrong (new endpoint, with authz) | Remediation results, notes, deciding Proposals, read REST/MCP (phase 4) |
| Matching: structured keys + symptom and cause similarity + LLM same-cause judge; attach, new Signature, or attach + merge Proposal | Portal assistant (phase 5), Backstage (phase 6), Helm values (phase 3) |
| `search_by_symptoms`, `search_by_cause`, `propose_stale` via `MemoryMiddleware`, with positive and negative Hints | Kubernetes event/condition reasons as boosts |
| `memory_hints` on the report, prompt rules | |

Proposals are created in this slice (merge on record, `propose_stale` from the agent) but stay pending: nothing can decide them until phase 4, and pending Proposals don't change search. `remediation_result` stays `unknown` until phase 4 adds the endpoint to set it.

## 1. Library: `agents/common/src/common/memory/`

The files in [plan §2](agent-memory-plan.md#2-library-agentscommonsrccommonmemory), with these limits:
- `store.py`: SQLAlchemy over the agent's engine; `create_all` on init. Embeddings as float32 BLOBs, similarity with numpy over the scope-filtered candidates. Index on `(namespace, project, kind)`; lookup by report id through the Refs.
- `proposals.py`: raising and deduplicating only; deciding comes in phase 4.
- Optional extra `common[memory]` (`sqlalchemy[asyncio]`, `numpy`, `langchain`). The SRE agent already depends on all three.

Ranking and the hit format are as in [plan §4](agent-memory-plan.md#ranking). Starting weights:
- Symptoms: cosine (0–1). Boosts: query component is an Origin +0.10; is the alerting component +0.05; same alert +0.05; cause correct +0.05; Remediation worked +0.05.
- Cause: cosine with `cause_embedding`, plus the Origin boost.
- Minimum: semantic ≥ 0.35 when a text was given and embeddings worked; otherwise at least one boost key must match. Ties: newest `last_seen_at`.
- k = 3. Stale never returned; `cause_verdict: incorrect` only in the "ruled out" list.

Tests (fake embedder, in-memory SQLite):
- store round trip for Signatures and Proposals
- recording: an applied Remediation creates a Signature; the same symptom + cause + Remediation on another report adds a Ref; a different Remediation for the same cause is a new Signature; a cause Outcome sets `cause_verdict` on the report's Signatures, or records a Signature without a Remediation; marked wrong with a correction also records the corrected cause as correct
- matching: same alert + different Origin creates a new Signature; two manual RCAs never match on their shared synthetic alert; two matches attach to the best and raise one merge Proposal; a Stale match becomes current again
- semantic ranking beats boosts; structured fallback without embeddings; minimum score
- incorrect causes appear only in "ruled out"; Stale never appear; Signatures with the same cause are grouped into one hit
- `propose_stale` twice on one Signature gives one pending Proposal
- scope isolation: another project's Signatures never return or match

## 2. Middleware

`MemoryMiddleware(store, embedder, scope, report_id, config)`: registers the three tools, bound to the run's namespace + project. It does not record.

`Agent.create` (`agents/sre-agent/src/agent/agent.py`) builds middleware per Investigation with the run's scope and report id (AGE-5).

## 3. SRE agent integration

As in [plan §5](agent-memory-plan.md#5-sre-agent-integration-agentssre-agent): converter (`src/memory/incident.py`), same-cause judge, recording on report action updates, the cause Outcome endpoint (`POST /api/v1/memory/reports/{report_id}/cause`, `rcareport:update`), `memory_hints` on `RCAReport`, prompt rules, and config (`memory_enabled`, `memory_record`, `memory_db_url`, `memory_top_k`, `memory_embedding_model`, `memory_embedding_api_key`, `memory_embedding_base_url`). Embedder: `OpenAIEmbeddings` from `langchain-openai` (already a dependency), wrapped to the `Embedder` protocol.

Tests: converter on a stored `root_cause_identified` report (and refused for the other outcomes); `alert_id` taken from the stored report row; a manual RCA records with `source: manual` and no `alert_id`; an `applied` and a `dismissed` action update each record; the cause endpoint records and checks `rcareport:update`; tools' scope binding; recording without embeddings; recording off.

## 4. Tickets

Tickets live in Linear, team **Agent-memory-oc** (`AGE`), as vertical slices with native "blocked by" links; the issues are the source of truth. All on branch `agent-memory-mvp` off `main`.

**The tickets below still describe the ADR 0001 design.** Proposed changes for the catalog design, not yet made in Linear:

| Ticket | Today | Proposed | Blocked by |
|---|---|---|---|
| [AGE-5](https://linear.app/agent-memory-oc/issue/AGE-5) | Per-run middleware | Unchanged | – |
| [AGE-6](https://linear.app/agent-memory-oc/issue/AGE-6) | Tracer bullet: record Investigations as Signatures at run end, recall by structured keys | Tracer bullet: an applied report action records a Signature; `search_by_symptoms` recalls it by structured keys | AGE-5 |
| [AGE-7](https://linear.app/agent-memory-oc/issue/AGE-7) | Semantic symptom search | Unchanged | AGE-6 |
| [AGE-8](https://linear.app/agent-memory-oc/issue/AGE-8) | `propose_stale` tool | Unchanged | AGE-6 |
| [AGE-9](https://linear.app/agent-memory-oc/issue/AGE-9) | `search_by_cause` with remediations | `search_by_cause` grouping a cause's Remediations with decision and result | AGE-7 |
| [AGE-11](https://linear.app/agent-memory-oc/issue/AGE-11) | Record-time matching and merge Proposals | Outcome matching (structured + fuzzy + same-cause judge) and merge Proposals | AGE-9 |
| [AGE-12](https://linear.app/agent-memory-oc/issue/AGE-12) | `memory_hints` and prompt rules | Same, with negative Hints (ruled out, didn't work) in the prompt | AGE-9 |
| [AGE-13](https://linear.app/agent-memory-oc/issue/AGE-13) | Confirm and annotate an Occurrence (phase 4) | **Into this slice**: cause Outcomes (confirm / mark wrong with optional correction) endpoint with authz; "ruled out" list | AGE-11 |
| [AGE-17](https://linear.app/agent-memory-oc/issue/AGE-17) | Correct and reject an Occurrence; ruled-out results | Merge into AGE-13; cancel | – |
| [AGE-14](https://linear.app/agent-memory-oc/issue/AGE-14) | Remediation results and report action sync | Remediation result and notes endpoints (report action sync moves to AGE-6) | AGE-13 |
| AGE-10, 15, 16, 18–21 | Read REST/MCP, portal, pgvector, Proposals, Backstage | Wording: Occurrence → Signature/Ref, feedback → Outcome | as today |

## Open questions

- Starting weights and minimum score are guesses: check them against the stored scenario reports in `sre-scenarios/results/` before relying on the ranking.
- The plan's open questions on conflicting cause Outcomes, verdicts across Remediations, and the symptom text source.
