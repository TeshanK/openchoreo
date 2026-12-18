# Incident memory for alert-triggered, unattended LLM RCA agents (design, evidence, failure modes)

Scope note: research done 2026-12-18. "Vendor" marks claims from a vendor's own docs or marketing (not independently measured). Local reference repos (kwatch, ongrid, opensre) are cited by file path. They are design references, not evidence of effectiveness.

## Q1. Published systems that use historical incidents for RCA: what they store, how they retrieve, measured gains

### Takeaway
The strongest published evidence comes from Microsoft. Retrieving similar past incidents as in-context examples is the main source of accuracy in RCACopilot (0.766 Micro-F1, against 0.026 for GPT-4 with no history) and gives a large gain over zero-shot GPT-4. In both papers the stored unit is a human-labelled root-cause category or root-cause text, not an agent's unverified output. Production vendors (Datadog, PagerDuty, incident.io, Komodor, Cleric) all ship incident memory now. None publishes a with-versus-without-memory accuracy number, and PagerDuty says outright that it does not yet know whether memory helps.

### Cited Findings
**Microsoft RCACopilot (EuroSys 2024, arXiv 2305.15778, first posted May 2023)**
- Stored unit: each historical incident carries diagnostic info collected by per-alert-type "handlers" (logs, stack traces, metrics), an LLM summary of about 120–140 words, and a root-cause **category label manually assigned by experienced on-call engineers (OCEs)**. Dataset: 653 incidents from one year of the Transport (email) service, split 75/25 train/test. — [RCACopilot paper (ar5iv)](https://ar5iv.labs.arxiv.org/html/2305.15778)
- Retrieval uses a FastText embedding trained on the company's own incidents (not a pretrained LLM embedding) with L2 distance. Similarity = 1/(1+dist) × e^(−α·|T(a)−T(b)|), with α=0.3 (temporal decay), and the top K=5 neighbours are **chosen from different categories** to keep the demonstrations diverse. — [RCACopilot](https://ar5iv.labs.arxiv.org/html/2305.15778)
- Prompt: chain-of-thought asking the model to pick the past incident with the same root cause and explain why. Option A is always **"Unseen incident"**, and the model may also propose a new category label. — [RCACopilot](https://ar5iv.labs.arxiv.org/html/2305.15778)
- Results (Micro-F1/Macro-F1): RCACopilot (GPT-4) 0.766/0.533 and (GPT-3.5) 0.761/0.505. GPT-4 with no retrieved history scored 0.026/0.004, GPT-4 with embedding retrieval (GPT-4 Embed.) 0.257/0.122, fine-tuned GPT 0.103/0.144 and XGBoost 0.022/0.009. Summarised diagnostic info beat raw info (0.766 vs 0.689 Micro-F1). Adding more alert info or action output **did not help**, which the authors attribute to excess information. — [RCACopilot](https://ar5iv.labs.arxiv.org/html/2305.15778)
- Motivating statistics: 93.80% of recurring incidents recur within 20 days, and **24.96% (163/653) had new root causes never seen before**. No accuracy is reported separately for these novel incidents, and the effect of stale neighbours is not evaluated. — [RCACopilot](https://ar5iv.labs.arxiv.org/html/2305.15778); [arXiv PDF](https://arxiv.org/pdf/2305.15778)
- Deployment: the diagnostic-collection part has been used by over 30 teams for over four years. Root-cause prediction is rolled out in Transport, with feedback collected through the incident notification email. The authors report "most OCEs expressed satisfaction" but give no numbers. — [RCACopilot](https://ar5iv.labs.arxiv.org/html/2305.15778)

**Microsoft, in-context learning with GPT-4 (FSE 2024 Industry, arXiv 2401.13810)**
- Retrieves relevant historical incidents as in-context examples instead of fine-tuning. Evaluated on 101,308 incidents from over 1,000 services. Beats fine-tuned GPT-3 by an average of 24.8% across six metrics and zero-shot by **49.7%**. In a human evaluation by incident owners: +43.5% correctness and +8.7% readability over the fine-tuned model. — [Microsoft Research page](https://www.microsoft.com/en-us/research/?p=1026390); [arXiv 2401.13810](https://arxiv.org/abs/2401.13810v1)
- The follow-up eARCO (2025) keeps dynamic retrieval of similar historical incidents and adds prompt optimisation, plus fine-tuning smaller models on 180K historical incidents. — [eARCO arXiv 2504.11505](https://arxiv.org/html/2504.11505v1)

**Meta, AI-assisted root-causing (engineering blog, 2024-06-24)**
- Retrieves *code changes*, not past incidents. A heuristic retriever (ownership, runtime code graph) cuts thousands of changes down to a few hundred, then a fine-tuned Llama 2 7B ranks them ("ranking through election", 20 per prompt, down to the top 5). Historical investigations (about 5,000 examples, each with the known root cause) are used as **training data, not runtime memory**. Backtest: 42% of investigations had the root cause in the top 5 at creation time. Stated risk: wrong suggestions mislead engineers. Mitigations: explainability so responders can reproduce the result, and **confidence thresholds that withhold low-confidence answers, trading reach for precision**. — [Meta engineering blog](https://engineering.fb.com/2024/06/24/data-infrastructure/leveraging-ai-for-efficient-incident-response/)

**AMER-RCL, Peking University/Alibaba (ICSE-SEIP 2026, arXiv 2601.02732)**
- Memory key = canonicalised causal-graph hash (exact key) plus a Graph2Vec embedding (fuzzy key). Value = the full causal graph, metadata and the reasoning transcript. Three-tier reuse: above τ_skip the stored reasoning is reused outright; on partial match, reasoning resumes from the "divergence nodes"; below that, it starts from scratch. Ablation gain from memory: about +2.6 MRR points on average (e.g. 73.89 vs 71.13). The paper **verifies nothing before writing** and does not discuss wrong memories, error propagation, staleness or novel incidents. — [AMER-RCL](https://arxiv.org/html/2601.02732v1)

**Vendors (all vendor-stated, no published memory ablations)**
- Datadog Bits AI SRE: "automatically stores the root cause and learnings from past investigations, then retrieves them the next time the **same monitor** alerts" (exact-key scope = monitor). Feedback memories: every piece of positive feedback creates one, and negative feedback creates one only if it carries details (the actual root cause, services, telemetry links). Memories can be viewed and deleted in settings. No editing, retention or staleness handling is documented. — [Datadog docs: Help Bits learn](https://docs.datadoghq.com/bits_ai/bits_ai_sre/help_bits_learn)
- Datadog investigation loop: gathers context, including past investigations of the same monitor, then tests hypotheses. Each hypothesis ends **validated, invalidated or inconclusive**. — [Datadog docs/blog via search](https://www.datadoghq.com/blog/bits-ai-sre/)
- Datadog engineering blog (2026-01-12): evaluated on a benchmark of real incidents labelled by hundreds of internal teams, replayed from archived telemetry and scored by an LLM judge aligned with human judgements. Failure modes described: in a Kafka case, 12 tool calls surfaced the one correct signal, but suspicious upstream errors pulled the summary to the wrong root cause; an OOM case got a "superficially correct" answer without the deeper cause. **No memory discussion and no accuracy numbers.** — [Datadog: How we built Bits AI SRE](https://www.datadoghq.com/blog/building-bits-ai-sre/)
- PagerDuty SRE agent (engineering blog, 2025-12-05): memory isolated **per tenant and per service** in three layers: service-scoped observations (stable facts), incident-scoped recollections ("actions, referenced artifacts, and outcomes, not transcripts", including failed steps and why they failed), and **human-promoted playbooks** ("When a human says a pattern is definitive, we promote that recollection to a playbook"). On promotion the alert is normalised into a signature: "drop volatility, keep discriminators" (strip timestamps and UUIDs). Retrieval matches on shape, error stems and referenced artifacts. Retrieved items carry literal quotes so they can be verified. On impact: "We think it does [help], but we need more time and more services to know for sure." — [PagerDuty eng blog](https://www.pagerduty.com/eng/context-over-cleverness-building-pagerdutys-sre-agent/)
- incident.io: matches past incidents "not by keyword, but by what actually happened" (symptoms, systems, shape of failure), pulls each match's eventual root cause and resolution steps, and treats a resemblance as **"a pattern to test, not a conclusion"**. Conviction grows only as code, telemetry and the incident's own context corroborate the match. — [incident.io docs: past incidents](https://docs.incident.io/nexus/past-incidents)
- Komodor Klaudia Memory: after each investigation it extracts key facts (not transcripts), then distils episodes into durable environment knowledge automatically, with no human curation. Lookup is by **exact resource match and by similar situations on other resources**. Each memory used is surfaced in the session, and memory has an account-level on/off switch. — [Komodor help center: Organizational Context](https://help.komodor.com/hc/en-us/articles/36194643102354-Organizational-Context); [Komodor blog](https://komodor.com/blog/inside-klaudia-memory/) (the blog returned 403 to direct fetch, so details come via the search summary)
- Cleric: memory of past investigations and resolutions retrieved when similar alerts arrive, with feedback collected through Slack or ticketing after an investigation (LangChain case study, Dec 2024). Third-party summaries mention three memory types, including a knowledge graph of system state. In Dec 2025 Cleric marketed itself as "the first AI SRE agent that continuously learns from every incident" (vendor claim). — [LangChain blog: Cleric](https://blog.langchain.com/customers-cleric); [ZenML LLMOps DB summary](https://www.zenml.io/llmops-database/ai-powered-sre-agent-for-production-infrastructure-management); [BusinessWire Dec 2025](https://www.businesswire.com/news/home/20251209625361/en)

**Local references**
- kwatch: deterministic recurrence fingerprint = hash(root object, trigger class, failure mode), with 30-day occurrence history and a fix kind derived from observed changes. — `https://github.com/abahmed/kwatch/blob/main/internal/incident/recurrence.go`, `history.go`
- ongrid: similar-incident retrieval (A.5: `incident_resolutions` table + embedding store + `query_similar_incidents` tool + a resolve modal that "closes the seen-this-before loop") and calibration (A.6: "track per-incident confidence vs operator-marked correctness") are on the roadmap but **unbuilt**. — `https://github.com/ongridio/ongrid/blob/main/ROADMAP.md` lines 45–51

### Inferences
- The measured gains (RCACopilot, Microsoft ICL) come from retrieving **human-labelled** outcomes. No published result shows gains from retrieving an agent's own unverified past RCA reports, and the AMER-RCL gain from unverified reasoning reuse is small (about 2.6 points). For OpenChoreo, the `rca_reports` row alone is a weak memory value. The valuable value is the report joined with the observer's resolution: the `resolved` status plus resolver notes.
- The convergent production pattern is **exact-key first, fuzzy second**. That means Datadog's same monitor, PagerDuty's service plus normalised signature, Klaudia's exact resource match before similar situations, and kwatch's fingerprint. For OpenChoreo, natural exact keys are (alert rule id, Component, Environment), and possibly ReleaseBinding/ComponentRelease to detect "same release or different release". Embedding similarity is the fallback for cross-component patterns.
- RCACopilot's design choices are cheap and worth copying: temporal decay, category-diverse neighbours (which counter "all K neighbours say the same thing"), and an explicit "Unseen / none of these" option in the prompt.
- One in four incidents being novel (RCACopilot's 24.96%) means the memory path must not degrade novel-incident RCA. That is the main eval risk (see Q6).

### Gaps
- No published ablation separates exact-key from embedding retrieval for incident RCA. RCACopilot only compares its FastText retrieval with a GPT-4 embedding variant (0.257).
- No vendor (Datadog, PagerDuty, incident.io, Komodor, Cleric, Resolve AI, Traversal, Rootly) publishes memory-on vs memory-off accuracy. I did not find substantive public memory write-ups from Resolve AI, Traversal or Rootly.
- I did not retrieve the classic incident-linking and incident-similarity papers (e.g. FSE 2020 linked-incident work) or case-based reasoning in IT ops literature in this pass.

## Q2. Anchoring and confirmation bias when an LLM is shown a past diagnosis; mitigations

### Takeaway
No study I found directly measures an LLM RCA agent anchoring on a retrieved past diagnosis with the same symptom and a different cause. Adjacent evidence is strong, though. LLMs adopt wrong retrieved content over their own correct answer more than 60% of the time (ClashEval). Agents with memory copy retrieved experiences and propagate their errors (experience-following). Anchoring is one of the strongest negative predictors of RCA correctness in a 2026 trace study. Production systems mitigate by framing memory as a hypothesis to test and by recording validated or invalidated hypothesis outcomes.

### Cited Findings
- **ClashEval (NeurIPS 2024 Datasets & Benchmarks):** six top LLMs, GPT-4o among them, adopted incorrect retrieved content and **overrode their own correct prior knowledge over 60% of the time**. Models were less likely to adopt content the more unrealistic it was, and **more likely to adopt it the less confident they were initially** (measured by token probabilities). — [ClashEval arXiv 2404.10198](https://arxiv.org/html/2404.10198v2)
- **Experience-following (Xiong et al., arXiv 2505.16067, ACL 2026):** when a new task's input closely matches a stored record, the agent's output closely matches that record's output. Erroneous retrieved records "can influence the current task execution". When that execution is stored again, "the error may propagate to future tasks". The paper also names "misaligned experience replay", where records look similar but are poor demonstrations. — [arXiv 2505.16067](https://arxiv.org/html/2505.16067v1); [ACL Anthology](https://aclanthology.org/2026.acl-long.27/)
- **"Stalled, Biased, and Confused" (Univ. of Waterloo, arXiv 2601.22208, Jan 2026, FORGE '26):** a taxonomy of 16 reasoning failures from 19,200 cloud RCA traces (3,073 annotated, κ=0.92). RF-13 **Anchoring bias** is defined as "fixates prematurely on one hypothesis and neglects exploration of alternatives". Together with RF-09 (failure to update belief), RF-07 (arbitrary evidence selection) and RF-12, it is among the clearest negative predictors of correctness (risk difference below −0.15, relative risk below 0.55). ReAct traces averaged 5.1 reasoning failures each. Suggested mitigations: early hypothesis diversification, self-consistency and critique, evidence-sufficiency checks, temporal-ordering validators. The paper did **not** test historical hints. — [arXiv 2601.22208](https://arxiv.org/html/2601.22208)
- Datadog's Kafka failure case: one suspicious but irrelevant upstream signal pulled the summary to the wrong root cause. This is an example of salient context overriding the correct signal, without memory involved. — [Datadog blog](https://www.datadoghq.com/blog/building-bits-ai-sre/)
- PagerDuty saw "answers flipped when the same data arrived in a different order", i.e. order sensitivity. They switched to precomputed, fixed-order context. — [PagerDuty eng blog](https://www.pagerduty.com/eng/context-over-cleverness-building-pagerdutys-sre-agent/)
- Clinical analogues: bias prompts reduced LLM diagnostic accuracy by 10–26% across models (BiasMedQA, arXiv 2402.08113). In a comparison with 265 residents, salient distracting history cut ChatGPT-4 accuracy by 21% (residents 12%), while a look-alike prior case did **not** affect ChatGPT. That is mixed evidence on the "similar prior case" pattern specifically. — [arXiv 2402.08113](https://arxiv.org/html/2402.08113v3); [PMC11914423](https://pmc.ncbi.nlm.nih.gov/articles/PMC11914423) (abstract-level only, not read in full)
- Mitigation framings used in production: incident.io treats a past match as "a pattern to test, not a conclusion" ([docs](https://docs.incident.io/nexus/past-incidents)). Datadog ends each hypothesis validated, invalidated or inconclusive ([Datadog](https://www.datadoghq.com/blog/bits-ai-sre/)). The ongrid investigator prompt says past experience suggests verification but never replaces this incident's observations (local ref, per task brief).
- RCACopilot's prompt always offers "Unseen incident" as the first option, and its demonstrations are drawn from **different** categories. That is structural anti-anchoring: the model sees competing past causes rather than K copies of one. — [RCACopilot](https://ar5iv.labs.arxiv.org/html/2305.15778)
- PagerDuty recollections store **failed steps and why they failed**, i.e. refuted history. — [PagerDuty](https://www.pagerduty.com/eng/context-over-cleverness-building-pagerdutys-sre-agent/)

### Inferences
- Expect the worst case to be the OpenChoreo-relevant one: same alert and same Component, but a different cause after a new ComponentRelease. Experience-following predicts that high input similarity yields a copied output. ClashEval predicts the agent will defer to memory most when its own evidence is weak, which is exactly the unattended, sparse-telemetry case.
- Recommended mitigations, ranked by how directly the evidence supports them:
  1. Inject memory as **hypotheses with required verification queries**, not as conclusions. The RCA verdict must cite *this incident's* evidence. A past-incident citation alone cannot support a root cause, and this should be enforced in the `RCAReport` schema or validator (e.g. every root cause needs at least one current-run evidence item).
  2. Show **contrastive history**: past incidents on the same key with *different* confirmed causes, plus refuted hypotheses (RCACopilot diversity, PagerDuty failed steps).
  3. Always include a "none of these / novel" option, and attach staleness facts (release changed since then, resolved by which fix).
  4. Make retrieval order deterministic, since order sensitivity was observed by PagerDuty.
  5. Optionally run a first pass without memory and then a reconciliation pass with memory. This is a two-pass design inferred from ClashEval's confidence finding, not tested in RCA.
- An excluded-causes section already exists in `RCAReport` and maps directly onto storing refuted hypotheses.

### Gaps
- No controlled experiment exists, published or vendor, on RCA agents with a misleading past incident (same symptom, different cause). This is the key experiment to run internally (see Q6).
- I found no measurement of whether "hypothesis framing" prompts actually reduce adoption of wrong memory in agents. The evidence for that framing is design convention.

## Q3. Memory write policies: automatic vs human-confirmed, provenance, feedback loops, calibration

### Takeaway
The evidence favours **gated writes**. Selective addition with a quality check beat naive "store everything" by about 10 points absolute, and unverified writes propagate errors. Production systems split writes into tiers. Facts and episodes are written automatically, but carry less authority. Promotion to authoritative "playbook" or "known cause" status needs a human verdict or confirmed resolution. Model-verbalised confidence should not be trusted without calibration against verdicts.

### Cited Findings
- Selective addition (store only executions that pass a quality check) plus selective deletion gave an **average absolute gain of about 10%** over naive memory growth. The authors note that future task evaluations can act as free quality labels for stored memories. — [Xiong et al. arXiv 2505.16067](https://arxiv.org/html/2505.16067v1)
- PagerDuty: recollections are captured per incident. **Only a human's "this pattern is definitive" promotes a recollection to a playbook**, and playbooks are versioned with preconditions and guardrails. — [PagerDuty](https://www.pagerduty.com/eng/context-over-cleverness-building-pagerdutys-sre-agent/)
- Datadog: automatic memories are written with no user action. Positive feedback always creates a memory, and negative feedback only if it carries the corrected root cause and telemetry. The docs describe no review of automatic memories, so a wrong conclusion can be stored. — [Datadog docs](https://docs.datadoghq.com/bits_ai/bits_ai_sre/help_bits_learn)
- RCACopilot's retrieval corpus consists of **OCE-labelled** root-cause categories, collected through email feedback. — [RCACopilot](https://ar5iv.labs.arxiv.org/html/2305.15778)
- Meta withholds low-confidence answers, i.e. uses a confidence gate that favours precision. — [Meta blog](https://engineering.fb.com/2024/06/24/data-infrastructure/leveraging-ai-for-efficient-incident-response/)
- The opensre provenance check (local ref): each extracted memory's claimed provenance (`user|tool|assistant`) is checked against the transcript digest. A user claim needs a quote of the user's words, and a tool fact needs `verified: true` plus evidence actually present in the tool output. **"Nothing about infrastructure, repositories or incidents is kept on the assistant's word."** Demo and synthetic output is never saved. Secrets (AWS keys, GitHub/Slack tokens, JWTs, private keys) are redacted before ingestion, and memories are archived, not deleted. — `https://github.com/Tracer-Cloud/opensre/blob/main/core/agent_harness/session/memory_extraction.py` (lines 21–28), `core/domain/memory/safety.py`, `core/domain/memory/archive.py`
- LLM-verbalised confidence tends to be overconfident (Xiong et al., "Can LLMs Express Their Uncertainty?", ICLR 2024). — [arXiv 2306.13063](https://arxiv.org/abs/2306.13063)
- ongrid A.6 plans calibration as "track per-incident confidence vs operator-marked correctness; feed back into prompt / model selection" (unbuilt). — `https://github.com/ongridio/ongrid/blob/main/ROADMAP.md`

### Inferences
Suggested write tiers for OpenChoreo:

| Tier | Written when | Authority at retrieval |
|---|---|---|
| T0 occurrence | Automatically on every alert: fingerprint plus timestamp plus release ids (kwatch-style, deterministic, no LLM) | "This alert fired N times; the release changed or did not" |
| T1 agent hypothesis | Automatically from `rca_reports`, but only claims whose evidence items resolve to tool outputs (opensre-style check), labelled `unverified` | Hint only; re-verify |
| T2 resolved episode | When the observer marks the incident `resolved` and a resolver note exists; join the report, resolution timestamp, note and the observed fix (release rollback or new ComponentRelease) | Strong hint; still re-verify against current state |
| T3 confirmed known cause / playbook | Human verdict ("RCA correct" / corrected cause) via the chat agent or UI | Highest; still requires current evidence |

- A negative verdict should write a **refuted** record (cause X was wrong for fingerprint F), not just delete. This feeds the contrastive history from Q2.
- Calibration: store (predicted confidence, verdict) pairs per fingerprint class. Report reliability (e.g. ECE or Brier score) and adjust displayed confidence or memory weight. The "resolved but no verdict" state is ambiguous: auto-resolution is not confirmation of the RCA.
- The follow-up chat agent is a natural verdict channel. Its statements are user-provenance under the opensre rules, but they should be stored with author identity for authz and poisoning reasons (Q5).

### Gaps
- No published study compares auto-write vs human-confirmed incident memory for RCA accuracy directly. The 10-point figure comes from non-RCA agent tasks (e.g. AgentDriver, a driving agent).
- No public data on how often resolver notes are present or informative. Datadog requires detailed negative feedback for a reason, but no number is given.

## Q4. Agent memory frameworks: what transfers to an unattended, alert-triggered agent

### Takeaway
Transferable: typed memory (semantic, episodic, procedural), background ("not on the hot path") consolidation, temporal validity with invalidation instead of overwrite, explicit add/update/delete/no-op decisions, and recency/importance/relevance scoring. Not transferable without change: self-editing memory during a run (MemGPT-style), automatic "memory evolution" that rewrites old notes (A-MEM), and conversational-benchmark claims (LOCOMO). Those assume a user in the loop and conversational facts, not verifiable operational claims.

### Cited Findings
- **Generative Agents (Park et al., UIST 2023):** retrieval score = recency (exponential decay) + importance (LLM-rated) + relevance (embedding similarity). Periodic **reflection** synthesises higher-level insights from accumulated observations. — [arXiv 2304.03442](https://arxiv.org/abs/2304.03442)
- **MemGPT / Letta (2023):** OS-style virtual context. The agent moves data between main context and external recall/archival storage through its own function calls (self-editing memory). — [arXiv 2310.08560](https://arxiv.org/abs/2310.08560)
- **Mem0 (Apr 2025):** extraction plus an update phase in which an LLM decides ADD/UPDATE/DELETE/NOOP against existing memories (operation names from third-party descriptions). Claims (vendor-authored paper) a 26% relative LLM-as-judge improvement over OpenAI memory on LOCOMO, 91% lower p95 latency and more than 90% token savings versus full context. — [arXiv 2504.19413](https://arxiv.org/abs/2504.19413); [VentureBeat](https://venturebeat.com/ai/mem0s-scalable-memory-promises-more-reliable-ai-agents-that-remembers-context-across-lengthy-conversations)
- **Zep / Graphiti (Jan 2025):** a temporal knowledge graph with a bi-temporal model (event time vs ingestion time). Contradictions are handled by **edge invalidation** (marking old facts invalid with timestamps) rather than overwrite, which preserves history for point-in-time queries. The validity field names come from secondary sources. — [Zep arXiv 2501.13956](https://arxiv.org/html/2501.13956v1); [Graphiti GitHub](https://github.com/getzep/graphiti)
- **A-MEM (2025):** Zettelkasten-style notes with keywords, tags and links. Adding a note can trigger "memory evolution" that updates related existing notes. — [arXiv 2502.12110](https://arxiv.org/abs/2502.12110)
- **LangMem (LangChain):** semantic, episodic and procedural memory types. Memory can be formed "in the hot path" by the agent or in the background after the conversation. — [LangMem conceptual guide](https://langchain-ai.github.io/langmem/concepts/conceptual_guide/)
- Komodor distils episodic facts into durable environment knowledge automatically ([Komodor help](https://help.komodor.com/hc/en-us/articles/36194643102354-Organizational-Context)). PagerDuty separates stable service observations from incident recollections ([PagerDuty](https://www.pagerduty.com/eng/context-over-cleverness-building-pagerdutys-sre-agent/)). Both map onto the semantic/episodic split.

### Inferences
- **Transfers**
  - Episodic store = resolved incidents. Semantic store = durable service facts (e.g. "component X depends on Postgres Y"; "this env's alert threshold is noisy"). Procedural store = verified investigation queries. Datadog's "reuses effective queries" is procedural memory.
  - Background consolidation after resolution (LangMem background mode) fits OpenChoreo's flow well: write on the `resolved` event, not mid-run.
  - Zep-style validity intervals solve staleness: a semantic fact gets `valid_until` when a new ComponentRelease or ReleaseBinding contradicts it.
  - Mem0's NOOP/UPDATE discipline prevents duplicate memories from piling up for recurring alerts. Combine it with the kwatch fingerprint so deduplication is deterministic, not LLM-judged.
  - Generative Agents' recency decay agrees with RCACopilot's α-decay.
- **Does not transfer**
  - MemGPT-style self-editing during an unattended run: nobody reviews the writes, and experience-following plus MINJA (Q5) make this the riskiest path.
  - A-MEM evolution rewriting old episodes: it destroys provenance, and verdicts attach to specific report versions.
  - LOCOMO and other conversational recall scores say nothing about RCA correctness.
- In LangChain v1, a `create_agent` setup can expose memory as a read-only tool (e.g. `query_similar_incidents`, per ongrid A.5) or as prefetched context. Prefetch is deterministic (it avoids PagerDuty's order flipping) and guarantees memory is considered. A tool lets the agent decide when to consult memory but may skip it. This is a trade-off to evaluate, not a settled answer.

### Gaps
- No framework paper evaluates on operational or RCA tasks. All the transfer claims above are inferred.
- I did not verify LangGraph store namespace semantics in this pass (relevant for scoping).

## Q5. Retention, staleness, scoping/multi-tenancy, poisoning and safety

### Takeaway
Recency matters empirically: 93.8% of recurrences fall within 20 days (RCACopilot), which supports time decay and a short active window, as in kwatch's 30 days. Staleness is best handled with explicit validity (release or version ids, invalidation) rather than age alone. Scope must be strict: PagerDuty isolates per tenant and per service. Memory poisoning is a demonstrated attack. Injection through normal queries reached high success rates in research settings, so writes from untrusted text (log lines, alert annotations, chat) need provenance gating.

### Cited Findings
- 93.80% of recurring incidents recur within 20 days. Similarity uses e^(−0.3·Δdays) decay. — [RCACopilot](https://ar5iv.labs.arxiv.org/html/2305.15778)
- RCACopilot notes that troubleshooting guides (TSGs) go out of date and that handlers are versioned in a database, but it does not evaluate stale neighbours. — [RCACopilot](https://ar5iv.labs.arxiv.org/html/2305.15778)
- PagerDuty: "Each tenant's memory stays isolated for security and efficiency"; "Scope is strict: memory lives within your tenant and the specific service"; no cross-customer learning. — [PagerDuty](https://www.pagerduty.com/eng/context-over-cleverness-building-pagerdutys-sre-agent/)
- Datadog scopes automatic memory to the same monitor, and Klaudia scopes first to the exact resource. — [Datadog](https://docs.datadoghq.com/bits_ai/bits_ai_sre/help_bits_learn); [Komodor](https://help.komodor.com/hc/en-us/articles/36194643102354-Organizational-Context)
- Zep/Graphiti invalidate facts with timestamps rather than deleting them. — [Zep](https://arxiv.org/html/2501.13956v1)
- **MINJA (NeurIPS 2025 / ICLR 2026 listings, arXiv 2503.03704):** an attacker who can only send queries gets malicious records into memory (98.2% injection success) and triggers malicious reasoning in later victim queries (76.8% attack success). It works because the agent's own outputs are stored as memory. A 2026 follow-up argues the original results come from idealised settings and re-tests under realistic conditions. — [MINJA](https://arxiv.org/html/2503.03704v5); [follow-up arXiv 2601.05504](https://arxiv.org/pdf/2601.05504)
- AgentPoison (NeurIPS 2024): poisoning agent memory or knowledge bases with optimised triggers, reporting high attack success with a very low poison rate and little effect on benign performance. — [arXiv 2407.12784](https://arxiv.org/abs/2407.12784)
- PoisonedRAG (USENIX Security 2025): a few injected texts per target question are enough to steer RAG answers, even in a knowledge base of millions of texts. — [arXiv 2402.07867](https://arxiv.org/abs/2402.07867)
- opensre's controls (local ref): redact secrets before storing, never store infrastructure or incident claims on the assistant's word, archive instead of delete, keep archived items out of recall. — `https://github.com/Tracer-Cloud/opensre/blob/main/core/domain/memory/safety.py`, `archive.py`, `memory_extraction.py`

### Inferences
- **Scoping for OpenChoreo:** key every memory by (namespace/org, project, component, environment) and filter retrieval with the *alert's* scope plus the reading user's authz for the chat agent. Cross-project or cross-namespace retrieval should be off by default. A permitted generalisation would be a de-identified semantic pattern (e.g. "OOMKilled after memory-limit change"), never another tenant's logs or notes.
- **Staleness:** store the ComponentRelease, ReleaseBinding and Environment generation with each episode. At retrieval, compute and show "release changed since then: yes/no" and "fix applied: rollback / new release / config change". kwatch's derived fix kind is the deterministic precedent. Treat a memory whose fix was a release change as weaker once that release is superseded. Use age decay in the spirit of RCACopilot (around 20–30 days active) for ranking, and archive rather than delete.
- **Poisoning surface in OpenChoreo:** log lines and alert annotations are attacker-influenceable by application developers, and so are resolver notes and chat messages. Store only structured claims tied to tool evidence. Keep the author identity on human verdicts. Never let text from logs become a T2/T3 memory. Pass memory to the LLM delimited as data.
- Right-to-delete and retention: a per-scope purge is needed for the `incident_entries` and `rca_reports` joins.

### Gaps
- No published measurement of how fast RCA memories become harmful after a deploy (release-staleness half-life).
- No public vendor detail on retention periods (Datadog and Komodor docs are silent).

## Q6. How to evaluate incident memory (recurring vs novel)

### Takeaway
No public benchmark targets RCA *memory*. Existing RCA benchmarks (OpenRCA, RCAEval, ITBench, AIOpsLab, Cloud-OpsBench) evaluate single incidents. The memory-agent literature evaluates sequential task streams in which wrong memories propagate. A sound internal design replays sequences of incidents and splits results into recurring-same-cause, recurring-symptom-different-cause (the adversarial anchoring case) and novel, measured memory-on vs memory-off.

### Cited Findings
- RCACopilot's evaluation is a chronological train/test split over one year of real incidents. One in four test incidents had a new root cause. — [RCACopilot](https://ar5iv.labs.arxiv.org/html/2305.15778)
- Meta backtests on historical investigations "at creation time", using only information available then, which avoids hindsight leakage. — [Meta blog](https://engineering.fb.com/2024/06/24/data-infrastructure/leveraging-ai-for-efficient-incident-response/)
- Datadog builds a benchmark of real, human-labelled incidents replayed from archived telemetry, scored by an LLM judge aligned with human pass/fail. — [Datadog blog](https://www.datadoghq.com/blog/building-bits-ai-sre/)
- PagerDuty uses LLM judges plus human sampling, prefers deterministic settings, and calls end-to-end testing with real incidents "a pain point". — [PagerDuty](https://www.pagerduty.com/eng/context-over-cleverness-building-pagerdutys-sre-agent/)
- Single-incident benchmarks: Cloud-OpsBench (452 fault cases across 40 root-cause types in a deterministic Kubernetes environment, arXiv 2603.00468); the OpenRCA-based failure taxonomy (335 incidents, 1,675 runs, 12 pitfall types, arXiv 2602.09937). — [Cloud-OpsBench](https://arxiv.org/html/2603.00468); [arXiv 2602.09937](https://arxiv.org/pdf/2602.09937v1)
- Memory-agent eval design: compare naive add with selective add and delete over a task stream, and inject erroneous records to measure propagation. — [Xiong et al.](https://arxiv.org/html/2505.16067v1)
- Reasoning-failure annotation (anchoring and others) with an LLM judge, κ=0.92 against humans. Usable to measure whether memory *raises* anchoring. — [arXiv 2601.22208](https://arxiv.org/html/2601.22208)

### Inferences
- **Proposed eval for OpenChoreo:**
  - (a) Build sequences of fault injections per component: run 1 cause A; run 2 the same alert with cause A (recurring); run 3 the same alert with cause B after a new release (adversarial); run 4 a novel alert.
  - (b) Run memory-off vs memory-on with fixed retrieval order, several seeds each.
  - (c) Metrics, split by bucket: top-1 root-cause correctness and excluded-cause correctness. Also measure "memory adoption rate when wrong", the ClashEval-style metric: the fraction of adversarial runs whose root cause equals the retrieved past cause. And measure calibration (Brier or ECE of report confidence vs verdict).
  - (d) Poisoning test: plant a misleading resolver note or log line and check it does not become T2/T3 memory.
  - (e) Error-propagation test: seed one wrong T1 memory and track it across the following runs.
- The ship criterion should be "no regression on the adversarial and novel buckets", not only a gain on recurring incidents. The existing AGE-12 and memory e2e scenario runs (06/07/09, runs 1–10) are a starting corpus, but they need the adversarial bucket added.

### Gaps
- No public dataset of real recurring incidents labelled "same symptom, different cause". It must be constructed internally.
- No published threshold for an acceptable wrong-memory adoption rate.
