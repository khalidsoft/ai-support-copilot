# AI Support Copilot — Technical Specification and Code Guide

**Purpose:** Explain the current implementation, its architecture, and how to read each authored source file. This is a guide to the code as it exists, not a proposed redesign.

**Scope:** Python application code, tests, Azure Bicep deployment, Docker and VS Code configuration, dependency declarations, sample data, and relevant repository documentation. Generated files (`.venv`, caches, compiled files), the local SQLite database, and secret-bearing files such as `.env` and `.azure-deployment-secrets/` are intentionally excluded.

**Source references:** Line numbers refer to the current source snapshot and may change as the code evolves. The walkthrough groups related lines; together the ranges cover the authored source and configuration files in scope, including imports and setup lines.

## 1. Executive overview

AI Support Copilot is a Python 3 web API built with FastAPI. It accepts a support incident description, asks the OpenAI Responses API for a structured triage, persists the description and result, and returns JSON. Review endpoints let an authenticated caller track human review status. SQLite is the local default; PostgreSQL and Azure Cosmos DB implementations can be selected by configuration.

This is a backend/API project, not a browser application. FastAPI also serves interactive OpenAPI documentation at `/docs`.

### Main components

| Layer | Responsibility | Main file |
|---|---|---|
| HTTP/API | Routes, request IDs, authentication, rate limiting, exception-to-HTTP mapping | [`app/main.py`](../app/main.py) |
| Validation/contracts | Pydantic request, response, persistence, and review-history models | [`app/models.py`](../app/models.py) |
| AI integration | Prompt and asynchronous OpenAI structured-output call | [`app/incident_service.py`](../app/incident_service.py) |
| Persistence | SQLite, PostgreSQL, and Cosmos DB implementations plus backend selection | [`app/database.py`](../app/database.py) |
| Configuration | Environment and `.env` settings | [`app/settings.py`](../app/settings.py) |
| Request throttling | In-process sliding-window rate limiter | [`app/rate_limit.py`](../app/rate_limit.py) |
| Deployment | Azure Container Apps, Cosmos DB, managed environment | [`infra/main.bicep`](../infra/main.bicep) |
| Verification | FastAPI TestClient tests with mocked AI and temporary SQLite | [`tests/test_main.py`](../tests/test_main.py) |

### Architecture at a glance

```text
Caller
  │ HTTP + X-API-Key (except public GET /health)
  ▼
FastAPI middleware: request ID + timing + safe request log
  ▼
Route dependencies: Settings → API-key check → rate-limit check (analyze only)
  ▼
Pydantic request validation
  ▼
IncidentAnalyzer ─────── HTTPS ───────► OpenAI Responses API
  │ structured IncidentAnalysis
  ▼
IncidentStore interface (selected implementation)
  ├─ SQLite (local default)
  ├─ PostgreSQL
  └─ Azure Cosmos DB (Azure template configuration)
  ▼
JSON response + X-Request-ID
```

The app is a single deployable service. The storage classes share a similar purpose but are separate concrete implementations; there is no formal repository interface or dependency-injection container beyond FastAPI's dependency functions.

## 2. Important end-to-end flows

### 2.1 Analyze and save an incident

1. A caller sends `POST /api/incidents/analyze` with a JSON `description`.
2. The middleware accepts a supplied `X-Request-ID` or creates a UUID, records a start time, and stores the ID on the request.
3. FastAPI validates the JSON against `IncidentRequest`; descriptions must contain 1–10,000 characters.
4. Route dependencies verify the configured application token and enforce the per-process request limit.
5. `IncidentAnalyzer.analyze()` checks that an OpenAI key is configured, then calls the asynchronous Responses API using the configured model and `IncidentAnalysis` as the structured output schema.
6. The API layer saves the input and analysis using the middleware request ID as the incident's `request_id`.
7. The route returns the analysis. Middleware adds `X-Request-ID` to the response and logs method, path, status, duration, and request ID, but not request headers or incident text.

If AI analysis fails, the route maps known AI/validation failures to HTTP 502 and does not save an incident. A persistence exception is not explicitly translated by the route and therefore becomes a server error handled by the framework.

### 2.2 List incidents

`GET /api/incidents` requires `X-API-Key`. The selected store returns up to its default 100 records; the route then filters the in-memory results by optional `status` and `severity` query parameters. This means those filters apply after the store's limit, not inside the database query.

### 2.3 Update human review

`PATCH /api/incidents/{request_id}/review` requires `X-API-Key`. FastAPI validates the requested status, reviewer, and optional notes. The store updates the current review fields and appends a timestamped history entry. `resolved_at` is set for `resolved` or `closed` and cleared for other statuses in SQLite/PostgreSQL. Cosmos DB only sets it for resolved/closed updates; it does not clear an existing value when reopened.

## 3. HTTP API contracts

| Method and path | Authentication | Request | Success response | Notable errors |
|---|---|---|---|---|
| `GET /health` | None | None | `{"status":"ok"}` plus request ID | Does not check OpenAI or database readiness |
| `POST /api/incidents/analyze` | `X-API-Key`; rate-limited | `{"description":"..."}` | `IncidentAnalysis` JSON plus request ID | 401 missing token, 403 wrong token, 422 invalid body, 429 limited, 502 known AI failures |
| `GET /api/incidents` | `X-API-Key` | Optional `status`, `severity` query values | Array of `IncidentRecord` | 401/403; invalid enum query values are rejected by FastAPI |
| `PATCH /api/incidents/{request_id}/review` | `X-API-Key` | `IncidentReviewRequest` JSON | Updated `IncidentRecord` | 401/403, 404 unknown incident, 422 invalid body |

OpenAPI schema and Swagger UI are generated by FastAPI at `/openapi.json` and `/docs`.

### Authentication and throttling details

- The application token is read from `API_AUTH_TOKEN` / `api_auth_token` and sent by clients in `X-API-Key`.
- A missing configured token or the known example placeholder disables protected operations with HTTP 503; a missing request header is 401; a non-matching token is 403.
- Token comparison uses `hmac.compare_digest`.
- Only the analyze route has the rate-limit dependency. Listing and review are authenticated but not rate-limited by this mechanism.
- Rate-limit counters are stored in process memory, keyed by SHA-256 of the token, and protected by a thread lock. They reset when the process restarts and are not shared across Azure replicas.
- A successful health response only confirms the HTTP application is responding; it does not prove dependencies are reachable.

## 4. Data contracts and persistence

### Pydantic models

| Model/type | Fields and constraints |
|---|---|
| `IncidentStatus` | Literal values: `new`, `reviewing`, `resolved`, `closed` |
| `IncidentSeverity` | Literal values: `low`, `medium`, `high`, `critical` |
| `IncidentRequest` | `description`: string, 1–10,000 characters |
| `IncidentAnalysis` | `category` in application/database/network/authentication/performance/other; severity; non-empty summary; cause and troubleshooting string arrays defaulting to empty; human-review flag defaults true |
| `ReviewHistoryEntry` | Status, optional reviewer and notes, timestamp |
| `IncidentRecord` | ID, request ID, description, nested analysis, creation time, current review fields, update/resolution times, review-history array |
| `IncidentReviewRequest` | Required status and reviewer (1–200 characters); optional notes (up to 10,000 characters) |

### Logical incident record

The three adapters store equivalent information in different physical representations:

```text
IncidentRecord
├── id                 database-specific numeric-like identifier
├── request_id         HTTP request/correlation ID; unique key
├── description        caller-provided incident text
├── analysis           structured AI response
├── created_at         creation timestamp
├── status             new → reviewing → resolved/closed (transitions are not enforced)
├── reviewer
├── review_notes
├── updated_at
├── resolved_at
└── review_history[]   status/reviewer/notes/changed_at entries
```

- **SQLite:** `incidents` table; analysis and history are JSON text. Startup creates the table and applies additive column migrations.
- **PostgreSQL:** `incidents` table; analysis/history use `JSONB`, time fields use `TIMESTAMPTZ`, ID is `BIGSERIAL`.
- **Cosmos DB:** one JSON document per incident; `/request_id` is the partition key and the document `id` is also `request_id`. `record_id` is a generated nanosecond timestamp used to populate the API model's numeric `id`.
- The Azure Bicep template configures a 30-day default TTL for Cosmos items. Application-created documents do not set their own TTL, so the container default applies.

### Store selection order

`create_incident_store()` chooses exactly one backend, in this order:

1. Cosmos DB if **both** `COSMOS_ENDPOINT` and `COSMOS_KEY` are non-empty.
2. PostgreSQL if `DATABASE_URL` is non-empty.
3. PostgreSQL if `DATABASE_HOST` is non-empty, using the individual host/user/password/name/ssl settings.
4. SQLite using `DATABASE_PATH`.

This ordering matters: Cosmos settings override PostgreSQL settings if both are configured. The local test fixture explicitly overrides the store to use a temporary SQLite database.

## 5. Configuration and runtime

`Settings` uses Pydantic Settings. Field names map naturally to uppercase environment variables; `.env` is read from the current working directory. Unknown variables are ignored.

| Environment variable | Default / purpose |
|---|---|
| `OPENAI_API_KEY` | Empty by default; required for real analysis |
| `OPENAI_MODEL` | `gpt-4.1-mini` |
| `API_AUTH_TOKEN` | Empty; must be set for protected API routes |
| `RATE_LIMIT_REQUESTS` | 10 requests |
| `RATE_LIMIT_WINDOW_SECONDS` | 60-second sliding window |
| `DATABASE_PATH` | `data/incidents.db` |
| `DATABASE_URL` | Optional PostgreSQL connection string; takes precedence over separate PostgreSQL fields |
| `DATABASE_HOST`, `DATABASE_USER`, `DATABASE_PASSWORD`, `DATABASE_NAME`, `DATABASE_SSLMODE` | PostgreSQL connection settings; name defaults to `incidents`, SSL mode to `require` |
| `COSMOS_ENDPOINT`, `COSMOS_KEY`, `COSMOS_DATABASE`, `COSMOS_CONTAINER` | Cosmos configuration; database/container defaults are `ai-support-copilot` and `incidents` |

`OPENAI_API_KEY` is consumed by `Settings` but is not present in `.env.example`; provide it locally as an environment variable or add it to a private, ignored `.env`. Never put actual secrets in this document, source control, or a public deployment command history.

## 6. Azure deployment architecture

The Bicep template provisions:

1. A serverless Azure Cosmos DB account, SQL database, and `incidents` container.
2. An Azure Container Apps managed environment.
3. A public-ingress Container App that runs the supplied image on port 8000.
4. Container App secrets for registry password, OpenAI key, application token, and Cosmos key.
5. Application environment values pointing the app at Cosmos DB.

The template's Container App has 0.5 CPU, 1 GiB memory, 0–3 replicas, and external ingress. A minimum of zero permits scale-to-zero behavior. The template outputs the HTTPS Container App URL. The Container App uses Cosmos DB rather than the local SQLite file because its Cosmos endpoint/key environment values are populated.

The template accepts image and registry parameters, but does not create an Azure Container Registry or build/push the image. Those are deployment prerequisites handled separately. It also creates a public endpoint; a valid API token is therefore important, and this template by itself should not be mistaken for a complete production security configuration.

## 7. Source-code walkthrough (line-oriented)

Each subsection below explains the complete authored code file by related line ranges. Imports and module-level initialization are included so the map is useful when reading the source from top to bottom.

### [`app/main.py`](../app/main.py) — HTTP composition and routes (181 lines)

| Lines | What the code does |
|---|---|
| 1–30 | Imports FastAPI, OpenAI error types, Pydantic validation, truststore, application components, and settings. `inject_into_ssl()` installs the system trust store into SSL handling. Creates the FastAPI app, API-key header parser, and logger; adds a stream handler only if one is not already attached. |
| 32–60 | `add_request_id` middleware preserves an inbound `X-Request-ID` or creates a UUID, saves it on request state, and measures elapsed time. It logs a JSON event in `finally`, marking unhandled exceptions as status 500. When a response exists, it adds the request ID header. It deliberately omits request body and headers from logs. |
| 62–66 | `get_settings()` is an `lru_cache`-backed factory; settings are loaded once per process. |
| 68–72 | `get_analyzer()` lazily constructs and caches `IncidentAnalyzer` from the configured OpenAI key and model. |
| 74–76 | `get_incident_store()` lazily chooses and caches the configured storage adapter. |
| 78–88 | `require_api_key()` rejects missing/unusable server token configuration with 503, missing client header with 401, and invalid token with 403. Uses constant-time comparison for the supplied token. |
| 90–108 | `enforce_rate_limit()` calls the shared in-memory limiter using configured request/window values. If limited, raises 429 with a `Retry-After` header. The route determines where this dependency is applied. |
| 110–113 | Public `GET /health` returns the fixed status object. It does not probe downstream services. |
| 115–144 | `POST /api/incidents/analyze` declares the `IncidentAnalysis` response contract, authentication/rate-limit dependencies, and injected analyzer/store. It calls AI, saves the result with the request ID and original description, and returns the structured analysis. Specific OpenAI/Pydantic/runtime failures become HTTP 502 with user-safe details. |
| 146–162 | Authenticated `GET /api/incidents` requests records from the selected store and applies optional status and severity filters in Python. `IncidentStatus`/`IncidentSeverity` type aliases drive validation of query values. |
| 164–181 | Authenticated review PATCH route validates the review body, calls `update_review`, translates missing incidents (and Cosmos SDK exceptions whose class name contains `NotFound`) to 404, and re-raises other failures. |

### [`app/models.py`](../app/models.py) — validation and API/persistence shapes (54 lines)

| Lines | What the code does |
|---|---|
| 1–8 | Imports `datetime`, `Literal`, and Pydantic `BaseModel`/`Field`; defines closed sets of valid review statuses and severities. |
| 10–12 | `IncidentRequest`: validates the caller's description length. |
| 14–28 | `IncidentAnalysis`: restricts category and severity; requires a non-empty summary; provides empty-list defaults for causes and steps; defaults human review to true. |
| 30–35 | `ReviewHistoryEntry`: one audit-history event with status, optional reviewer/notes, and timestamp. |
| 37–49 | `IncidentRecord`: complete persisted/API record with nested analysis, current review state, timestamps, and history. |
| 51–54 | `IncidentReviewRequest`: required valid status and reviewer, plus bounded optional notes. |

### [`app/incident_service.py`](../app/incident_service.py) — OpenAI adapter (36 lines)

| Lines | What the code does |
|---|---|
| 1–3 | Imports the asynchronous OpenAI client and response model. |
| 6–11 | Defines the system prompt. It asks for concise triage, makes clear the root cause is not confirmed, requires safe/non-destructive diagnostics, and requires human review. |
| 14–19 | `IncidentAnalyzer.__init__` stores the real API key and model and constructs `AsyncOpenAI`. If no key was passed, it uses a placeholder only to permit client construction; the actual request path rejects missing configuration first. |
| 21–36 | `analyze()` checks for empty/example keys, calls `responses.parse()` with system and user messages and the Pydantic output class, rejects absent parsed output, forcibly sets `requires_human_review=True`, and returns the validated result. |

### [`app/database.py`](../app/database.py) — persistence adapters (402 lines)

| Lines | What the code does |
|---|---|
| 1–10 | Imports SQLite/JSON/time/path helpers, PostgreSQL `psycopg`, Azure Cosmos client/partition-key types, and Pydantic record models. |
| 12–17 | `IncidentStore` is the SQLite implementation. Constructor stores the file path, creates its parent directory, and initializes schema. |
| 19–30 | `_connect()` is a context manager: opens SQLite with a 30-second timeout, returns named-column rows, applies a busy timeout, commits on success, rolls back and re-raises on error, and always closes. |
| 32–59 | `initialize()` creates the base `incidents` table if absent, inspects existing columns, and adds review-related fields for an older schema. This is a simple additive migration mechanism. |
| 61–76 | `save()` inserts request ID, description, serialized analysis, and current database time; fetches the inserted row and converts it to the API model. |
| 78–86 | `get_by_id()` loads by numeric SQLite ID or raises `LookupError`. |
| 88–106 | `list()` loads newest records, optionally filtering by status, with a default limit of 100. |
| 108–141 | `update_review()` loads the existing record, appends an ISO UTC history entry, updates current review values and timestamps, sets/clears `resolved_at` based on status, and returns the refreshed record. |
| 143–151 | `get_by_request_id()` fetches using the unique request ID or raises `LookupError`. |
| 153–168 | `_to_record()` parses stored analysis JSON and review-history JSON back into Pydantic models. |
| 170–182 | `PostgreSQLIncidentStore` constructor chooses either a complete `conninfo` URL or individual connection parameters, then initializes the database. |
| 184–206 | PostgreSQL `initialize()` creates the incidents table with JSONB/time-aware columns and adds review columns if they do not already exist. |
| 208–220 | PostgreSQL `save()` inserts a record with parameterized SQL and returns database-generated fields; absence of a returned row is treated as a runtime error. |
| 222–234 | PostgreSQL `list()` reads up to the requested limit, newest first. |
| 236–264 | PostgreSQL `update_review()` reads current history, appends an entry, updates review fields, returns the updated database row, and raises `LookupError` if no incident matches. |
| 266–279 | `get_by_request_id()` selects one row by unique ID and raises when absent. |
| 281–303 | PostgreSQL `_to_record()` handles driver output where JSONB might already be a Python value or might be string data, then maps positional columns into `IncidentRecord`. |
| 305–312 | `CosmosIncidentStore` creates a Cosmos client, creates the database if needed, and creates the container using `/request_id` as partition key. |
| 314–333 | Cosmos `save()` builds a document with IDs, generated `record_id`, incident content, serialized analysis, review defaults, and UTC creation time, then upserts it. |
| 335–340 | Cosmos `list()` runs a cross-partition ordered query and takes at most the requested number of records. |
| 342–362 | Cosmos `update_review()` reads by document/partition ID, appends review history, updates current fields/timestamp, optionally sets resolution time, replaces the document, and returns the converted record. |
| 364–381 | Cosmos `_to_record()` maps document fields to the API model and supplies defaults for optional review fields/history. |
| 383–402 | `create_incident_store()` implements the Cosmos → PostgreSQL URL → PostgreSQL host → SQLite selection order described above. |

### [`app/rate_limit.py`](../app/rate_limit.py) — process-local sliding window (37 lines)

| Lines | What the code does |
|---|---|
| 1–8 | Imports a default dictionary of timestamp queues, SHA-256, monotonic clock, and a lock. Creates shared in-process state. |
| 11–32 | `check_rate_limit()` returns zero for invalid configuration; hashes the API token rather than using it as a dictionary key; removes timestamps outside the window; returns remaining wait seconds when at capacity; otherwise records this request and allows it. The lock protects concurrent updates inside one process. |
| 35–37 | `reset_rate_limits()` clears shared state under the same lock, principally useful for tests. |

### [`app/settings.py`](../app/settings.py) — runtime settings (22 lines)

| Lines | What the code does |
|---|---|
| 1 | Imports Pydantic Settings types. |
| 4–19 | Declares all OpenAI, API-auth, rate-limit, SQLite, PostgreSQL, and Cosmos configuration fields with defaults. |
| 21–22 | Configures `.env` loading and ignores unrecognized environment variables. |

### [`app/__init__.py`](../app/__init__.py) — package marker (0 lines)

This is intentionally empty. Its presence marks `app` as a Python package for imports such as `app.main`.

### [`tests/test_main.py`](../tests/test_main.py) — behavior tests (239 lines)

The suite uses FastAPI's in-process `TestClient`; it does not start a network server or call OpenAI. Analyzer calls are replaced with async mocks. Each test runs against a temporary SQLite file.

| Lines | What the code does |
|---|---|
| 1–17 | Imports test utilities, app dependencies, models, and rate-limit reset helper; constructs the client and a fixed test-only token. |
| 19–27 | Autouse fixture clears dependency overrides and rate limits, creates a temporary SQLite store for each test, installs the store override, then cleans up overrides/counters. |
| 29–34 | `configure_authentication()` overrides settings with a test API token and a small request limit. |
| 37–41 | Confirms health returns HTTP 200 and the expected JSON. |
| 43–46 | Confirms health responses have a request ID. |
| 48–54 | Confirms a caller-provided request ID is preserved. |
| 56–74 | Confirms request logging is JSON and excludes headers and incident payload data. |
| 76–107 | Mocks the analyzer and checks a successful authenticated analyze response has structured fields and human review enabled. |
| 109–139 | Checks end-to-end within the test client that analysis is stored and then returned from the authenticated incident list. |
| 141–149 | Confirms an empty description fails Pydantic request validation with HTTP 422. |
| 151–158 | Confirms a missing API token returns HTTP 401. |
| 160–167 | Confirms a wrong API token returns HTTP 403. |
| 170–193 | Confirms the configured limit allows two analyze requests and rejects the third with HTTP 429 and a numeric `Retry-After`. |
| 195–230 | Seeds an incident, applies two review updates, verifies resolved status/timestamp/history, and checks server-side response filtering by status and severity. |
| 232–239 | Confirms reviewing an unknown incident returns HTTP 404. |

### [`infra/main.bicep`](../infra/main.bicep) — Azure resources (173 lines)

| Lines | What the code does |
|---|---|
| 1–15 | Targets a resource group and declares location, app/image/registry parameters, secure registry/OpenAI/API-token values, model, and a generated Cosmos account name. |
| 17–39 | Defines a Cosmos DB account using the serverless capability, session consistency, and one configured region. |
| 41–49 | Creates the SQL database. |
| 51–66 | Creates the `incidents` container with `/request_id` hash partition key and a 2,592,000-second (30-day) default TTL. |
| 68–74 | Creates the Container Apps managed environment. |
| 74 | Reads the Cosmos primary master key for wiring into the Container App secret configuration. |
| 76–171 | Creates the Container App, configures registry credentials by secret reference, enables external ingress on port 8000, defines secret values, sets container resources/environment variables, and configures 0–3 replicas. Cosmos settings make the runtime select `CosmosIncidentStore`. |
| 173 | Outputs the HTTPS URL derived from the Container App ingress FQDN. |

### [`Dockerfile`](../Dockerfile) — container image (16 lines)

| Lines | What the code does |
|---|---|
| 1 | Uses the Python 3.13 slim base image. |
| 3–4 | Disables bytecode files and enables unbuffered Python output for container logs. |
| 6 | Sets `/app` as the working directory. |
| 8–9 | Copies the dependency manifest and installs Python packages without retaining pip's download cache. |
| 11–12 | Copies application source and sample/database data directory into the image. |
| 14 | Documents the application port. |
| 16 | Starts Uvicorn bound to all container interfaces on port 8000. |

### [`requirements.txt`](../requirements.txt) — Python dependencies (10 lines)

| Lines | Dependency purpose |
|---|---|
| 1 | FastAPI web framework. |
| 2 | OpenAI Python SDK. |
| 3 | Pydantic Settings for environment configuration. |
| 4 | `.env` file parsing support. |
| 5 | Uvicorn ASGI server and standard extras. |
| 6 | HTTPX, used by FastAPI's TestClient stack. |
| 7 | Pytest test runner. |
| 8 | System certificate-store integration. |
| 9 | Psycopg 3 PostgreSQL driver with binary distribution. |
| 10 | Azure Cosmos DB SDK. |

The manifest uses version ranges rather than pinning a full lockfile.

### [`.env.example`](../.env.example) — safe configuration template (13 lines)

| Lines | What the code/config does |
|---|---|
| 1–4 | Shows OpenAI model, placeholder API token, and request/window rate defaults. It does not contain `OPENAI_API_KEY`. |
| 5–10 | Documents SQLite path and PostgreSQL host/user/password/database variables; database credentials are blank placeholders. |
| 11–13 | Documents Cosmos endpoint/key placeholders and default database/container names. |

Do not copy a real credential into this tracked template.

### [`.gitignore`](../.gitignore) and [`.dockerignore`](../.dockerignore)

| File and lines | What is excluded |
|---|---|
| `.gitignore` 1–8 | Virtual environment, `.env`, Python caches/bytecode, pytest cache, VS Code logs, local `data/*.db`, and `.azure-deployment-secrets/` from source control. |
| `.dockerignore` 1–9 | `.env`, virtual environment, Git metadata, `.gitignore`, Python caches/bytecode, and logs from the Docker build context. |

### [`.vscode/launch.json`](../.vscode/launch.json) and [`.vscode/settings.json`](../.vscode/settings.json)

| File and lines | What the configuration does |
|---|---|
| `launch.json` 1–17 | Defines a VS Code `debugpy` launch for Uvicorn, targets `app.main:app`, uses the workspace as working directory, enables template debugging, and sets `PYTHONPATH`. |
| `settings.json` 1–10 | Selects the workspace `.venv` interpreter, enables pytest and disables unittest discovery, points test discovery at `tests`, selects the environment manager, and enables terminal environment-file use. |

### [`data/sample_incidents.json`](../data/sample_incidents.json) — synthetic examples (17 lines)

| Lines | What the data contains |
|---|---|
| 1–17 | A JSON array of five synthetic incident descriptions: database connectivity, SSO session, slow reporting dashboard, intermittent payment connection resets, and a worker not processing jobs. This file is sample input data; no route currently loads it automatically. |

### [`README.md`](../README.md) — user guide (177 lines)

| Lines | What the documentation covers |
|---|---|
| 1–16 | Product overview and claimed included features. |
| 18–45 | Prerequisites and Windows virtual-environment/install instructions. |
| 47–78 | Local app startup, Swagger usage, and an example analyze request. |
| 80–85 | Pytest command. |
| 87–110 | Docker build and local run instructions. |
| 112–125 | High-level request flow. |
| 127–137 | Security/privacy guidance. |
| 139–151 | Troubleshooting table. |
| 153–164 | Portfolio roadmap and suggested evaluation metrics. |
| 166–177 | GitHub publishing guidance. |

**Documentation drift to know about:** README lines 127–137 state that the service has no authentication or rate limiting and does not store incidents. Those statements do not describe the current implementation: the protected routes require an API token, analyze requests are rate-limited, and analyze results are persisted using the selected store. The health endpoint is public, and the health check does not test dependency connectivity. Read the source and this specification as authoritative until the README is updated.

## 8. Operational and implementation boundaries

- **AI output is advisory:** output is model-generated, root cause is expressly unconfirmed, and the service forces human review true.
- **Incident text goes to the AI provider:** callers should use synthetic or otherwise approved data and avoid sending sensitive customer details unless the applicable privacy controls permit it.
- **No browser UI:** `/docs` is interactive API documentation, not a custom end-user application.
- **No retrieval/citations:** sample incidents are not used in inference; no vector search or knowledge-base citations exist in this implementation.
- **Rate limit scope:** process-local counters do not provide a coordinated limit across multiple Container App replicas.
- **Authentication scope:** a shared static API token is used; there are no users, roles, or per-incident authorization rules.
- **No explicit state-machine validation:** status values are constrained, but transition order (for example `new` directly to `closed`) is not enforced.
- **Backend differences:** Cosmos list reads all query results before slicing to the limit; list filters occur in the API process. SQLite, PostgreSQL, and Cosmos use different ID and timestamp representations.
- **Deployment inputs:** the Bicep template expects an existing container image and registry details. It provisions the application/database resources but does not build the image or create the registry.

## 9. Local verification

From the repository root in PowerShell:

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload
```

The automated tests use fake analyzer results and a temporary SQLite database, so they do not call OpenAI or require a real API token. To exercise a real AI request, run the app with a valid `OPENAI_API_KEY` and a private `API_AUTH_TOKEN`, then use `http://127.0.0.1:8000/docs`. Real AI requests may incur API charges.

## 10. Glossary

- **ASGI:** asynchronous Python web-server interface used by FastAPI and Uvicorn.
- **Dependency override:** FastAPI test feature that substitutes real services/settings with test instances.
- **Pydantic:** Python library that parses, validates, and serializes data structures.
- **Request ID:** correlation identifier passed in `X-Request-ID` or generated by the middleware; also used as the persisted incident request ID.
- **Structured output:** model response constrained and parsed against the `IncidentAnalysis` schema.
- **TTL:** time-to-live; Cosmos DB's configured default expiry for stored incident documents.
