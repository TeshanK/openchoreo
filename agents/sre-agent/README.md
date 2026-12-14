# RCA Agent for OpenChoreo

An autonomous Root Cause Analysis agent that investigates alerts using observability data and LLMs.

## Architecture

### Overview

The RCA agent receives alerts via a REST API, then uses a **ReAct (Reasoning + Acting)** loop to investigate by querying observability data through MCP servers. It produces a structured RCA report with root causes, evidence, and recommendations.

When the experimental auto-remediation feature is enabled, a remediation agent runs after the RCA agent to review, revise, and apply recommended actions.

### MCP Integration

The agent connects to two MCP (Model Context Protocol) servers:
- **Observability MCP** – provides tools for traces, logs, and metrics
- **OpenChoreo MCP** – provides tools for projects, environments, and components

Only a whitelisted set of read-only tools are exposed to the agent, preventing unintended modifications and limiting scope to investigation.

### Middleware

Output middleware intercepts tool responses and transforms raw data before it reaches the LLM — computing metric statistics, detecting anomalies, building trace hierarchies, and grouping logs by component.

### API

| Endpoint | Description |
|----------|-------------|
| `POST /api/v1/agent/rca` | Queue an RCA analysis as a background task |
| `POST /api/v1/agent/chat` | Streaming chat for follow-up questions about a report |
| `GET /api/v1/rca-reports/projects/{id}` | List reports by project |
| `GET /api/v1/rca-reports/alerts/{id}` | Get a report by alert |

## Local Development

The following instructions are for local development. For deploying on OpenChoreo, refer docs.

### Prerequisites

- **[uv](https://docs.astral.sh/uv/)** package manager
- **LLM API access** - We recommend the latest models from OpenAI or Anthropic for best results
- **OpenSearch cluster** - Port-forward the OpenSearch service to your local machine
- **MCP servers** - Port-forward both the OpenChoreo MCP server and OpenChoreo Observability MCP server to your local machine

### Configuration

| Variable | Description |
|----------|-------------|
| `RCA_LLM_API_KEY` | API key for your LLM provider |
| `RCA_MODEL_NAME` | Model name to use for analysis |
| `OPENSEARCH_ADDRESS` | OpenSearch cluster address |
| `OPENSEARCH_USERNAME` | OpenSearch username |
| `OPENSEARCH_PASSWORD` | OpenSearch password |
| `CONTROL_PLANE_URL` | OpenChoreo control plane URL (MCP URL derived from this) |
| `OBSERVER_MCP_URL` | OpenChoreo Observability MCP server URL |
| `REMED_AGENT` | Enable remediation agent (default: false) |

### Incident memory (Optional)

Engineers' Outcomes on RCA reports are kept per project, and later investigations search them for the same failure. The Helm chart sets these from `rca.memory.*`, except `MEMORY_DB_URL` and `MEMORY_EMBEDDING_API_KEY`, which go in the Secret named by `rca.secretName`.

| Variable | Description |
|----------|-------------|
| `MEMORY_ENABLED` | Enable incident memory (default: false) |
| `MEMORY_RECORD` | Record Outcomes; when false, memory is only searched (default: true) |
| `MEMORY_TOP_K` | How many Hints a search returns (default: 3) |
| `MEMORY_DB_URL` | Database to keep memory in, e.g. `postgresql+asyncpg://…` (default: the report database, `SQL_BACKEND_URI`) |
| `MEMORY_EMBEDDING_MODEL` | Embedding model for searching by meaning (default: none, search by alert rule, component and Origin only) |
| `MEMORY_EMBEDDING_BASE_URL` | OpenAI-compatible embeddings endpoint (default: `RCA_LLM_BASE_URL`) |
| `MEMORY_EMBEDDING_API_KEY` | API key for that endpoint (default: `RCA_LLM_API_KEY`) |

On Postgres, embeddings are compared in the database when the [pgvector](https://github.com/pgvector/pgvector) extension can be used. The agent runs `CREATE EXTENSION IF NOT EXISTS vector` when it first creates its tables; usually only a superuser may, so have an administrator run it beforehand. Without pgvector the agent logs a warning, stores embeddings as blobs and compares them itself, with the same results. Tables keep the kind of storage they were created with: installing pgvector later doesn't convert them.

### Authentication (Optional)

If authentication is enabled, create an OAuth2 client credentials grant and configure:

| Variable | Description |
|----------|-------------|
| `OAUTH_TOKEN_URL` | OAuth2 token endpoint URL |
| `OAUTH_CLIENT_ID` | OAuth2 client ID |
| `OAUTH_CLIENT_SECRET` | OAuth2 client secret |

### Setup

Install dependencies:

```bash
uv sync
```

Run the development server:

```bash
fastapi dev src/main.py
```

### Tests

```bash
uv run --group dev pytest
```

The incident memory tests also run on Postgres, with and without pgvector, when `MEMORY_TEST_POSTGRES_URL` names a server that has it:

```bash
docker run -d --rm --name memory-test-db -e POSTGRES_PASSWORD=test -p 127.0.0.1:55432:5432 pgvector/pgvector:pg17
MEMORY_TEST_POSTGRES_URL=postgresql+asyncpg://postgres:test@127.0.0.1:55432/postgres uv run --group dev pytest
```
