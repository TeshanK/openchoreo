# SRE agent architecture

How the SRE agent (`agents/sre-agent`) is built and how a request moves through it.

- Everything here was read from the code on branch `agent-memory-mvp` (2026-12-04).
- File references are relative to `agents/sre-agent/` unless they start with another top-level folder.
- `agents/sre-agent/README.md` is out of date. It lists endpoints such as `POST /api/v1/agent/rca` that no longer exist. Trust this document and the code over the README.

The same service goes by several names:

| Where | Name |
| --- | --- |
| Folder, Helm deployment, image | `sre-agent` |
| `pyproject.toml` package | `rca-agent` |
| URL prefixes, MCP server, auth service name, OAuth client id | `rca-agent` |

---

## 1. What it is

The SRE agent is one Python service (FastAPI and uvicorn on port 8080). It runs in the **observability plane**. Inside it are three LLM agents built with LangChain `create_agent`:

| Agent | Name | Job | Output |
| --- | --- | --- | --- |
| RCA agent | `rca` | Investigates an alert using telemetry and platform state, then writes a root-cause report | `RCAReport` |
| Remediation agent | `remediation` | Turns the RCA report's generic recommendations into concrete binding changes | `RemediationResult` |
| Chat agent | `chat` | Answers a user's follow-up questions about one report, streaming the answer | `ChatResponse` |

The service has three ways in:

1. **REST API**, used by the observer, the Backstage UI and other clients.
2. **An MCP server** mounted at `/mcp`. The control-plane portal assistant uses it.
3. `GET /health`, used by the Kubernetes probes.

The agents never call the Kubernetes API or the databases directly. They see the world through two remote MCP servers:

- **Observer MCP** at `{OBSERVER_API_URL}/mcp`: logs, events, metrics and traces.
- **OpenChoreo API MCP** at `{OPENCHOREO_API_URL}/mcp`: Components, bindings, releases, Resources and so on.

Operators can also add their own MCP servers and skills to an agent (see section 9).

```mermaid
flowchart LR
  subgraph OP[Observability plane]
    OBS[Observer<br/>alert webhook + MCP]
    subgraph SRE[sre-agent pod]
      REST[REST API<br/>FastAPI]
      MCPS[MCP server<br/>/mcp]
      PIPE[run_analysis<br/>RCA, then remediation]
      CHAT[stream_chat<br/>chat agent]
      DB[(Report store<br/>SQLite or Postgres)]
    end
  end
  subgraph CP[Control plane]
    API[openchoreo-api<br/>REST + MCP + authz PDP]
    PA[portal-assistant]
  end
  IDP[OIDC IdP<br/>token + JWKS]
  LLM[LLM provider<br/>or AI gateway]
  UI[Backstage UI]

  OBS -- "POST /api/v1alpha1/rca-agent/analyze" --> REST
  UI -- "reports / chat (JWT)" --> REST
  PA -- "MCP tools (user JWT)" --> MCPS
  REST --> PIPE
  MCPS --> PIPE
  REST --> CHAT
  PIPE <--> DB
  REST <--> DB
  MCPS <--> DB
  PIPE -- "MCP tools (service-account token)" --> OBS
  PIPE -- "MCP tools (service-account token)" --> API
  CHAT -- "MCP tools (user's token)" --> OBS
  CHAT -- "MCP tools (user's token)" --> API
  PIPE --> LLM
  CHAT --> LLM
  REST -- "authz evaluate" --> API
  SRE -- "client credentials / JWKS" --> IDP
```

---

## 2. Code map

| Path | Role |
| --- | --- |
| `src/main.py` | FastAPI app, startup checks (`lifespan`), CORS, routers, mounts `/mcp` |
| `src/config.py` | `Settings`, which extends `common.config.CommonSettings`: model, URLs, backend, concurrency, timeout, `remed_agent` flag |
| `src/agent/agent.py` | The `Agent` class, the `RCA_AGENT`, `REMED_AGENT` and `CHAT_AGENT` definitions, `run_analysis` (the pipeline) and `stream_chat` |
| `src/agent/tool_registry.py` | `TOOLS` catalog: the MCP tool names, which server each lives on, and the "active form" labels the UI shows |
| `src/agent/middleware/` | `LoggingMiddleware`, `ToolErrorHandlerMiddleware`, `OutputTransformerMiddleware` |
| `src/agent/stream_parser.py` | Incremental partial-JSON parser for the chat's streamed structured output |
| `src/api/agent_routes.py` | `POST /api/v1alpha1/rca-agent/analyze` and `POST /api/v1alpha1/rca-agent/chat` |
| `src/api/report_routes.py` | `GET`/`PUT /api/v1/rca-agent/reports[...]` |
| `src/mcp_server.py` | FastMCP server: `list_rca_reports`, `get_rca_report`, `analyze_runtime_state`, the auth middleware and shutdown drain |
| `src/clients/mcp.py` | `MCPClient`, which wraps `MultiServerMCPClient` for the observer and OpenChoreo MCP servers |
| `src/clients/llm.py` | `get_model()`: cached `init_chat_model` with optional AI-gateway `base_url` |
| `src/clients/openchoreo_api.py` | Small REST `GET` client for `openchoreo-api /api/v1` |
| `src/clients/backend/` | `ReportBackend` interface and `SQLReportBackend` |
| `src/report_migration.py` | Startup schema migration and backfill of legacy rows |
| `src/helpers.py` | `AlertScope`, `resolve_component_scope`, `resolve_project_scope`, `validate_time_range` |
| `src/auth.py` | Binds `common.auth.runtime.AuthRuntime` to this service and defines `require_reports_authz` |
| `src/extensions/` | Per-agent operator extensions: external MCP servers, skills and `CONTEXT.md` |
| `src/models/` | Pydantic output schemas: `RCAReport`, `RemediationResult`, `ChatResponse` |
| `src/templates/` | Jinja templates: system prompts, the RCA request message, and tool-output reformatters |
| `agents/common/` | Package shared with the other agents: settings, JWT/OAuth2/authz, LLM auth, `TemplateManager` |

---

## 3. Startup (`src/main.py` `lifespan`)

The checks run in this order. Any failure from step 1 to step 6 stops the process, so a misconfigured pod crash-loops instead of serving.

1. Build the JWT validator (JWKS).
2. Send a test call to the LLM (`model.ainvoke("Hello")`).
3. Initialize the report backend: create the folder (SQLite), set `PRAGMA journal_mode=WAL` (SQLite), run `create_all`, run `migrate_rca_reports`, then `SELECT 1`.
4. Fetch an OAuth2 client-credentials token.
5. Load the auth config (`AUTH_CONFIG_PATH`, which maps JWT claims to subject types).
6. Connect to both MCP servers and list their tools.
7. Read the extensions for `rca`, `remediation` and `chat`. This step only logs: a bad extension is ignored and does not stop startup.
8. Enter the FastMCP session manager (`mcp_server.session_manager.run()`), then serve.

On shutdown, cleanup runs in a `finally` block in this order:

1. The MCP session manager exits.
2. `drain_background_tasks(timeout=30)` waits for in-flight MCP-triggered analyses. See section 10 for its limits.
3. `report_backend.close()`.

---

## 4. Entry points

### 4.1 REST

Two router prefixes are in use: `v1alpha1` for the agent actions and `v1` for reports.

| Method and path | Auth | Purpose |
| --- | --- | --- |
| `POST /api/v1alpha1/rca-agent/analyze` | **None in code** | Queue an RCA run. Called by the observer. |
| `POST /api/v1alpha1/rca-agent/chat` | JWT + `rcareport:view` on the report's project | Stream a chat reply (NDJSON) about one report |
| `GET /api/v1/rca-agent/reports` | JWT + `rcareport:view` on `namespace`/`project` from the query string | List report summaries for a project and environment in a time window |
| `GET /api/v1/rca-agent/reports/{id}` | JWT + `rcareport:view` on the report's stored project | Get one full report |
| `PUT /api/v1/rca-agent/reports/{id}` | JWT + `rcareport:update` on the report's stored project | Mark remediation actions applied or dismissed |
| `GET /health` | None | Liveness and readiness |

`/analyze` has no authentication dependency. It is protected only by network exposure: the Helm `HTTPRoute` (`install/helm/openchoreo-observability-plane/templates/sre-agent/http-route.yaml`) exposes only `/api/v1alpha1/rca-agent/chat` (with a 450 s timeout), `/api/v1/rca-agent/reports` and `/mcp`. So `/analyze` can be reached only inside the cluster, through the Service.

### 4.2 MCP server (`src/mcp_server.py`)

This is a FastMCP server using the streamable-HTTP transport. It is mounted at `/mcp`, with `streamable_http_path="/"` and DNS-rebinding protection turned off because the hostnames cannot be listed in advance.

| Tool | Authz | Behaviour |
| --- | --- | --- |
| `list_rca_reports(namespace, project, environment, start_time, end_time, limit, sort, status)` | `rcareport:view` on the project | Same query as the REST list |
| `get_rca_report(report_id)` | `rcareport:view` on the report's stored namespace and project. A report with no stored project is refused. | Returns the report, or a not-found error |
| `analyze_runtime_state(namespace, project, component, environment, summary?)` | Authorized against the component | Builds a synthetic alert (rule `manual-rca-trigger`, severity `info`, the user's `summary` as its description), writes a `pending` stub (limited to 5 s), then starts `run_analysis` as a tracked `asyncio` task in an **empty `contextvars.Context`**. Returns `report_id` and tells the caller to poll in 10 to 60 s. |

How auth works for the MCP server (`_MCPAuthMiddleware`):

- It is pure ASGI middleware rather than `BaseHTTPMiddleware`, because `BaseHTTPMiddleware` buffers the whole response and would break SSE streaming.
- It validates the bearer JWT with the same `require_authn` the REST routes use.
- It stores the subject, the token and an `X-Request-ID` in contextvars. When the caller sends no `X-Request-ID`, it generates one.
- Each tool then calls `_authorize()`, which sends the user's own token to the platform authorization service (the PDP) with the same action names as REST. A deny over MCP therefore always matches a deny over REST.
- Errors come back to the calling agent as `FORBIDDEN` / `UNAUTHORIZED` or not-found strings, so it does not keep retrying.

The empty context means a background analysis never carries the caller's token. It always runs as the service account.

Consumer: the control-plane `portal-assistant` (`agents/portal-assistant/src/agent/builder.py`) connects to `{RCA_AGENT_API_URL}/mcp/` and uses all three tools.

---

## 5. The analysis pipeline

### 5.1 Trigger: observer alert to `/analyze`

The alert path is in `internal/observer/service/alerts.go`:

1. An alert webhook reaches the observer, which calls `HandleAlertWebhook`.
2. The observer fetches the `ObservabilityAlertRule` CR and applies the duplicate-alert suppression window.
3. It stores the alert and starts notifications.
4. If the rule has `actions.incident.triggerAiRca: true` **and** the observer runs with `AI_RCA_ENABLED`, it starts a goroutine running `triggerRCAAnalysis`.
5. `triggerRCAAnalysis` POSTs `{namespace, project, component, environment, release_line, alert{id, value, timestamp, rule{name, description, severity, source, condition}}}` to `{RCA_SERVICE_URL}/api/v1alpha1/rca-agent/analyze`:
   - `release_line` defaults to `main`.
   - The HTTP client timeout is 30 s.
   - The call is fire-and-forget: a failure is only logged.

### 5.2 `/analyze` handler (`src/api/agent_routes.py`)

1. `resolve_component_scope()` makes three REST `GET`s to openchoreo-api as the service account (project, component, environment). The result is an `AlertScope` holding the names and the project, environment and component **UIDs**.
2. `report_id = f"{alert.id}_{unix_seconds}"`.
3. **First write:** `upsert_rca_report(status="pending", timestamp=now, namespace, project, environment_uid, project_uid)`. If this fails, the handler returns HTTP 500.
4. `run_analysis(...)` is queued with FastAPI `BackgroundTasks`, and the handler returns `{report_id, status: "pending"}` straight away.

### 5.3 `run_analysis` (`src/agent/agent.py`)

```mermaid
sequenceDiagram
  autonumber
  participant T as Trigger (/analyze or MCP)
  participant DB as Report store
  participant R as run_analysis
  participant RCA as RCA agent
  participant REM as Remediation agent
  participant M as Observer + OpenChoreo MCP
  T->>DB: upsert status=pending
  T-->>R: background task
  R->>R: acquire semaphore (max_concurrent_analyses = 5)
  R->>RCA: create agent (filtered MCP tools + extensions, prompt)
  RCA->>M: tool calls (service-account OAuth2)
  RCA-->>R: RCAReport (structured, ≤ analysis_timeout_seconds)
  alt REMED_AGENT on AND result is RootCauseIdentified
    R->>REM: RCA report JSON (observability_recommendations removed)
    REM->>M: read-only OpenChoreo tool calls
    REM-->>R: RemediationResult
    R->>R: replace recommended_actions with remediation output
  end
  R->>DB: upsert status=completed, report=...
  Note over R,DB: on TimeoutError / Exception: upsert status=failed + summary<br/>on CancelledError: upsert failed (shielded, ≤5 s), then re-raise
```

Step by step:

1. Set `request_id_context = report_id` so every log line can be traced to the run.
2. **Concurrency.** A module-level `asyncio.Semaphore(max_concurrent_analyses)` (default 5) wraps the whole run, remediation included. Extra runs wait their turn while their reports stay `pending`.
3. **RCA agent.** `RCA_AGENT.create(auth=get_oauth2_auth(), usage_callback, context={"scope": scope})`, then `ainvoke` with one user message rendered from `templates/api/rca_request.j2`. That message holds the scope, the alert details, the release line, the rule source and condition, and `meta` as JSON. The run is limited by `asyncio.wait_for(timeout=analysis_timeout_seconds)` (default 1500 s).
4. `report_data = rca_report.model_dump()`.
5. **Remediation**, which runs only if `settings.remed_agent` is true **and** `rca_report.result` is `RootCauseIdentified`:
   - It creates `REMED_AGENT` with the same OAuth2 service account and the same usage callback.
   - Its input is `rca_report.model_dump_json(exclude={"result": {"recommendations": {"observability_recommendations"}}})`. It gets its own `analysis_timeout_seconds` limit, so one run can take up to about 2 × the timeout in total.
   - On success, `report_data["result"]["recommendations"]["recommended_actions"]` is **replaced** by the remediation agent's actions. The RCA agent's original action list is gone; the remediation prompt requires that every RCA recommendation is covered by an output action.
   - On any exception (a timeout included, since it is caught by the inner `except Exception`), the error is logged and the RCA report is saved without the remediation output.
6. **Final write:** `upsert_rca_report(status="completed", report=report_data, ...)`. The backend copies `report["summary"]` into the `summary` column.
7. Errors:

   | Error | What happens |
   | --- | --- |
   | `TimeoutError` (RCA stage) | `failed` with summary "Analysis timed out" |
   | Any other `Exception` | `failed` with summary "Analysis failed" |
   | `CancelledError` (shutdown) | `asyncio.shield` + `wait_for(5 s)` upsert of `failed`, then re-raise. If that write cannot finish in 5 s, the report stays `pending`. |

Each report is therefore written at least twice: `pending` when the request arrives, then `completed` or `failed`. A third and later writes happen when a user marks actions applied or dismissed (section 6.3).

---

## 6. Agents

### 6.1 The `Agent` class

`Agent` is a description of an agent. `create()` builds a fresh LangGraph runnable **on every run or chat message**:

1. Open a new `MCPClient(auth)` to both MCP servers, fetch all tools, and keep only the names in `self.tools`. Missing tools produce a warning.
2. `apply_extensions(self.name)` reads the extensions folder again (so it picks up changes without a restart) and adds external MCP tools and a `load_skill` tool.
3. Render the system prompt from Jinja with `tools`, `observability_tools`, `openchoreo_tools`, `external_tools`, `skills`, `extra_context` and the caller's context (`scope`, and `report_context` for chat).
4. Instantiate the middleware. When `use_summarization` is set, add `SummarizationMiddleware(trigger=("fraction", 0.8))`, which compacts history at 80% of the context window.
5. Call `create_agent(model, tools, system_prompt, middleware, response_format=ProviderStrategy(schema))`. Structured output uses the provider's native JSON-schema mode.
6. Apply `.with_config({"recursion_limit": N, "callbacks": [usage_callback]})`.

`get_model()` is `lru_cache`d, so every agent shares one chat model:

- `init_chat_model(RCA_MODEL_NAME)`.
- `RCA_LLM_BASE_URL` (an OpenAI-compatible AI gateway) is forwarded when set.
- Direct OpenAI traffic is sent to the Responses API (`use_responses_api=True`).
- `LLM_AUTH=azure` swaps the static key for a refreshing Entra ID token provider (`common/llm_auth.py`).

### 6.2 Agent definitions

| | RCA (`rca`) | Remediation (`remediation`) | Chat (`chat`) |
| --- | --- | --- | --- |
| Prompt | `prompts/rca_agent_prompt.j2` | `prompts/remed_agent_prompt.j2` | `prompts/chat_agent_prompt.j2` |
| Output | `RCAReport` | `RemediationResult` | `ChatResponse {message, actions}` |
| Recursion limit | 200 | 50 | 50 |
| Summarization | yes | no | yes |
| Middleware | Logging, ToolErrorHandler, OutputTransformer, `TodoListMiddleware` | Logging, ToolErrorHandler | Logging, ToolErrorHandler, OutputTransformer |
| Acts as | service account (OAuth2 client credentials) | service account | **the user** (`BearerTokenAuth(token)`) |
| Observer tools | `query_component_logs`, `query_component_events`, `query_resource_metrics`, `query_traces`, `query_trace_spans` | none | `query_component_logs`, `query_resource_metrics`, `query_traces`, `query_trace_spans` |
| OpenChoreo tools | `list_components`, `get_release_line`, `list_release_bindings`, `get_release_binding`, `get_component_release`, `get_resource`, `list_resource_release_bindings`, `get_resource_release_binding` | `list_components`, `get_component`, `get_release_line`, `list_workloads`, `get_workload`, `list_release_bindings`, `get_release_binding`, `get_component_release`, `get_component_release_schema`, `list_resource_release_bindings`, `get_resource_release_binding` | `list_components` |

Every agent tool is **read-only**. The registry also defines tools that no agent uses today: `patch_releasebinding`, `create_workload`, `query_workflow_logs`, `query_http_metrics`, `get_span_details`, `list_environments`, `list_namespaces`, `list_projects` and `get_trait_schema`. No agent applies a change.

### 6.3 What each prompt makes the agent do

**RCA** (`rca_agent_prompt.j2`):

- **OpenChoreo model primer.** It explains ComponentType, Workload (with dependencies and `envBindings`), Trait, managed Resource, Environment, ComponentRelease, ReleaseBinding and ReleaseLine, and how they render into Kubernetes objects.
- **Reasoning rules:**
  - Dependencies are directed.
  - Injected config must be read, not inferred.
  - Confirm a component is down on purpose before calling it a fault.
  - The control plane shows *now* while telemetry shows *then*, so date every condition by its `lastTransitionTime`.
  - An unknown is a finding.
  - Trace the failure to its **origin**, not the victim.
- **Hard limits:**
  - Stay inside the alert's namespace, project and environment (and its release line).
  - No made-up names and no claims about the source code.
  - Recommend only against state the agent has seen.
- **Method.** It plans with `write_todos` and must not finish while any todo is open. For each component it reaches, it checks telemetry, then its own configuration, then its dependencies, recursing through the dependency chain. Managed Resources are checked through their ResourceReleaseBinding.
- **Gate before the report.** Telemetry checked, the deployed release found, dependencies investigated, every declared Resource inspected, and every ruled-out cause ruled out on alert-window evidence.
- **Output rules.** ISO 8601 timestamps, entity tags (`<comp:>`, `<proj:>`, `<env:>`, `<ns:>`, `<resource:>`) that the UI turns into links, and human-readable units.

**Remediation** (`remed_agent_prompt.j2`):

- It takes the RCA's `recommended_actions` and produces a consolidated list in which each action is either:
  - `suggested`: the text is kept word for word, or
  - `revised`: exactly one `change` on one binding.
- A `change` has these fields:
  - `target_kind`: `ReleaseBinding` or `ResourceReleaseBinding`.
  - `release_binding`: the binding name.
  - `env`: key/value pairs.
  - `files`: content of an existing mount, identified by `key` + `mount_path`.
  - `fields`: RFC 6901 pointers with scalar values only and no array indices. A `ResourceReleaseBinding` change may use only `fields` under `/spec/resourceTypeEnvironmentConfigs`; the model validator enforces this.
- Rules:
  - Fix the origin, not the symptom.
  - Read the current value first.
  - Check `get_component_release_schema` before using `fields` on a ReleaseBinding.
  - Never set an env var that comes from an `envBindings` entry.
  - Never scale a component to zero or undeploy it.
  - If the link from the change to the fix needs a hedge, keep the action `suggested`.
  - Only real values, never placeholders.
  - Cover every recommendation, and add nothing beyond them.
  - Do not apply anything.

**Chat** (`chat_agent_prompt.j2`):

- It is a request-and-response assistant limited to OpenChoreo topics. It can query telemetry but cannot take actions.
- Limits: at most 3 calls per tool, no repeated identical calls, and it does not reveal tool names to the user.
- It anchors time queries on the alert's timestamp.
- The whole stored report is placed in the system prompt as JSON (`report_context`).

### 6.4 Middleware

Middleware runs in the listed order around each model call and tool call:

- **`LoggingMiddleware`** logs:
  - per model call: a counter and its duration;
  - per tool call: name, duration and result size;
  - at the end: `tool_call_summary()` as one DEBUG JSON line.
- **`ToolErrorHandlerMiddleware`** turns a tool exception into `ToolMessage("Error: …", status="error")`, so the agent can recover instead of the run failing.
- **`OutputTransformerMiddleware`** rewrites large tool JSON into compact Markdown before the LLM sees it. On any error it passes the raw JSON through unchanged.

  | Tool | Rewritten into |
  | --- | --- |
  | `query_component_logs` | A table per component (`templates/middleware/logs.j2`) |
  | `query_resource_metrics` | numpy statistics (mean, median, p90, p95, standard deviation, coefficient of variation), z-score and greater-than-50% spike counts, usage-to-request and usage-to-limit ratios, and CPU/memory correlation (`metrics.j2`) |
  | `query_traces` | `traces.j2` |
  | `query_trace_spans` | A rebuilt parent/child span tree with depth (`trace_spans.j2`) |
  | Any other tool | `json.dumps` |

- **`TodoListMiddleware`** (LangChain, RCA only) provides the `write_todos` planning tool.
- **`SummarizationMiddleware`** (LangChain, RCA and chat) compacts history at 80% of the context window.

---

## 7. Data model

### 7.1 `RCAReport` (`src/models/rca_report.py`)

```text
RCAReport
├─ alert_context: ReportAlertContext   (alert id/name/description/severity, triggered_at, trigger_value,
│                                       source type/query/metric, condition, component, release_line,
│                                       project, environment)
├─ summary: str                        (one sentence; copied into the DB summary column)
├─ result: RootCauseIdentified | NoRootCauseIdentified   (union on "type")
│   ├─ RootCauseIdentified
│   │   ├─ root_causes[]: summary, confidence (high|medium|low), analysis,
│   │   │                 supporting_findings[]: observation, component, time_range,
│   │   │                     evidence: LogEvidence | MetricEvidence | TraceEvidence
│   │   ├─ timeline[]: timestamp, component?, event
│   │   ├─ excluded_causes[]: description, rationale
│   │   └─ recommendations: recommended_actions[], observability_recommendations[]
│   └─ NoRootCauseIdentified
│       ├─ outcome: no_anomaly_detected | insufficient_data | transient | external_dependency
│       ├─ explanation
│       └─ recommendations?   (remediation never runs on this branch)
└─ investigation_path[]: action, outcome, rationale?   (at least one step)
```

### 7.2 `RemediationResult` (`src/models/remediation_result.py`)

```text
RemediationResult.recommended_actions[]: RemediationAction
├─ description, rationale?
├─ status: suggested | revised | applied | dismissed      (the agent emits only suggested/revised)
└─ change?: ResourceChange   (only for revised)
    ├─ target_kind: ReleaseBinding (default) | ResourceReleaseBinding
    ├─ release_binding: str
    ├─ env[]:    {key, value}
    ├─ files[]:  {key, mountPath, value}     (existing mounts only)
    └─ fields[]: {jsonPointer, value: str|int|float|bool}
```

### 7.3 Action lifecycle after the report is saved

The agent never applies a change. Applying a `revised` change is presumably done by the client (the Backstage UI) through openchoreo-api. That code lives outside this repo and was not checked. The client then records the result with `PUT /api/v1/rca-agent/reports/{id}` and `{appliedIndices, dismissedIndices}`. The server allows only these moves:

```mermaid
stateDiagram-v2
  [*] --> suggested: remediation agent
  [*] --> revised: remediation agent
  revised --> applied: PUT appliedIndices
  revised --> dismissed: PUT dismissedIndices
  suggested --> dismissed: PUT dismissedIndices
```

Requests that ask for any other move are ignored. An index that appears in both lists returns 400. The report is written back only when something changed.

### 7.4 Storage (`src/clients/backend/sql_backend.py`)

There is one table, `rca_reports`, accessed through SQLAlchemy async. SQLite uses `aiosqlite` (the default, `sqlite+aiosqlite:///data/rca_reports.db`); Postgres uses `asyncpg`.

| Column | Notes |
| --- | --- |
| `report_id` (PK) | `{alert_id}_{unix_ts}` |
| `alert_id`, `status`, `summary`, `timestamp` (ISO string) | `status` ∈ `pending` / `completed` / `failed` |
| `namespace`, `project` | Names, used for authorization on single-report reads |
| `project_uid`, `environment_uid` | UIDs, used for list queries |
| `report` | The full report as a JSON text blob |

- **Indexes:** `alert_id`, `(project_uid, environment_uid)`, `(namespace, project)`, `timestamp` and `status`.
- **Writes:** `upsert_rca_report` is a dialect-specific `INSERT … ON CONFLICT(report_id) DO UPDATE`. An update never changes `timestamp`, and it changes `report` only when a report is given.
- **Reads:** `_row_to_doc` returns a document in the old OpenSearch shape (`@timestamp`, `reportId`, `resource{openchoreo.dev/...-uid}`), which the API layers expect.
- **Migration** (`report_migration.py`, run at every startup):
  1. Add any missing columns. On Postgres this uses `IF NOT EXISTS`, so several replicas starting at once do not collide.
  2. Best effort: fill in `namespace`/`project` on legacy rows by paging through openchoreo-api namespaces and projects and matching `project_uid`.
- **Backend choice:** `REPORT_BACKEND`, either `sqlite` or `postgresql`. Postgres requires `SQL_BACKEND_URI`, and the URI scheme must match the backend.

---

## 8. Chat streaming (`stream_chat`)

1. `/chat` checks the JWT, loads the report, authorizes `rcareport:view` on the report's stored project, and resolves the project scope.
2. `CHAT_AGENT.create(auth=BearerTokenAuth(user_token), context={scope, report_context})`. The chat agent calls MCP **as the user**, so the platform's own authorization applies to everything it queries.
3. `agent.astream(stream_mode="messages")`. Tool-message chunks are skipped. For AI chunks:
   - a `tool_call_chunk` produces `{"type":"tool_call","tool","activeForm","args"}`. `activeForm` comes from `TOOL_ACTIVE_FORMS`, for example "Fetching component logs...".
   - a `text` block is fed into `ChatResponseParser`. That parser reads the growing structured-output JSON with `jiter` in partial mode and emits only the new part of `message` as `{"type":"message_chunk","content"}`.
4. When the stream ends, the server sends `{"type":"actions","actions":[...]}` if there are any, then `{"type":"done","message": full}`. On an error it sends `{"type":"error","message":"... (request_id: …)"}`.

The response uses `application/x-ndjson` with no caching. If `StructuredOutputValidationError` occurs, the server logs it and keeps the streamed text.

---

## 9. Extensions (`src/extensions/`)

Operators can extend each agent without rebuilding the image. The layout is `{EXTENSIONS_DIR}/{agent_name}/`, with `EXTENSIONS_DIR` defaulting to `/etc/openchoreo/sre-agent` and `agent_name` being one of `rca`, `remediation` or `chat`:

| File | Effect |
| --- | --- |
| `mcp.json` | `{"mcpServers": {name: {type: http, url, headers?}}}`. Only HTTP/streamable-HTTP transport is supported. Headers require `https`, and `${ENV}` references are filled in from the environment. Tools are loaded with the server name as a prefix, with a 10 s discovery timeout per server; a server that fails is skipped. They appear in the prompt under "Additional Tools". |
| `skills/<dir>/SKILL.md` | YAML front matter (`name`, `description`) plus a body. Only a single `SKILL.md` file is allowed per skill directory. Skills are listed in the prompt, and a `load_skill(name)` tool returns the body. |
| `CONTEXT.md` | Text placed in the prompt as "Additional Context". A warning is logged above 8 KiB, because it is sent with every request. |

Extensions are read again each time an agent is created. A config error is logged and that agent runs with no extensions.

---

## 10. Identity, auth and authorization

| Caller to callee | Credential |
| --- | --- |
| Observer to `/analyze` | None (in-cluster only) |
| UI or portal-assistant to REST or MCP | The user's JWT. Validated against JWKS (`JWT_JWKS_URL`, `JWT_ISSUER`, `JWT_AUDIENCE`). `auth-config.yaml` maps the `groups` claim (users) or `client_id` (service accounts) to entitlements. |
| sre-agent to the authorization service (`{OPENCHOREO_API_URL}`) | The **caller's** token, sent with an `EvaluateRequest {subjectContext, resource{type: rcareport, hierarchy}, action}` |
| RCA/remediation agents to the MCP servers, and scope lookups and migration to openchoreo-api | **Service-account** OAuth2 client credentials (`OAUTH_CLIENT_ID` plus a secret or a client-assertion file) |
| Chat agent to the MCP servers | The **user's** token (`BearerTokenAuth`) |
| sre-agent to the LLM | A static API key, or an Entra ID token (`LLM_AUTH=azure`), optionally through an AI gateway |

Single-report reads authorize against the `namespace`/`project` **stored on the report row**, not against what the request claims. A row with no stored hierarchy fails closed, with 403 on REST and `FORBIDDEN` over MCP.

There are two kinds of background task:

| Started by | Mechanism | Tracked? |
| --- | --- | --- |
| REST `/analyze` | FastAPI `BackgroundTasks` | Not in `_background_tasks`, so `drain_background_tasks` does not wait for it. If the process stops, it is cancelled and its `CancelledError` handler tries to mark the report `failed`. |
| MCP `analyze_runtime_state` | `asyncio.create_task` in an empty context | Yes, in `_background_tasks`. On shutdown the server waits 30 s, cancels what is left, then waits 5 s more for the cancellations. |

---

## 11. Deployment (Helm: `openchoreo-observability-plane`, `rca.*` values)

- **Gating:** the deployment is created only when `rca.enabled: true`; the default is `false`.
- **Image:** `cr.openchoreo.dev/openchoreo/sre-agent`. It is distroless, runs as UID 12000 with Python 3.14, and starts `uvicorn src.main:app --port 8080 --proxy-headers`.
- **Configuration:**
  - The `rca-agent-config` ConfigMap holds the URLs, model, backend, OAuth client, JWT settings and `REMED_AGENT`.
  - The `rca.secretName` Secret holds `RCA_LLM_API_KEY`, `OAUTH_CLIENT_SECRET` and `SQL_BACKEND_URI` as needed.
  - The `observer-auth-config` ConfigMap is mounted at `/etc/openchoreo`, which also contains the default extensions folder.
- **`REMED_AGENT` default differs:** Helm sets `rca.remedAgent: true`, so remediation is **on** in Helm installs. The code default is `False`.
- **SQLite:** a PVC is mounted at `/app/data` (`sqliteStorageSize: 128Mi`). The chart **requires `replicas: 1`** and uses the `Recreate` strategy. Postgres allows more replicas and a `RollingUpdate`.
- **Resources:** requests of 100m CPU and 1 Gi memory, limits of 250m CPU and 1.5 Gi memory. Probes call `/health`.
- **Observer wiring:** `RCA_SERVICE_URL` and `AI_RCA_ENABLED` (`internal/observer/config/config.go`).
- **UI discovery:** the `ObservabilityPlane` / `ClusterObservabilityPlane` CR has `spec.rcaAgentURL`. openchoreo-api returns it as `rcaAgentURL`, so the UI knows where the agent is.
- **Portal assistant:** `portalAssistant.config.rcaAgentApiUrl` in the control-plane chart.

### Key settings

| Env var | Default | Meaning |
| --- | --- | --- |
| `RCA_MODEL_NAME` | `""` | `init_chat_model` id, for example `openai:gpt-…` |
| `RCA_LLM_API_KEY` / `RCA_LLM_BASE_URL` | | Provider key, or gateway URL |
| `OBSERVER_API_URL` | `http://observer:8080` | `/mcp` is appended |
| `OPENCHOREO_API_URL` | control-plane Service | REST, `/mcp`, and the authorization service |
| `REPORT_BACKEND` / `SQL_BACKEND_URI` | `sqlite` / `sqlite+aiosqlite:///data/rca_reports.db` | Report store |
| `MAX_CONCURRENT_ANALYSES` | 5 | Size of the semaphore around `run_analysis` |
| `ANALYSIS_TIMEOUT_SECONDS` | 1500 | Applied separately to the RCA stage and the remediation stage |
| `REMED_AGENT` | `False` (Helm: `true`) | Turns on the remediation stage |
| `EXTENSIONS_DIR` | `/etc/openchoreo/sre-agent` | Extensions folder |
| `CORS_ALLOWED_ORIGINS` | `""` | Comma-separated list |
| `LLM_AUTH` / `LLM_TOKEN_SCOPE` | `api_key` | Set to `azure` for Entra ID |

---

## 12. Gaps and quirks found while reading

- The README is out of date: it lists old endpoints and says the remediation agent "applies" actions. It never applies anything.
- `/analyze` has no authentication and relies on not being exposed outside the cluster.
- REST-started analyses are not tracked by `drain_background_tasks`, which tracks only MCP-started ones.
- The remediation output replaces the RCA agent's `recommended_actions`. The original list is not kept anywhere.
- One run can take up to about 2 × `ANALYSIS_TIMEOUT_SECONDS`, and all of that time is inside the semaphore.
- MCP tool discovery (`get_tools` on both servers) and the extensions read happen again for every agent creation, which means every analysis and every chat message.
- Some tools are defined in `TOOLS` but not used by any agent, including the write tools `patch_releasebinding` and `create_workload`.
- `NoRootCauseIdentified` reports never go through remediation, even when they include recommendations.
