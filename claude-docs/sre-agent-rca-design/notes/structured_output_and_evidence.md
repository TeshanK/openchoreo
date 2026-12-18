# Reliability of the RCA agent's output: strict structured outputs, evidence grounding, evaluation

Researched 2026-12-18. Local library versions inspected: langchain 1.3.15, langchain-openai 1.7.2, openai 2.54.0 (all under `agents/sre-agent/.venv/lib/python3.14/site-packages`). `langchain_anthropic` is **not installed** in that venv, so its code path was not inspected. Vendor docs pages were fetched today; they carry late-2026 content (OpenAI guide recommends a `gpt-6.x` model; Anthropic examples use `anthropic-version: 2026-10-21`; Gemini docs use an "Interactions API" and Gemini 4 models).

## Q1. What strict-mode compliance needs, per provider and through LangChain

### Takeaway
The deployed agent sends **non-strict** `json_schema` today: `ProviderStrategy(Model)` without `strict=True` reaches OpenAI as `strict: false` on both Chat Completions and the Responses API. Turning on `strict=True` in LangChain is **not enough** for RCAReport. LangChain's strict transform leaves 56 violations; OpenAI's `to_strict_json_schema` leaves 10. The remaining problems are `oneOf` + `discriminator` from the two discriminated unions and `default` on the Literal tag fields. The models have to be rewritten into the intersection subset: plain unions (`anyOf`) with required `Literal` tags, every field required (optional means nullable), no defaults, a non-anyOf root, and nothing recursive. That subset also has to fit Anthropic's limits: 24 optional params and 16 union-typed params. Nullable-required fields count toward the 16.

### Cited Findings

**OpenAI Structured Outputs (Responses `text.format` / Chat `response_format`)**
- Enable in the Responses API with `text: { format: { type: "json_schema", "strict": true, "schema": ... } }`. Structured Outputs and JSON mode work in the Responses, Chat Completions, Assistants, Fine-tuning and Batch APIs. Use function calling to connect tools and `text.format` to structure the reply. — [OpenAI structured outputs guide](https://developers.openai.com/api/docs/guides/structured-outputs)
- Supported types: string, number, boolean, integer, object, array, enum, anyOf. String keywords: `minLength`, `maxLength`, `pattern`, `format` (date-time, time, date, duration, email, hostname, ipv4, ipv6, uuid). Number keywords: `multipleOf`, `maximum`, `exclusiveMaximum`, `minimum`, `exclusiveMinimum`. Array keywords: `minItems`, `maxItems`. So `Field(min_length=1)` on lists becomes `minItems: 1` and is allowed. — [OpenAI guide, Supported schemas](https://developers.openai.com/api/docs/guides/structured-outputs)
- The root must be an object and must not be `anyOf`. The docs state that a discriminated union can produce a top-level `anyOf`, which is rejected. — [OpenAI guide](https://developers.openai.com/api/docs/guides/structured-outputs)
- Every field must be in `required`. For an optional field, keep it required and allow null (`"type": ["string","null"]`). `["string","null"]` still allows `""`. Use `anyOf` with `"pattern": "\\S"` to require non-whitespace. `additionalProperties: false` is required on every object. — [OpenAI guide](https://developers.openai.com/api/docs/guides/structured-outputs)
- Limits: up to **5000** object properties total and **10** nesting levels. The total string length of property names, definition names, enum values and `const` values is capped at **120,000** chars. Enum values are capped at **1000** across all enum properties. A single string enum with more than **250** values is capped at **15,000** chars total. Note that older docs (2024) said 100 properties and 5 levels; the current page says 5000/10. — [OpenAI guide](https://developers.openai.com/api/docs/guides/structured-outputs)
- Unsupported keywords listed: `allOf`, `not`, `dependentRequired`, `dependentSchemas`, `if`/`then`/`else`. Fine-tuned models also lack the string, number and array constraints and `patternProperties`. With `strict: true`, unsupported keywords return an error. `oneOf`, `discriminator` and `default` are **not named** on the current page. — [OpenAI guide](https://developers.openai.com/api/docs/guides/structured-outputs)
  - The evidence that `oneOf` fails is secondary: an OpenAI community thread reports that strict mode does not support `oneOf` and suggests `anyOf`. — [OpenAI community](https://community.openai.com/t/oneof-allof-usage-has-problems-with-strict-mode/966047). The OpenAI Agents SDK added a rewrite from `oneOf` to `anyOf` for nested Pydantic discriminated unions. — [openai-agents-python PR #1884](https://github.com/openai/openai-agents-python/pull/1884)
- `$defs` + `$ref` are supported. Recursion is supported via `"$ref": "#"` or a self-referencing `$defs` node, usually ended with `anyOf` + null. — [OpenAI guide](https://developers.openai.com/api/docs/guides/structured-outputs)
- Output key order follows the schema. — [OpenAI guide](https://developers.openai.com/api/docs/guides/structured-outputs)
- The first request with a new schema has added latency while the schema is processed. Later requests with the same schema do not. — [OpenAI guide](https://developers.openai.com/api/docs/guides/structured-outputs)
- What strict does not cover: "Your app must still handle refusals, incomplete responses, API errors, and business rules the schema doesn't express." A refusal comes as a `refusal` content item and may not follow the schema. `status: "incomplete"` with `incomplete_details.reason = "max_output_tokens"` means truncated output (a `content_filter` reason also exists). — [OpenAI guide](https://developers.openai.com/api/docs/guides/structured-outputs)
- For GPT-6 and later, a `configuration_update` input item can switch the schema mid-conversation. — [OpenAI guide](https://developers.openai.com/api/docs/guides/structured-outputs)
- I found nothing reasoning-model-specific on the page. Strict works on "latest models starting with GPT-4o". — [OpenAI guide](https://developers.openai.com/api/docs/guides/structured-outputs)

**Anthropic structured outputs (`output_config.format`, `strict: true` on tools), GA**
- JSON outputs use `output_config.format = {type: "json_schema", schema}`. Strict tool use sets `strict: true` on a tool. No beta header is needed. The old `output_format` is deprecated and needs the `structured-outputs-2025-11-13` beta header, otherwise it returns 400. Available on all models and platforms (Claude API, Bedrock, Vertex, Foundry). — [Claude structured outputs](https://platform.claude.com/docs/en/build-with-claude/structured-outputs)
- Supported: all basic types, `enum`/`const` (scalar only), `anyOf` and `allOf` (with exceptions), `$ref`/`$defs`/`definitions`, **`default`**, `required`, `additionalProperties: false` (it must be false), string formats (date-time, time, date, duration, email, hostname, uri, ipv4, ipv6, uuid), and array `minItems` **0 or 1 only**. — [Claude structured outputs](https://platform.claude.com/docs/en/build-with-claude/structured-outputs)
- Not supported: recursive schemas, **`oneOf`** (use anyOf), `not`, `anyOf` in the same object as `type`/`properties`, conflicting `allOf`, external `$ref`, numeric constraints (min/max/multipleOf), `minLength`/`maxLength`, array constraints beyond minItems 0/1, and `additionalProperties` other than false. Unsupported features return 400. Regex lacks backreferences, lookaround and `\b`. — [Claude structured outputs](https://platform.claude.com/docs/en/build-with-claude/structured-outputs)
- Explicit limits per request, combined across all strict schemas: **20** strict tools, **24** optional parameters, **16** parameters with union types. Union types include `anyOf` and type arrays such as `["string","null"]`. Beyond that: "Schema is too complex for compilation" 400s and a 180 s compile timeout. — [Claude structured outputs](https://platform.claude.com/docs/en/build-with-claude/structured-outputs)
- Grammars are cached 24 h from last use. Changing the schema structure, or the tool set when combined with tools, invalidates the cache. Changing `output_config.format` also invalidates the prompt cache. — [Claude structured outputs](https://platform.claude.com/docs/en/build-with-claude/structured-outputs)
- Failure modes that are not covered:
  - `stop_reason: "refusal"` (HTTP 200, may not match the schema). A property that asks for step-by-step reasoning can trigger a `reasoning_extraction` refusal.
  - `stop_reason: "max_tokens"` (incomplete output).
  - Enum/const **capitalization is not guaranteed**, so compare case-insensitively.
  - Optional properties are emitted after required ones.
  - Incompatible with Citations (400) and with prefill. Grammar does not apply to thinking blocks.
  - Source: [Claude structured outputs](https://platform.claude.com/docs/en/build-with-claude/structured-outputs)
- SDK `transform_schema()` (Python) removes unsupported constraints into descriptions, adds `additionalProperties: false`, filters formats, and validates the response against the original schema. — [Claude structured outputs](https://platform.claude.com/docs/en/build-with-claude/structured-outputs)

**Google Gemini structured output**
- Configured with `response_format` (`mime_type: application/json`, `schema`) in the Interactions API. SDKs accept Pydantic models. Supported: types including null via type arrays, `properties`/`required`/`additionalProperties`, string `enum` and `format` (date-time, date, time), numeric `minimum`/`maximum`, array `items`/`prefixItems`/`minItems`/`maxItems`, `anyOf`, and `oneOf`, which "behaves like anyOf" (branches are not mutually exclusive), plus `$ref`/`$defs`. — [Gemini structured output](https://aistudio.google.com/docs/structured-output)
- `allOf` is ignored. anyOf/oneOf beside a sibling `type` is ignored. `minLength`, `maxLength`, `minProperties`, `maxProperties`, `uniqueItems` and `contains*` are **silently stripped**, not rejected. Oversized or deeply nested schemas return `400 INVALID_ARGUMENT`, with no numeric limits published. Combining with function calling is Preview, Gemini 3/4 only. The docs warn of "schema-compliant but semantically incorrect outputs" and say "always validate values in your application". — [Gemini structured output](https://aistudio.google.com/docs/structured-output)

**LangChain v1 plumbing (verified in local source)**
- `ProviderStrategy.to_model_kwargs()` emits `{"response_format": {"type":"json_schema","json_schema":{"name","schema"}}}`. It adds `"strict": True` **only if** `ProviderStrategy(strict=True)`. `_SchemaSpec` uses the raw `Model.model_json_schema()` and does no strict transform. — local `langchain/agents/structured_output.py` L136–173, L271–303 (langchain 1.3.15)
- In `create_agent`, for ProviderStrategy, `factory.py` binds `model.bind_tools(tools, response_format=..., **model_settings)`. It sets `strict=True` **for tools only**, and only for `BaseChatOpenAI` subclasses that do **not** use the Responses API. `AutoStrategy` picks ProviderStrategy when the model profile says `structured_output`. Gemini earlier than 3 with tools falls back to ToolStrategy. — local `langchain/agents/factory.py` L556–620, L1345–1400
- `ChatOpenAI.bind_tools`: when response_format is the create_agent dict, it pulls out `strict = json_schema.get("strict")`, which is None in our case. `_convert_to_openai_response_format(schema_dict, strict=None)` then sets `strict=False` and calls `convert_to_openai_function(schema, strict=False)`. Result: the **current deployment sends `strict: false`**. The Responses-API payload builder forwards that dict as `text.format`. — local `langchain_openai/chat_models/base.py` L2540–2615, L4410–4445, L4700–4730
- With `strict=True`, `langchain_core.utils.function_calling.convert_to_openai_function` runs `_recursive_set_additional_properties_false`. That function forces `required` = all keys and `additionalProperties: false`, recursing into `anyOf`/`allOf`/`properties`/`items`/`$defs`. It does **not** recurse into `oneOf`, strip `default`, or convert `oneOf` to `anyOf`. — local `langchain_core/utils/function_calling.py` L476–490, L825–870
- **Local experiment (this session)** on `src.models.rca_report.RCAReport`:
  - `convert_to_openai_function(RCAReport, strict=True)` leaves **56 violations**: 23 `default`, 17 objects without `additionalProperties:false`, 12 objects not all-required (both of those inside the un-walked `oneOf` branches), 2 `oneOf`, and 2 `discriminator`. Refs are inlined.
  - `openai.lib._pydantic.to_strict_json_schema(RCAReport)` leaves **10**: 2 `oneOf` + 2 `discriminator` (`Finding.evidence`, `RCAReport.result`), and 6 non-None `default`s (the Literal `type` tags of the 5 variants, plus `TraceEvidence.is_error=false`). Script: `a local schema-check script (not committed)`.
- The structured-output retry (`handle_errors`) applies **only to ToolStrategy**. `_handle_structured_output_error` returns early for non-ToolStrategy, so a ProviderStrategy parse or validation failure is not retried by the agent loop. — local `langchain/agents/factory.py` ~L625–650
- Related LangChain reports:
  - A forum report of a strict nested-object 400 from Chat Completions. — [LangChain forum](https://forum.langchain.com/t/post-https-api-openai-com-v1-chat-completions-http-1-1-400-bad-request/4050)
  - `strict=True` forwarded to a provider (Groq gpt-oss) that rejects it. — [langchain#34155](https://github.com/langchain-ai/langchain/issues/34155)
  - In v1, OpenAI models are auto-selected to ProviderStrategy. — [langchain docs#1560](https://github.com/langchain-ai/docs/issues/1560)
  - None of these is a LangChain issue specific to ProviderStrategy with `oneOf`.

**Gateways**
- LiteLLM documents strict `json_schema` passthrough for OpenAI, Azure, xAI and Gemini AI Studio. For other providers it offers client-side validation (`litellm.enable_json_schema_validation=True`), and `get_supported_openai_params` shows whether a model takes `response_format`. — [LiteLLM JSON mode / structured outputs](https://docs.litellm.ai/docs/completion/json_mode)
- agentgateway: its Bedrock provider docs say the schema goes in OpenAI `response_format` and agentgateway translates it to Bedrock's native format. — [agentgateway Bedrock provider](https://agentgateway.dev/docs/standalone/latest/llm/providers/bedrock/)
- Known gateway failure modes:
  - Helicone forwarded an OpenAI `response_format` to Anthropic, which ignored it and returned prose. — [helicone#5639](https://github.com/helicone/helicone/issues/5639)
  - Vercel AI Gateway dropped `response_format` for one provider. — [Vercel community](https://community.vercel.com/t/ai-gateway-drops-response-format-json-schema-for-inception-mercury-3/51062)

### Inferences
- **Recommended model shape: strict-compatible on OpenAI and Anthropic, safe on Gemini**
  - Replace `Annotated[A|B|C, Discriminator("type")]` with a plain `A | B | C` where each variant has a **required** `type: Literal["log"]`, with no default. Pydantic emits `anyOf` with `const`/`enum` tags, which is accepted. Pydantic still picks the variant by tag at validation time (smart union mode); `Field(discriminator=...)` is what produces `oneOf`.
  - The root `RCAReport` stays an object, and `result` is a property, so the root is not anyOf.
  - Every field gets no default. Optional means `X | None` and still required. Use `model_config = ConfigDict(extra="forbid")`, which makes Pydantic emit `additionalProperties: false`.
  - Avoid `$ref` with sibling `description`: put descriptions on the referenced model's docstring, or accept that `to_strict_json_schema` inlines those.
  - Keep `min_length=1` on lists. It works on OpenAI and Anthropic (`minItems` 1 is allowed) and on Gemini. Avoid `max_length`, numeric bounds and string lengths if Anthropic or Gemini must enforce them: Anthropic 400s without the SDK transform and Gemini strips them. Enforce those in Pydantic validators instead.
- **Anthropic budget:** each `X | None` and each union counts toward Anthropic's 16 union-typed params, and the limit is combined across the response schema and all strict tools. RCAReport's ~20+ nullable fields plus 2 unions likely **exceed 16**. Under Anthropic it would need fewer nullable fields: use `""` sentinels, or split into sub-calls. This tension (OpenAI requires everything required and nullable; Anthropic caps unions) must be tested per provider.
- **Wiring options (untested):**
  - (a) Override `RCAReport.model_json_schema` as a classmethod to return a hand-fixed or `to_strict_json_schema` result, and pass `ProviderStrategy(RCAReport, strict=True)`. LangChain re-runs its own strict pass on the dict. The agent still parses into the Pydantic class because `schema_kind` is `pydantic`.
  - (b) Pass a dict schema with `strict=True` and `model_validate` manually.
- **Compliance test:** add a unit test that walks `RCAReport.model_json_schema()` (or the exact dict LangChain sends: `ProviderStrategy(RCAReport, strict=True).to_model_kwargs()`, then `_convert_to_openai_response_format`) and asserts all of the following:
  - no `oneOf`, `discriminator`, `allOf`, `not`, `if`, `default`, or `$ref` with siblings;
  - every object has `additionalProperties: false` and `required == properties`;
  - the root is an object;
  - depth ≤ 10, enum totals within OpenAI limits, and union count ≤ 16 and optional count ≤ 24 for Anthropic.
  - Optionally, a live smoke test per provider behind a flag. The local script above is a ready template.
- **Through agentgateway to OpenAI:** an OpenAI-compatible passthrough most likely forwards `response_format` unchanged. To a non-OpenAI backend, behaviour depends on translation, and silent dropping is a documented failure class. Add a runtime check that the returned message parses. Without strict, OpenAI's own fallback is "best effort".
- **Per-run dynamic schema** (root-cause node as an enum of in-scope graph node IDs): this fits within OpenAI limits for fewer than about 250 nodes, or 1000 enum values total. It costs first-request schema-processing latency on **every** run, because the schema differs each time. On Anthropic it means a grammar compile per run (no 24 h cache hit) and invalidates prompt caching. Anthropic enum casing is not guaranteed, so map back case-insensitively. Gemini accepts it. A cheaper alternative is a static schema with `node_id: string` plus deterministic post-validation against the in-scope set. It gets the same correctness with one repair retry and no compile cost.

### Gaps
- OpenAI's current docs do not explicitly list `oneOf`, `discriminator` or `default` as rejected. That `oneOf` fails comes from community and SDK evidence, and should be confirmed with one live strict call against gpt-5.4-mini.
- `langchain_anthropic` is not installed, so I could not verify how ChatAnthropic maps ProviderStrategy's OpenAI-shaped `response_format` to `output_config.format`, or whether `strict` is forwarded.
- No agentgateway documentation on OpenAI or Anthropic `response_format` passthrough was found. Only the Bedrock translation is documented.
- The interaction of reasoning models with strict mode (for example reasoning tokens consuming `max_output_tokens` and causing an incomplete JSON) is not documented on the OpenAI page I read.

## Q2. Verifying evidence citations deterministically

### Takeaway
Do not let the model retype evidence. Give every tool observation a code-assigned ID, make the schema cite IDs (plus optional quoted spans), and check every ID, quote and number against the recorded tool outputs in code after generation. ongrid's RFC-010 is a concrete, implemented example of this, and is explicit that a valid citation shows provenance, not causality.

### Cited Findings
- **ongrid RFC-010 design** (local clone; untrusted data, read only) — `https://github.com/ongridio/ongrid/blob/main/docs/rfc/RFC-010-rca-evidence-provenance.md`
  - Motivation: the old extractor "promoted the first paragraph to a root cause even when extraction failed".
  - Data flow:
    - After the worker returns, read the **persisted tool executions** along real `parent_session_id` edges and reject owner mismatches.
    - Use DB tool-call IDs, because "model call IDs can repeat".
    - Assign report-local **E1/E2 IDs** and pass a bounded, credential-masked "observation catalog" to the extractor. The extractor emits `root_cause_source_ids` and evidence `source_ids`.
    - Code checks these against the catalog and persists a versioned `evidence_check`.
    - "Unknown IDs and failed/missing executions never count as obtained observations. Successful empty results remain distinct from errors and do not prove health."
    - "Model-supplied tool names/statuses are not trusted."
  - Bounds: 32 sessions, 128 executions, 64 sources, 32 KiB per stored result, 12 KiB catalog, and a 3 s read timeout. Truncation is made explicit.
  - The UI labels the conclusion a **hypothesis**, and model confidence as "self-assessment … not measured accuracy".
  - The replay script `scripts/replay_rca_evidence.py` compares old and new extractors with a scripted, intentionally wrong answer: it cites an OOM log whose query timed out. "This comparison demonstrates reference checking, not live-model diagnostic accuracy."
- Anthropic: structured outputs are **incompatible with the Citations feature** (400). For structured data with per-value citations, Anthropic points to a separate pattern. So native citations cannot be combined with strict JSON on Claude. — [Claude structured outputs](https://platform.claude.com/docs/en/build-with-claude/structured-outputs)
- Gemini warns about "schema-compliant but semantically incorrect outputs". — [Gemini structured output](https://aistudio.google.com/docs/structured-output)
- OpenRCA 2.0 defines an **"ungrounded diagnosis"**: the correct service is named but there is no verified propagation path to the symptom. Across 11 LLMs, AnySvc averages 76.0% but Path Reachability is 61.5%, so about 14.5 points of answers are right without grounding. Claude Sonnet 4.6 scores 79.4% AnySvc vs 52.6% PR. — [OpenRCA 2.0, arXiv 2606.27154](https://arxiv.org/html/2606.27154v2)
- Attribution research. These are well-known papers, cited from prior knowledge and **not re-fetched this session**:
  - ALCE measures citation recall/precision with an NLI judge. — [Gao et al. 2023, arXiv 2305.14627](https://arxiv.org/abs/2305.14627)
  - FActScore splits generations into atomic facts and checks each against a knowledge source. — [Min et al. 2023, arXiv 2305.14251](https://arxiv.org/abs/2305.14251)
  - AIS ("Attributable to Identified Sources") framework. — [Rashkin et al., arXiv 2112.12870](https://arxiv.org/abs/2112.12870)
  - RARR does post-hoc research-and-revise attribution. — [Gao et al. 2022, arXiv 2210.08726](https://arxiv.org/abs/2210.08726)

### Inferences
Concrete design for the OpenChoreo SRE agent:
1. **Evidence ledger (code, not model).** Wrap each observability tool (logs, metrics, traces) so its response is stored per run, keyed by a short content-addressed ID. For example `L-<sha256(component|ts|text)[:8]>` per log line, `T-<trace_id>` / `S-<span_id>` for traces, and `M-<hash(query|window)>` per metric series, plus a per-run sequence ID (E1…En) like ongrid. Show the IDs inline in tool output so the model can copy them. IDs must survive SummarizationMiddleware at 80% context: keep the ledger outside the message history, so a summarized-away observation is still verifiable.
2. **Cite by ID in the schema.** `LogEvidence.source_ids: list[str] (min 1)` replaces free-text LogLine reconstruction. Keep an optional `quote` (a substring) for display only. Optionally make `source_ids` an enum of ledger IDs in a per-run dynamic schema (see Q1 for the cost); otherwise validate after generation.
3. **Deterministic checks after generation:**
   - The ID exists in the ledger, and its execution succeeded, not error or timeout (ongrid's rule).
   - A quoted log text is an exact substring of the stored line, after whitespace/ANSI normalization. Use a fuzzy fallback (token-set ratio ≥ ~0.9) only to flag, not to pass.
   - Timestamps match the stored line within its precision.
   - trace_id/span_id appear in a stored trace response, and `is_error`/`error_message` match the stored span.
   - Numbers in metric summaries can be recomputed from stored series within a tolerance (min/max/avg/peak time).
   - Components named in the root cause appear in at least one cited observation, and in the graph scope.
   - An empty result is never evidence of health.
4. **Outcome handling.** Persist the per-citation status (verified, unknown_id, mismatch, failed_source, unchecked). Downgrade the report to "hypothesis/unverified" rather than silently dropping it. Optionally run one repair turn that feeds back only the failing citations.
5. **Claim level.** For narrative claims, FActScore-style decomposition plus an NLI or LLM judge against the cited evidence is the research method. It is probabilistic, so keep it separate from the deterministic ID check.

### Gaps
- I found no published RCA-specific benchmark of citation-hallucination rates for log, trace or metric citations. OpenRCA 2.0's PR/ungrounded metric is the closest.
- The ALCE, FActScore, AIS and RARR details were not re-verified this session.

## Q3. Evaluating RCA correctness (benchmarks and a replay harness)

### Takeaway
Published LLM-agent RCA accuracy is low:
- 11–30% exact root cause on OpenRCA-family benchmarks;
- about 11–14% resolved SRE scenarios on ITBench;
- service-level hits much higher (about 76%) but frequently ungrounded.

Measure outcome **and** process: the right component and fault kind, plus a cited path or evidence that actually supports it. A replay harness over recorded tool responses gives deterministic, cheap regression evals. Live chaos scenarios remain the ground truth.

### Cited Findings
- **OpenRCA (ICLR 2025):** 335 failures. The best setup (Claude 3.5 with an RCA agent) reached about **11.34%**. A time prediction counts as correct only within 1 minute. Random is 3.33%. — [OpenRCA paper](https://proceedings.iclr.cc/paper_files/paper/2025/file/d29b8d53678015079e1d245c023e49d2-Paper-Conference.pdf) (figures via search summary; the PDF was not opened)
- **OpenRCA 2.0 (2026 preprint)** — [arXiv 2606.27154](https://arxiv.org/html/2606.27154v2)
  - 500 instances: TrainTicket 320, OTel Demo 38, Hotel Reservation 142. Covers 27 chaos kinds, from 8,137 injected runs. Labels come from the fault-injection-verified PAVE protocol, with 94% two-annotator agreement.
  - Metrics: EM / F1 / P / R over (service, fault_kind) pairs; AnySvc; Path Reachability; Node/Edge F1 vs the verified causal graph; SQL Exec.
  - Mean over 11 LLMs: EM 20.7%, AnySvc 76.0%, PR 61.5%, F1 34.1%, Node F1 62.2%, Edge F1 43.4%.

    | Model | EM | F1 | AnySvc | PR | Edge F1 |
    |---|---|---|---|---|---|
    | Gemini 3.1 Pro | 29.4 | 43.8 | 82.0 | 70.4 | 36.8 |
    | Claude Opus 4.7 | 27.6 | 41.4 | 82.6 | 70.0 | 49.5 |
    | Qwen3.6-Max | 19.2 | — | — | 71.8 | — |
    | MiniMax M2.7 | 6.8 | — | — | — | — |

  - Failure modes: premature commitment, presence bias (silent services read as healthy), and salience capture (following the loudest, often downstream, signal).
  - Its comparison table lists RCAEval at 735 instances and AIOpsLab at 48, neither with process annotations.
- **ITBench (ICML 2025):** v1 says agents resolve **13.8%** of SRE, 25.2% of CISO and 0% of FinOps scenarios. The ICML proceedings version says **11.4%** SRE, 25.2% CISO and 25.8% FinOps. There are 42 SRE scenarios per the slides. — [arXiv 2502.05352](https://arxiv.org/pdf/2502.05352); [PMLR](https://proceedings.mlr.press/v267/jha25a.html) (the versions conflict; cite the version you use)
- **AIOpsLab:** 48 problems across detection, localization, RCA and mitigation tasks. — [arXiv 2501.06706](https://arxiv.org/html/2501.06706v1). A STRATUS paper claims at least 1.5× improvement in mitigation success over SOTA SRE agents on AIOpsLab and ITBench. — [arXiv 2506.02009](https://web3.arxiv.org/pdf/2506.02009)
- **RCAEval:** 735 failure cases (per the OpenRCA 2.0 table). Simple statistical methods such as N-Sigma are reported among the most accurate, and one LLM-agent baseline (RCLAgent) scored 0.10 top-1. — search summary of [Research Square preprint](https://assets-eu.researchsquare.com/files/rs-11401166/v1_covered_607d1b48-bd27-4ce9-ab62-21367f14f0d9.pdf) (not opened; treat as provisional)
- **ORCA-bench (2026 preprint):** snippets conflict (25.3% vs 10.0% best RCA accuracy, probably different metrics). — [arXiv 2607.28545](https://arxiv.org/pdf/2607.28545)
- "Free to Look, Free to Reason: Simple LLM Harnesses Outdiagnose Hand-Crafted RCA Agents" (2026) — [arXiv 2610.35767](https://arxiv.org/pdf/2610.35767) (title only; not read)
- The ongrid RFC-010 replay script feeds saved observations and a scripted model answer through the old and new extractor without a provider key. It shows that replay of recorded tool output can test the verification pipeline deterministically. — local RFC-010 (path above)

### Inferences
Replay-based eval harness for OpenChoreo:
1. **Record.** For each real or chaos incident, store the alert payload, the graph scope, and every tool call (name, args, normalized args hash, response, status, timing) as a fixture. The existing memory e2e scenarios (06/07/09 etc.) are natural seeds. Label ground truth: root component or node ID, fault kind, the causal path, and the minimal evidence IDs that justify it.
2. **Replay.** Run the real agent with tools replaced by a lookup keyed on `(tool, canonicalized args)`. Unmatched calls get a fuzzy match (same tool, overlapping time window or component) or return an explicit "not recorded" result. Count unmatched calls as a coverage metric, never as a silent empty result (cf. ongrid's empty ≠ healthy). Pin the model, temperature/reasoning settings and schema version, and run N≥3 seeds per case to estimate variance.
3. **Score deterministically.**
   - Schema validity, and refusal or incomplete rate.
   - Root-cause EM over (component, fault_kind), AnySvc-style component hit, and top-k over ranked hypotheses.
   - Path Reachability or Edge F1 vs the labeled path.
   - Citation precision: the share of cited IDs verified in the ledger. Citation recall: the share of the labeled minimal evidence cited.
   - "Ungrounded-correct" rate: correct component but no verified citation.
   - Correct abstention: a `NoRootCauseIdentified` result on no-fault or insufficient-data cases.
   - Cost and latency are tracked but are not goals (per the project's correctness-first rule).
4. **Optional LLM judge** only for remediation quality and narrative faithfulness. Calibrate it against a few human-labeled cases.
5. **Limits.** Replay cannot evaluate exploration the recording never made, because a new query has no recorded answer. Periodically refresh against live k3d chaos runs, and treat replay as regression-only.
6. **Use public benchmarks for calibration, not acceptance.** OpenRCA 2.0's (service, fault_kind) and path metrics map closely to the OpenChoreo graph-node design. Absolute numbers are not comparable across benchmarks because definitions differ (1-minute time tolerance, EM vs AnySvc, resolved scenarios).

### Gaps
- The primary numbers for AIOpsLab and RCAEval LLM accuracy were not fetched. The OpenRCA 1.0 11.34% figure comes from a search summary, not the PDF.
- The ORCA-bench and "Free to Look" results were not read.
- I found no published, off-the-shelf replay harness for LangChain RCA agents. The design above is inferred.
