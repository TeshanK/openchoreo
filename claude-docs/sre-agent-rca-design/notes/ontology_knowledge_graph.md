# Ontology and (temporal) knowledge graph as the substrate for the OpenChoreo RCA agent

Scope: replacing the ~3,150-word prose system prompt of the OpenChoreo SRE agent (Python, LangChain v1, ReAct, MCP tools) with an ontology + temporal knowledge graph served through tools, plus incident memory as graph nodes. Research date 2026-12-18. Local precedents (kwatch, ongrid) were read as data only, not run.

Source-quality flags used below: **[vendor]** = written by the company selling the product; **[small-N]** = very few scenarios; **[abstract-only]** = only the arXiv abstract page was read, not the full paper.

---

## 1. Published evidence that KGs / dependency graphs / GraphRAG improve LLM RCA or ops agents

### Takeaway
Direct, controlled evidence that a topology or causal graph improves LLM RCA accuracy is thin. It exists mostly as vendor studies with tiny samples, or as framework papers that do not isolate the graph's effect. The strongest independent 2026 result points the other way on *procedure*: simple harnesses that let a capable model look freely beat hand-crafted RCA agents. So the graph should be offered as **facts behind tools**, not as a prescribed investigation pipeline. Absolute RCA accuracy on public benchmarks is still low (11–14% on OpenRCA and ITBench), so expect gains on specific failure classes (victim vs origin, upstream/downstream confusion) rather than a broad step change.

### Cited Findings
- **Causely benchmark (May 2026) [vendor][small-N][abstract-only]:** Claude Code, OpenAI Codex and HolmesGPT (Sonnet and Gemini backends) were run with and without access to Causely's causal/topology layer on injected faults in a 24-microservice OpenTelemetry demo. There were only two scenarios (one active incident, one healthy baseline). With the layer, on the active fault: diagnosis accuracy rose from 75% to 100%, time-to-diagnosis fell 63%, tokens fell 60%, tool calls fell 78%, and cost per run fell 57%. The authors appear to be Causely staff (the paper proposes Causely), but the page lists no affiliations — [arXiv 2605.18327](https://arxiv.org/abs/2605.18327)
- **Causely's framing [vendor]:** it separates an auto-discovered *knowledge graph* (what is connected to what) from a *causal model* (root causes, the symptoms they produce, and how they propagate) — [search summary of Causely material, via arXiv 2605.18327](https://arxiv.org/pdf/2605.18327)
- **GALA+ (ASE '26, submitted 2026-08-10) [abstract-only]:** an LLM agent framework that uses service dependencies to limit exploration and hallucination. It starts with STRIX, a scoring module over trace and graph structure. It beats the strongest LLM-based baseline by more than 25 percentage points in AC@1 on two microservice benchmarks (names not given in the abstract), and receives the highest ratings from SRE reviewers. The abstract does not show an ablation with and without the graph, so the graph's own contribution is not isolated — [arXiv 2608.08968](https://arxiv.org/abs/2608.08968)
- **Counter-evidence: "Free to Look, Free to Reason" (2026-10-26) [abstract-only]:** on RCAtlas (90 validated cases drawn from 8 public datasets), three simple harnesses scored 65–77% PR@1 on three mid-tier models: one LLM call over an evidence package, a SQL agent, and the Codex coding agent. Five published hand-crafted LLM RCA agents scored 16–53%, and non-LLM statistical and causal methods scored 6–39%. Prescribed steps used between a tenth and all of an agent's model calls, and a case study shows they can skip decisive evidence. More reasoning effort changed accuracy by only a few points but multiplied time by up to 7× — [arXiv 2610.35767](https://arxiv.org/abs/2610.35767)
- **Trajectory study (2026-08, rev. 2026-10) [abstract-only]:** 5,000 trajectories from nine agent frameworks and two backbone models on RCABench, using fault-propagation paths as the causal reference. Correct localization can hide weak causal reconstruction. Failed runs drift to unrelated services or repeat shallow queries. The recurring failure families are omitted evidence, misinterpreted evidence and unsupported reasoning. A lightweight defense raised Acc@1 by 3.5–35.1 pp in every configuration tested — [arXiv 2608.21310](https://arxiv.org/abs/2608.21310)
- **OpenRCA (ICLR 2025):** the best model, Claude 3.5, solved only 11.34% of failure cases, even with a specialized RCA agent — [ICLR 2025 paper](https://proceedings.iclr.cc/paper_files/paper/2025/file/d29b8d53678015079e1d245c023e49d2-Paper-Conference.pdf); [OpenRCA README](https://raw.githubusercontent.com/microsoft/OpenRCA/main/README.md)
- **ITBench (IBM, 2025):** agents on state-of-the-art models resolved 13.8% of SRE scenarios — [arXiv 2502.05352](https://arxiv.org/pdf/2502.05352)
- **Cloud-OpsBench (2026):** treats topology as one of four evidence channels. Its scoring also requires the agent to trace the failure and gather evidence, not just give the right final answer. It classes OpenRCA, ITBench and AIOpsLab as outcome-only benchmarks. Scores were not retrieved — [arXiv 2603.00468](https://arxiv.org/html/2603.00468)
- **Microsoft RCACopilot (EuroSys 2024):** about a year of real Microsoft incidents. Root-cause category prediction reached Micro-F1 0.766 and Macro-F1 0.533. It uses handler-based diagnostic collection that has run at Microsoft for over four years, with no graph. The metric is category classification, so it is not comparable to localization accuracy — [arXiv 2305.15778](https://arxiv.org/html/2305.15778v3)
- **Meta (2024-06-24) [vendor/internal]:** in backtesting on historical investigations in the web monorepo, the root cause was in the top 5 suggested code changes 42% of the time. A heuristic retriever (code and directory ownership, *runtime code graph exploration*) cuts thousands of changes to a few hundred. A fine-tuned Llama 2 7B then ranks them in "election" rounds of at most 20. Low-confidence answers are withheld, trading reach for precision — [Meta Engineering](https://engineering.fb.com/2024/06/24/data-infrastructure/leveraging-ai-for-efficient-incident-response/)
- **Traversal [vendor]:** its "Causal Search Engine" checks hypotheses against a "Production World Model" to decide whether a candidate is upstream or downstream of the symptom in the dependency graph. Claims of 2–4 minute RCA and >90% accuracy "when the root cause is in the data" are company-sourced and unverified — [Traversal glossary](https://www.traversal.com/glossary/causal-search-engine)
- **Commercial service-map RCA (Dynatrace, Instana, Datadog Watchdog):** these localize faults along a service map built from traces, so they need tracing coverage and miss calls nobody instruments (secondary source). Dynatrace's own Smartscape documentation was not retrieved — [secondary article](https://aitheresa.ai/blog/ai-root-cause-analysis/)
- **Other KG-RCA work seen only as titles:** KGroot (knowledge graph + GCN, [arXiv 2402.13264](https://arxiv.org/pdf/2402.13264)), Flow-of-Action (SOP-enhanced multi-agent, [arXiv 2502.08224](https://arxiv.org/pdf/2502.08224)), OpsAgent ([arXiv 2510.24145](https://arxiv.org/pdf/2510.24145)), agentic memory for root cause localization ([arXiv 2601.02732](https://arxiv.org/pdf/2601.02732)), and KRCA ([arXiv 2607.01788](https://arxiv.org/pdf/2607.01788)).
- **Local precedent, kwatch:** a deterministic engine walks typed links upstream from every failure, keeps candidates that are unhealthy or changed inside the causal window, and scores them with a propagation table. The table has about 67 rows across `table_rows*.go`, each row carrying a prior, plus scorers for temporal order, coverage and healthy siblings. Set cover then picks the minimal set of causes — `https://github.com/abahmed/kwatch/blob/main/docs/architecture.md`, `https://github.com/abahmed/kwatch/blob/main/internal/rootcause/explain/`

### Inferences
- The best-supported mechanism is that structure cuts the search space and fixes direction: Causely's −78% tool calls, GALA's "limit exploration", Meta's retriever, and Traversal's upstream/downstream test. That matches OpenChoreo's documented failure, the victim-vs-origin confusion.
- "Free to Look" warns against turning the graph into a forced pipeline (for example "always call expand_topology, then X"). Expose graph tools as optional evidence sources and leave the model free to choose its calls.
- The trajectory study's defense uses propagation paths as a causal reference, which supports the planned "RCA output cites graph node IDs and ontology failure modes". A checker can verify that the cited origin→victim path exists in the graph at alert time.
- For the evaluation, measure path correctness (origin, propagation chain) and not only the top-1 component. Use OpenChoreo's own scenario suite (AGE-12, runs 1–10) as the benchmark, since public numbers do not transfer.

### Gaps
- No independent, controlled ablation (same agent, same model, with vs without a dependency graph) was found. GALA+'s full paper may contain one, but only the abstract was read.
- The full text of "Free to Look" was not read, so it is unknown whether its baselines had topology tools.
- No primary Dynatrace, Datadog Bits AI, Uber, Alibaba or Huawei writeup with measured graph-attributable gains was retrieved within the search budget.
- Microsoft's FSE 2024 "Exploring LLM-based agents for RCA" (ReAct over Microsoft incidents) was not retrieved.

---

## 2. Temporal / bitemporal knowledge graphs and "what was the wiring at alert time"

### Takeaway
Use **valid-time intervals on nodes and edges**, plus a recorded-at (transaction) time, and answer "as of T" by interval containment. Graphiti/Zep is the best-known LLM-memory design built this way: old edges are invalidated with a timestamp instead of being overwritten. For OpenChoreo the facts are structured and come from CRDs, so the temporal graph should be **derived deterministically from a Kubernetes watch-based change journal**, not extracted by an LLM as Graphiti does.

### Cited Findings
- **Zep/Graphiti (arXiv 2501.13956, Jan 2025):** keeps two timelines, T (when events occurred) and T′ (when Zep ingested them). Conflicting edges are invalidated with timestamps rather than deleted. Reported results: Deep Memory Retrieval 94.8% vs 93.4% for MemGPT, and on LongMemEval up to 18.5% higher accuracy with 90% lower response latency than baseline implementations. Note this is the vendor's own paper — [arXiv 2501.13956](https://arxiv.org/html/2501.13956)
- **Graphiti edge fields:** `EntityEdge` carries `valid_at` and `invalid_at` (for example valid_at 2011-01-03, invalid_at 2017-01-03 in the package example). A secondary summary adds `created_at` as ingestion time, with `invalid_at` null while the fact still holds — [graphiti-core on PyPI](https://pypi.org/project/graphiti-core/0.8.0); [secondary summary](https://zby.github.io/commonplace/sources/graphiti-temporal-knowledge-graph)
- **Sloop (Salesforce, OSS):** records histories of Kubernetes events and resource state changes from watches, with a timeline filtered by time range, namespace, kind and name. Installs with Helm or Docker. Its maintenance status was not confirmed — [GitHub salesforce/sloop forks](https://github.com/Unity-Technologies/sloop); [Civo writeup](https://www.civo.com/learn/sloop-a-tool-to-visualize-history-of-kubernetes-resources)
- **Kubernetes History Inspector (Google, 2025):** rebuilds a resource timeline and manifest diffs from Kubernetes *audit logs* in Cloud Logging — [InfoQ 2025-03](https://www.infoq.com/news/2025/03/kubernetes-history-inspector); [Google Cloud blog](https://cloud.google.com/blog/products/containers-kubernetes/kubernetes-history-inspector-visualizes-cluster-logs)
- **kwatch Change model:** a change is a recorded spec edit with actor (tool or GitOps app), revision and time. "Status churn is not a change": the Deployment schema diffs versions and records a change only when, for example, `spec.template` changes — `https://github.com/abahmed/kwatch/blob/main/docs/architecture.md`
- **kwatch Unknown state:** an object kwatch cannot observe is `unknown`. Unknown never causes a blame and never lets an incident resolve — same file.

### Inferences
- **The OpenChoreo model is already partly event-sourced.** ComponentRelease is an immutable snapshot, so "what config ran at T" reduces to "which ComponentRelease was bound by the ReleaseBinding for (Component, Environment) at T". That needs history only for ReleaseBinding.spec (the release ref), Environment, ReleaseLine and live resource connections, plus condition transitions (`lastTransitionTime` already gives the valid-time start for status facts).
- **Proposed Postgres shape:**
  - `object_version(uid, kind, ns, name, generation, resource_version, spec jsonb, spec_hash, valid tstzrange, recorded_at, actor)`.
  - `edge(src_uid, dst_uid, rel_type, attrs jsonb, valid tstzrange, recorded_at, source_rv)`.
  - "As of T" means `valid @> T`, using a GiST index on `valid`.
  - `valid` comes from the event (controller-observed time). `recorded_at` is transaction time. Keep both, as Zep does, because watch delivery can lag.
- **Watch gaps:** relists after a dropped watch, controller downtime and compaction hide intermediate versions. Record journal-coverage intervals, and have `as_of` return `unknown` (kwatch-style) when T falls in a gap or before the journal started, instead of silently returning the nearest version.
- **The "the platform keeps no history" rule changes** to: "history exists from journal start, minus gaps, and the tool tells you when it is unknown."
- Graphiti's LLM-based entity and edge extraction suits free text such as incident notes and human verdicts, not CRDs. Keep CRD-derived facts deterministic. If incident narratives are wanted, use an LLM extractor only for the incident-memory subgraph.

### Gaps
- No published design was found that specifically event-sources Kubernetes CRD changes into a bitemporal graph for LLM RCA. Sloop and KHI are timeline UIs, not graph stores.
- Graphiti field names were confirmed only from the package example and a secondary summary, not its source code.

---

## 3. Ontology design: existing vocabularies and closed sets

### Takeaway
Do not adopt a heavyweight ontology (OWL, ITIL CMDB). Build a small closed vocabulary modelled on three precedents:
- kwatch: typed links, failure modes, change kinds, and a propagation table as data.
- ongrid: every relation type tagged with a closed semantics set and a `propagates_failure` flag.
- Backstage: relation names, which OpenChoreo's portal already speaks.

### Cited Findings
- **Backstage well-known relations:**
  - `ownedBy`/`ownerOf`.
  - `providesApi`/`apiProvidedBy` and `consumesApi`/`apiConsumedBy` (Component to API).
  - `dependsOn`/`dependencyOf` (Component to Component or Resource).
  - `partOf`/`hasPart`.
  - `parentOf`/`childOf`, `memberOf`/`hasMember`.

  — [Backstage docs](https://backstage.io/docs/features/software-catalog/well-known-relations)
- **kwatch core concepts:** Object (identity = group, kind, namespace, name, including virtual objects such as a registry or DNS), Link (typed, directed, "links say how failure can travel"), Health (healthy, degraded, failing or unknown, plus a mode such as `CrashLoop` or `MemoryPressure`, plus a since-time), and Change — `https://github.com/abahmed/kwatch/blob/main/docs/architecture.md`
- **kwatch link types:** runs-on, owns, uses, mounts, pulls, manages, admits, served-by, contains, resolves-via, schedules, restricts, backs, routes-to, deploys, blocks, injects, preempted-by, and a few others — `https://github.com/abahmed/kwatch/blob/main/internal/rootcause/explain/table.go`
- **kwatch propagation row:** `{Name, Cause: {Kind, Modes}, Link, Effect: {Kind, Modes, Signal}, Prior}`, for example `certificate-expired`: Secret CertExpired → uses → Pod failing with a TLS error signal, prior 0.8. Generic rows use priors 0.5–0.7 so specific rows win. CI gates fail for a mode no detector can emit (`TestTableModesAreKnown`), for a row without a fixture, or for a row without plain-English wording — `https://github.com/abahmed/kwatch/blob/main/docs/contributing-propagation-rule.md`
- **ongrid:** relation types carry `Direction` (including bidirectional), `PropagatesFailure`, and a `SemanticsTag` from a closed set: hard_dep, runtime_dep, aggregation, redundancy, observation, traffic, annotation. "Adding a new bucket should go through an ADR." The `expand_topology` tool walks only propagating edges by default, and its direction parameter is downstream (blast radius) or upstream (possible causes) — `https://github.com/ongridio/ongrid/blob/main/internal/manager/model/topology/model.go`, `.../aiops/tools/expand_topology.go`
- **ongrid ROADMAP A.4:** "topology graph today is undirected — can't always tell upstream from downstream", with the plan to add direction plus per-metric baselines and feed both into the RCA prompt — `https://github.com/ongridio/ongrid/blob/main/ROADMAP.md`

### Inferences
- **Node kinds (closed set):**
  - Platform: Namespace, Project, Component, Endpoint, ManagedResource, Trait, ComponentRelease, ReleaseBinding, Environment, ReleaseLine.
  - Rendered: Deployment, Service, Pod; Node only if the observer exposes it.
  - Memory: Incident, Hypothesis/RootCause, Change, Verdict.
- **Relation types, each with `direction` and `propagates_failure`:**
  - Propagating:
    - `ReleaseBinding -binds-> ComponentRelease` (a bad release propagates).
    - `ReleaseBinding -renders-> Deployment/Service`.
    - `Component -consumes-> Endpoint` (failure flows provider → consumer, and the tool must state this inversion explicitly).
    - `Component -uses-> ManagedResource`.
  - Non-propagating: `contains` (Namespace/Project/Component), `snapshot-of`, `deployed-to` Environment, `on-line` ReleaseLine, `has-trait`.
  - Trait propagation depends on the trait, so carry it per trait type.
- **Failure modes:** a closed enum per kind, seeded from Kubernetes reasons (CrashLoop, ImagePull, OOMKilled, NotReady, ProbeFailing) and OpenChoreo conditions (pendingConnections → `DependencyUnresolved`, binding not Ready → `ReleaseNotReady`), plus pseudo-mode `Changed`, as in kwatch.
- **Change kinds:** image, env, endpoint, dependency-added/removed, trait, binding-release-switched, resource-config, scale. Diff the specs and derive the kind; never ask the LLM to label it.
- **Fix kinds:** rollback-release, revert-env, restore-dependency, scale, resource-fix, external.
- **Map names to Backstage** (`dependsOn`, `providesApi`/`consumesApi`, `partOf`) where they coincide, so the portal and the agent share vocabulary.
- **A propagation table as data** (cause kind + mode → relation → effect kind + mode, with a prior) gives the agent a `explain_paths(victim, t)` tool. Like kwatch, it needs a CI gate so modes stay in sync with what detectors and conditions can actually emit.

### Gaps
- OpenTelemetry semantic conventions (k8s.*, service.* resource attributes) and ITIL/CMDB CI-relationship vocabularies were not retrieved within budget. They matter mainly for identity keys (`k8s.deployment.name`, `service.name`) that join graph nodes to telemetry.
- No public, standard fault-mode taxonomy for cloud-native RCA was found. kwatch's mode table is the most concrete precedent seen.

---

## 4. Storage choice at a few thousand to tens of thousands of nodes

### Takeaway
At this scale, with Postgres already deployed (the observer requires `ALERT_STORE_DSN` with PostgreSQL), use **plain Postgres tables with `tstzrange` validity and recursive CTEs** behind fixed tools. Apache AGE is viable but adds an extension to install and upgrade. Neo4j or Memgraph add a stateful service to every self-hosted install. Kuzu is archived. Python networkx is fine as a per-query, in-process cache built from Postgres.

### Cited Findings
- **Kuzu:** the GitHub repo was archived on 2025-10-10, with v0.11.3 as the final release after Apple agreed to acquire Kùzu Inc. Community forks exist (LadybugDB, Bighorn, RyuGraph) — [BigGo News](https://biggo.com/news/202510130126_KuzuDB-embedded-graph-database-archived); [note](https://www.athanassios.gr/Notes/20251021123434.note). ArcadeDB's migration post is a vendor source — [ArcadeDB](https://arcadedb.com/blog/from-kuzudb-to-arcadedb-migration-guide/)
- **Apache AGE:**
  - Top-level Apache project since 2022-05.
  - v1.6.0 released 2025-09-22 for PG17/PG16, adding a NetworkX addition to the Python driver.
  - v1.7.0 is dated 2026-01-21 for PG18 (row-level security, index on id columns).
  - Packaged in Debian as `postgresql-17-age`.

  — [AGE release notes](https://age.apache.org/release-notes); [ASF board minutes](https://whimsy1-ec2-va.apache.org/board/minutes/AGE.html); [Debian package](https://packages.debian.org/ja/sid/postgresql-17-age)
- **Neo4j:** an agent using only an MCP Cypher interface scored 0.71 (LLM-judged) on about 200 questions, averaging 3.6 tool calls, and degraded with complexity and noisy input — [Neo4j blog](https://neo4j.com/blog/developer/evaluating-graph-retrieval-in-mcp-agentic-systems/)

### Inferences
- At around 10⁴ nodes and around 10⁵ edge versions, a recursive CTE bounded by depth (3–4) and filtered by `valid @> T` and `propagates_failure` will be milliseconds on Postgres. No graph engine is needed. Graph query languages pay off for ad-hoc pattern queries, which the tool design (Q5) deliberately avoids.
- **Operational burden:**
  - Plain Postgres needs no new component.
  - AGE needs a custom Postgres image or extension packaging in every Helm install, and it couples Postgres upgrades to AGE release timing (AGE has trailed PG majors: PG17 support arrived 2025-09).
  - Neo4j Community has no clustering and its own backup story. Memgraph keeps data in memory.
  - Each graph engine is one more stateful set for self-hosters.
- Keep the schema close to the proposed tables, so moving to AGE later stays possible: AGE stores graphs in Postgres schemas.

### Gaps
- No benchmark of recursive CTE vs AGE vs Neo4j at this exact scale was retrieved, so the latency claims are engineering judgement.
- Memgraph's licensing and operations were not researched.
- Whether OpenChoreo's bundled Postgres permits extensions such as AGE or btree_gist was not checked.

---

## 5. Tool interface design for an LLM over the graph

### Takeaway
Give the agent a small set of **fixed, typed tools** that return compact, ID-bearing records with explicit time and direction semantics. Do not let it write Cypher or SQL against the graph. The evidence: LLM-written graph queries are error-prone (about 60% execution accuracy for the best model in single shot), and agents work best when the tools are free to call but not forced into a sequence.

### Cited Findings
- **CypherBench:** gpt-4o reached 60.18% execution accuracy on more than 10,000 text-to-Cypher instances over full-scale KGs, and no model under 10B parameters passed 20% — [arXiv 2412.18702](https://arxiv.org/html/2412.18702v2)
- **Neo4j on naive Text2Cypher:** "accuracy can be lacking" because of language nuance and schema-specific detail. Their fix added retries and an evaluation step — [Neo4j/LlamaIndex blog](https://neo4j.com/blog/developer/knowledge-graph-agents-llamaindex/)
- **ongrid `expand_topology`:**
  - Parameters: depth (default 2), `only_propagating` (default true), direction (downstream, upstream or both).
  - Each hop returns `propagates_failure`.
  - On an empty result it returns a note suggesting `only_propagating=false` rather than an error.

  — `https://github.com/ongridio/ongrid/blob/main/internal/manager/biz/aiops/tools/expand_topology.go`
- **Simple harnesses beat prescribed procedures:** 65–77% vs 16–53% PR@1 — [arXiv 2610.35767](https://arxiv.org/abs/2610.35767)
- **Failed RCA trajectories** drift to unrelated services and repeat shallow queries — [arXiv 2608.21310](https://arxiv.org/abs/2608.21310)

### Inferences
- **Proposed tool set** (all take `at`, defaulting to alert time):
  - `get_entity(id, at)`: spec summary, release, conditions with `lastTransitionTime`.
  - `neighbors(id, at, direction=upstream|downstream, propagating_only=true, depth≤3)`: edges with rel_type, `propagates`, and valid-from.
  - `changes(ids|scope, from, to)`: typed change kinds with a diff summary and actor.
  - `explain_paths(victim_id, at)`: candidate origins via the propagation table, with priors and the path.
  - `release_at(component, env, at)`.
  - `similar_incidents(component|mode)`.
  - `journal_coverage(at)`: whether history is known at that time.
- **Direction semantics belong in the tool output**, not the prompt. Example: `consumes` edges are rendered as "failure flows FROM provider TO consumer". This removes a prose rule the model currently has to apply itself.
- **Compact serialization:**
  - One line per node: `id | kind | name | health/mode | since`.
  - One line per edge: `src -rel[prop]-> dst (valid_from)`.
  - Stable IDs the RCA must cite, such as `cmp:proj/payments@rel-42`.
  - Cap results and report truncation explicitly, as ongrid's note field does.
- A `verify_rca(origin_id, victim_id, path, at)` check, run after the answer, can reject a cited path that does not exist at alert time. This aims directly at the "unsupported reasoning" failure family from the trajectory study.

### Gaps
- No head-to-head study of fixed graph tools versus free-form Cypher inside an RCA agent was found.
- Graph-serialization format studies (for example "Talk like a Graph", ICLR 2024) were not retrieved, so the token/accuracy tradeoff of edge-list vs adjacency vs prose encodings is unsourced here.

---

## 6. Generating the graph from CRDs and controllers; drift risk

### Takeaway
Derive every structural node and edge from CRD watches: Component/Workload dependencies, ReleaseBinding `resolvedConnections`/`pendingConnections`, rendered resources found through owner references and labels. Append versions to a change journal. Do not hand-maintain anything except the ontology, propagation table and failure-mode enum, which are code with CI gates. Drift then comes from watch gaps, undeclared runtime calls and table rot, not from stale documentation.

### Cited Findings
- **kwatch:**
  - Builds its model from Kubernetes API informers plus kubelet stats, probes and logs.
  - A single loop applies observations in order.
  - Schemas diff object versions to emit Changes and skip status churn.
  - CI gates keep the propagation table consistent with detector modes, fixtures and wording.

  — `https://github.com/abahmed/kwatch/blob/main/docs/architecture.md`, `.../contributing-propagation-rule.md`
- **Trace-built service maps** (Dynatrace, Instana, Watchdog) depend on tracing coverage and miss uninstrumented calls (secondary source) — [secondary article](https://aitheresa.ai/blog/ai-root-cause-analysis/)
- **Causely** auto-generates its environment knowledge graph through discovery rather than by hand [vendor] — [arXiv 2605.18327](https://arxiv.org/pdf/2605.18327)

### Inferences
- OpenChoreo's declared dependencies (Workload → Endpoint/Resource) are an advantage over trace-derived maps: edges exist before traffic does. Their weakness is undeclared calls, for example a hard-coded URL in env.
- Optionally reconcile against observer traces, and add an `observed_calls` edge (non-propagating, or propagating at a lower prior) to flag "declared vs observed" mismatches. ongrid's `observation` tag serves this purpose.
- **Where to hook in:**
  - Preferred: inside the OpenChoreo controller manager, where the cache already exists.
  - Alternative: a small watcher in the observer that writes to the alert-store Postgres.
  - Use `resourceVersion` and `generation` for idempotency, and key nodes on UID so that recreate events (same name, new UID) do not merge histories.
- **Drift controls:**
  - A periodic full relist reconciles the graph and logs any edge it had to fix (a drift metric).
  - `journal_coverage` exposes gaps.
  - CI tests assert that every CRD field defining a dependency maps to a relation type.

### Gaps
- No published measurement of drift rates for watch-derived topology graphs was found.

---

## 7. Keeping epistemic rules and realistic prompt shrinkage

### Takeaway
The domain-model prose (entity definitions, wiring, "status is runtime truth") can move almost entirely into tool schemas, tool outputs and the ontology. Epistemic and reasoning rules cannot, and they should stay as a short, stable section of the prompt. Realistically the prompt shrinks by about half rather than to near zero, and part of the moved text reappears as tool descriptions. Per the team's stated goal, the payoff should be judged on RCA correctness, not tokens.

### Cited Findings
- **Removing a fixed procedure** improved accuracy in independent RCA comparisons: 65–77% for simple harnesses vs 16–53% for hand-crafted agents — [arXiv 2610.35767](https://arxiv.org/abs/2610.35767)
- **Causely reports −60% tokens and −78% tool calls** with a structured layer. These are agent-runtime savings, not prompt-size savings [vendor][small-N] — [arXiv 2605.18327](https://arxiv.org/abs/2605.18327)
- **Meta withholds low-confidence answers** and requires explainable, reproducible output — an epistemic policy that lives outside any graph — [Meta Engineering](https://engineering.fb.com/2024/06/24/data-infrastructure/leveraging-ai-for-efficient-incident-response/)
- **kwatch encodes "unknown never blames"** as a rule in the engine, not in prose — `https://github.com/abahmed/kwatch/blob/main/docs/architecture.md`

### Inferences
- **Moves out of the prompt, into the ontology and tools:**
  - The Namespace → Project → Component hierarchy.
  - Workload fields.
  - ReleaseBinding/ComponentRelease/ReleaseLine semantics.
  - How components render to Deployments and pods.
  - Dependency direction.
  - "Control-plane tools return current state only", which becomes the `at` parameter.
  - "No history", which becomes `journal_coverage`.
- **Stays in the prompt as epistemic rules:**
  - Distinguish victim from origin, and blame the most upstream propagating failure with supporting time order.
  - Correlation is not cause, so require temporal precedence plus a path.
  - Unknown or gap means do not conclude.
  - Prefer a recent Change on the path.
  - Healthy siblings argue against a shared cause.
  - Cite node IDs, failure modes and evidence for each claim.
  - Abstain or give lower confidence when there is no path.
  - Treat past-incident memory as a hint, re-verified against current and as-of state. AGE-12 already showed a memory Hint being dismissed on current state.
- **Some rules can become checks instead of prose:** the cited path exists, the origin's change precedes the victim's first failure, and the mode belongs to the enum. `verify_rca` turns them from instructions into enforcement.
- **Rough size estimate (unsourced engineering judgement):**
  - Of about 3,150 words, perhaps 55–65% is domain model and tool-usage prose that can move.
  - About 150–300 words of tool descriptions come back.
  - The end state is around 1,200–1,700 words of epistemic rules, output contract and examples.
  - Measure on the scenario suite before and after rather than trusting this estimate.

### Gaps
- No published study was found that measures prompt-size reduction from moving domain knowledge into KG tools for an ops agent.
- The current prompt's split between domain prose and reasoning rules was not measured here.
