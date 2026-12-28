# foundry-enterprise-rag-agent

A FastAPI service wrapping a Microsoft Foundry 2.x agent (`azure-ai-projects`) backed by mandatory read-only Azure AI Search hybrid retrieval and a custom read-only Azure SQL FastMCP server (`mcp_servers/azure_sql_server.py`) over Streamable HTTP. Input and output run through `src/safety.py` (local prompt-injection pre-filter, output PII redaction, and opt-in direct Azure Content Safety API scoring).

## Architecture

```mermaid
flowchart LR
    Client["HTTP Client"] -->|POST /ask| API["FastAPI (src/app.py)"]
    API --> InGuard["Input Guardrails (src/safety.py)"]
    InGuard -->|blocked| BlockResp["200 OK blocked=true"]
    InGuard -->|allowed| Agent["Foundry Agent Client (src/agent.py)"]
    Agent --> Search["Azure AI Search (vector_simple_hybrid)"]
    Agent -->|Streamable HTTP| MCP["SQL MCP Server (mcp_servers/azure_sql_server.py)"]
    MCP --> SQL["Azure SQL (SELECT-only)"]
    Agent --> OutGuard["Output Guardrails (src/safety.py)"]
    OutGuard --> Resp["200 OK Answer + conversation_id"]
```

## Key Engineering Decisions

- **Streamable HTTP instead of `stdio` for the SQL MCP server:** Foundry Agent Service runs remotely in Azure and `MCPTool` requires a network endpoint (`server_url`, `connector_id`, or `tunnel_id`), so it cannot spawn a local `stdio` subprocess. `mcp_servers/azure_sql_server.py` runs FastMCP with `transport="streamable-http"` and has its own `mcp_servers/Dockerfile` (Debian 12 + `msodbcsql18`) for Azure Container Apps deployment.
- **Mandatory AI Search and MCP connections with single discovery pass:** `_resolve_connections()` requires both connections and calls `project.connections.list()` at most once when IDs/URLs are missing from env vars (zero calls when all three are explicit). No subscription IDs, gateway URLs, or index names are hardcoded.
- **Defense-in-depth safety without double-scoring Foundry:** Microsoft Foundry Guardrails already use Azure AI Content Safety (harm scoring + Prompt Shields at input and tool-response boundaries). `src/safety.py` always runs the fast local prompt-injection pre-filter and output PII redaction (important because the SQL server allows reads on `customers.email`). Direct `ContentSafetyClient` calls are opt-in via env vars so deployments already protected by Foundry policies do not pay for duplicate scoring.
- **Read-only SQL hardening:** `insert_record` was removed; `query_database` enforces `SELECT`-only statements, blocks comments/stacked queries/`UNION`/`INTO`/`WITH`, validates table names (including comma-joins and `dbo`-only schemas), and injects/clamps `TOP 100` case-insensitively. `get_schema` uses parameterized SQL. Regex checks are paired with the requirement to use a read-only SQL login scoped to `products`, `customers`, and `orders`.
- **Separate `mcp` optional extra and lazy agent binding:** `fastmcp` and `pyodbc` live under the `mcp` extra so the FastAPI container stays slim. `src/app.py` binds the Foundry agent once on the first `/ask` request instead of per request or at import time.

## Quickstart

Run linting and all mocked tests locally without Azure credentials or SQL Server:

```bash
uv sync --frozen --extra dev --extra mcp
uv run ruff check .
uv run pytest -v
```

Run the SQL MCP server (requires ODBC Driver 18 and `AZURE_SQL_*` vars in `.env`):

```bash
uv run python mcp_servers/azure_sql_server.py
```

Run the API locally (requires `az login` or Managed Identity plus an existing Foundry project, AI Search index, and reachable SQL MCP endpoint):

```bash
cp .env.example .env
# set FOUNDRY_PROJECT_ENDPOINT, AI_SEARCH_INDEX_NAME, and MCP_SERVER_URL in .env
uv run uvicorn app:app --app-dir src --host 0.0.0.0 --port 8000
```

Send a query (pass the returned `conversation_id` on follow-up requests for multi-turn context):

```bash
curl -X POST http://localhost:8000/ask \
  -H "Content-Type: application/json" \
  -d '{"query": "Check the products table schema and summarize our AKS troubleshooting runbook."}'
```

## Evaluation / Limitations

- Document Intelligence PDF parsing/ingestion and APIM AI Gateway policies are intentionally excluded from this repository.
- Built-in Foundry guardrails (Content Safety harm thresholds, Prompt Shields UPIA/XPIA, and Azure AI Language PII) must be enabled in the Foundry deployment policy; Python code alone cannot prove portal-side policy state. Local regex checks are only a lightweight fallback and do not replace Prompt Shields or NER-based PII detection.
- SQL validation in `azure_sql_server.py` is defense-in-depth, not a substitute for least-privilege read-only SQL credentials.
- No RAG accuracy/groundedness benchmark dataset is included; `pytest` validates guardrails, SQL checks, Foundry tool wiring, connection resolution, and FastAPI routes using mocks.
- `azure-pipelines.yml` uses parameterized placeholders for ACR, service connections, Container Apps, and approver emails. Docker was not available locally when this repo was built.
