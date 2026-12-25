# AI Support Copilot — Technical Specification and Code Guide

**Purpose:** Explain the current implementation, its architecture, and how to read each authored source file. This is a guide to the code as it exists, not a proposed redesign.

**Scope:** Python application code, tests, Azure Bicep deployment, Docker and VS Code configuration, dependency declarations, sample data, and relevant repository documentation. Generated files (`.venv`, caches, compiled files), the local SQLite database, and secret-bearing files such as `.env` and `.azure-deployment-secrets/` are intentionally excluded.

**Source references:** Line numbers refer to the current source snapshot and may change as the code evolves. The walkthrough groups related lines; together the ranges cover the authored source and configuration files in scope, including imports and setup lines.

## 1. Executive overview

AI Support Copilot is a Python 3 web API built with FastAPI. It authenticates users with Microsoft Entra ID, authorizes requests through Admin/Analyst/Reviewer app roles, retrieves relevant guidance from a small local troubleshooting catalog, asks the OpenAI Responses API for a structured cited triage, and persists the incident and actor attribution. Retrieval uses keyword overlap and priority terms, not embeddings. SQLite is the local default; PostgreSQL and Azure Cosmos DB implementations can be selected by configuration.

This is a backend/API project with a small same-origin browser dashboard served by FastAPI. It uses plain HTML, CSS, and JavaScript; there is no separate frontend runtime or build step. FastAPI also serves interactive OpenAPI documentation at `/docs`.

### Main components

| Layer | Responsibility | Main file |
|---|---|---|
| HTTP/API | Routes, request IDs, Entra sign-in, role authorization, CSRF, rate limiting, exception mapping | [`app/main.py`](../app/main.py), [`app/auth.py`](../app/auth.py) |
| Validation/contracts | Pydantic request, response, persistence, and review-history models | [`app/models.py`](../app/models.py) |
| AI integration | Curated keyword retrieval, prompt grounding, citation validation, and asynchronous OpenAI structured-output call | [`app/incident_service.py`](../app/incident_service.py), [`app/knowledge_base.py`](../app/knowledge_base.py) |
| Troubleshooting knowledge | Curated diagnostic guidance and canonical source URLs | [`data/troubleshooting_knowledge.json`](../data/troubleshooting_knowledge.json) |
| Persistence | SQLite, PostgreSQL, and Cosmos DB implementations plus backend selection | [`app/database.py`](../app/database.py) |
| Configuration | Entra, session, environment, and `.env` settings | [`app/settings.py`](../app/settings.py) |
| Request throttling | Per-user in-process sliding-window rate limiter | [`app/rate_limit.py`](../app/rate_limit.py) |
| Browser dashboard | Entra sign-in, role-aware incident analysis, history filters, review updates, CSV export | [`app/static/`](../app/static/) |
| Deployment | Azure Container Apps, Cosmos DB, managed environment | [`infra/main.bicep`](../infra/main.bicep) |
| Verification | FastAPI TestClient and Chromium dashboard tests with mocked API and temporary SQLite | [`tests/`](../tests/) |

### Architecture at a glance

```text
User
  │ Microsoft Entra OpenID Connect sign-in
  ▼
Signed HTTP-only session cookie + CSRF token
  ▼
Browser dashboard at /
  ▼
FastAPI middleware: request ID + timing + safe request log
  ▼
Route dependencies: session authentication → Entra app-role authorization → CSRF/rate-limit checks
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
4. Route dependencies validate the signed session, require the Analyst or Admin role, check the CSRF token, and enforce the per-process per-user request limit.
5. `IncidentAnalyzer` retrieves up to three relevant entries from the local curated knowledge file using keyword and priority-term overlap. The LLM receives the retrieved guidance and returns source IDs with its structured assessment.
6. The analyzer accepts only IDs from the retrieved entries, attaches their canonical titles and HTTPS URLs, forces human review, and returns the assessment.
7. The API layer saves the input and analysis using the middleware request ID as the incident's `request_id`.
8. The route returns the analysis. Middleware adds `X-Request-ID` to the response and logs method, path, status, duration, and request ID, but not request headers or incident text.

If AI analysis fails, the route maps known AI/validation failures to HTTP 502 and does not save an incident. A persistence exception is not explicitly translated by the route and therefore becomes a server error handled by the framework.

### 2.2 List incidents

`GET /api/incidents` requires a signed session and one of the Admin, Analyst, or Reviewer app roles. The route passes optional `status`, `severity`, case-insensitive substring `search`, and inclusive UTC creation-date bounds (`created_from`, `created_to`, in `YYYY-MM-DD` form) to the selected store. Matching is applied before counting and paging. If both date bounds are provided, `created_from` must not be later than `created_to`. The default page size is 100 (preserving the earlier list cap); clients can request a smaller page with `page` and `page_size`.

The response remains a JSON array for client compatibility. Pagination details are provided in `X-Total-Count`, `X-Total-Pages`, `X-Page`, and `X-Page-Size` headers. Filtered queue metrics for all matching records—not just the current page—are provided in `X-Needs-Review-Count` and `X-High-Severity-Count`. A page beyond the end returns an empty array with the same matching-result metadata.

### 2.3 Retrieve troubleshooting guidance

`KnowledgeBase` loads `data/troubleshooting_knowledge.json` and ranks entries using deterministic keyword overlap with priority-term weighting. The current corpus contains official Oracle, PostgreSQL, OpenTelemetry, and OWASP references. This is a lightweight lexical baseline, not embedding-based semantic search. The prompt treats incident text as untrusted data and asks the model to cite source IDs; the service maps only retrieved IDs to canonical catalog URLs, preventing model-invented citation links. No matching entries produce an explicit no-reference context and an empty citation list.

### 2.4 Update human review

`PATCH /api/incidents/{request_id}/review` requires a signed session, the Reviewer or Admin app role, and a CSRF token. The request contains status and optional notes; reviewer name and Entra object ID are derived from the validated session, so a caller cannot forge attribution. The store updates current review fields and appends a timestamped history entry. `resolved_at` is set for `resolved` or `closed` and cleared for other statuses in SQLite/PostgreSQL. Cosmos DB only sets it for resolved/closed updates; it does not clear an existing value when reopened.

### 2.5 Export incident CSV

The dashboard's CSV export requests every page matching the current search and filters, then creates the file in the browser. The export includes incident descriptions and review notes, so the resulting file must be treated as sensitive. Cells beginning with spreadsheet formula characters are prefixed to reduce formula-injection risk.


## 3. HTTP API contracts

| Method and path | Authentication | Request | Success response | Notable errors |
|---|---|---|---|---|
| `GET /` | None | None | Dashboard HTML | Serves the browser UI; protected API actions require a signed session |
| `GET /health` | None | None | `{"status":"ok"}` plus request ID | Does not check OpenAI or database readiness |
| `GET /auth/login` | None | None | Redirect to tenant-specific Entra sign-in | 503 if Entra configuration is incomplete |
| `GET /auth/callback` | Entra authorization response | OAuth authorization code/state | Redirect to `/` and set signed session cookie | 401 if state, token, or tenant validation fails |
| `GET /auth/me` | Signed session cookie | None | User ID, display name, email, roles, and CSRF token | 401 if not signed in or session is invalid |
| `POST /auth/logout` | Signed session cookie + CSRF | `X-CSRF-Token` header | 204; clears the application session | 401/403 |
| `POST /api/incidents/analyze` | Analyst/Admin session + CSRF; rate-limited per user | `{"description":"..."}` | `IncidentAnalysis` JSON plus request ID | 401 not signed in, 403 role/CSRF denied, 422 invalid body, 429 limited, 502 known AI failures |
| `GET /api/incidents` | Admin/Analyst/Reviewer session | Optional `status`, `severity`, `search` (up to 200 chars), `created_from`, `created_to` (inclusive UTC dates), `page` (1+), `page_size` (1–100) | Array of `IncidentRecord`; pagination and filtered queue-metric headers described above | 401/403; invalid enum, date-range, or pagination values are rejected |
| `PATCH /api/incidents/{request_id}/review` | Reviewer/Admin session + CSRF | Status and optional notes | Updated `IncidentRecord` with server-derived reviewer identity | 401/403, 404 unknown incident, 422 invalid body |

OpenAPI schema and Swagger UI are generated by FastAPI at `/openapi.json` and `/docs`.

The browser dashboard is served at `/`; its JavaScript uses the signed, HTTP-only `SameSite=Lax` session cookie automatically and keeps the CSRF token in memory only. The session contains minimal validated identity claims and app roles, not Entra access or ID tokens. State-changing calls include `X-CSRF-Token`; untrusted server-provided text is rendered with DOM `textContent` rather than interpreted as markup.

### Authentication and throttling details

- Authlib performs the tenant-specific OpenID Connect authorization-code flow and validates the returned ID-token claims. The callback also verifies the `tid` tenant claim before creating a session.
- Admin can analyze, view, and review; Analyst can analyze and view; Reviewer can view and review. Role values must be assigned as Entra application roles and appear in the validated `roles` claim.
- The signed session cookie is HTTP-only, SameSite=Lax, and eight hours long. `SESSION_COOKIE_SECURE=true` is required for HTTPS deployments. If `SESSION_SECRET` is omitted, a random process-local key is generated with a warning; sessions will be invalidated at restart, so deployments must provide a stable secret.
- Mutating routes require a CSRF token stored in the signed session and supplied in `X-CSRF-Token`; the comparison is constant-time.
- Only the analyze route has the rate-limit dependency. Listing and review are authenticated but not rate-limited by this mechanism.
- Rate-limit counters are stored in process memory, keyed by SHA-256 of the Entra object ID, and protected by a thread lock. They reset when the process restarts and are not shared across Azure replicas.
- A successful health response only confirms the HTTP application is responding; it does not prove dependencies are reachable.

## 4. Data contracts and persistence

### Pydantic models

| Model/type | Fields and constraints |
|---|---|
| `IncidentStatus` | Literal values: `new`, `reviewing`, `resolved`, `closed` |
| `IncidentSeverity` | Literal values: `low`, `medium`, `high`, `critical` |
| `IncidentRequest` | `description`: string, 1–10,000 characters |
| `IncidentAnalysis` | `category` in application/database/network/authentication/performance/other; severity; non-empty summary; cause and troubleshooting string arrays defaulting to empty; human-review flag defaults true |
| `ReviewHistoryEntry` | Status, optional reviewer display name and Entra object ID, notes, timestamp |
| `IncidentRecord` | ID, request ID, description, nested analysis, creation time and creator identity, current review fields and reviewer identity, update/resolution times, review-history array |
| `IncidentReviewRequest` | Required status; optional notes (up to 10,000 characters). Reviewer identity is not client-supplied. |

### Logical incident record

The three adapters store equivalent information in different physical representations:

```text
IncidentRecord
├── id                 database-specific numeric-like identifier
├── request_id         HTTP request/correlation ID; unique key
├── description        caller-provided incident text
├── analysis           structured AI response
├── created_at         creation timestamp
├── created_by_id/name Entra object ID and display name of analyst
├── status             new → reviewing → resolved/closed (transitions are not enforced)
├── reviewer/id        reviewer display name and Entra object ID
├── review_notes
├── updated_at
├── resolved_at
└── review_history[]   status/reviewer/id/notes/changed_at entries
```

- **SQLite:** `incidents` table; analysis and history are JSON text. Startup creates the table and applies additive column migrations, including nullable identity fields for existing records.
- **PostgreSQL:** `incidents` table; analysis/history use `JSONB`, time fields use `TIMESTAMPTZ`, ID is `BIGSERIAL`; startup adds nullable identity columns.
- **Cosmos DB:** one JSON document per incident; `/request_id` is the partition key and the document `id` is also `request_id`. `record_id` is a generated nanosecond timestamp used to populate the API model's numeric `id`; identity fields are optional for older documents.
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
| `ENTRA_TENANT_ID` | Required for Entra sign-in; tenant-specific issuer |
| `ENTRA_CLIENT_ID` | Entra app registration client ID |
| `ENTRA_CLIENT_SECRET` | Entra app registration secret; keep out of source control |
| `ENTRA_REDIRECT_URI` | Exact registered callback URL, e.g. `http://127.0.0.1:8000/auth/callback` |
| `SESSION_SECRET` | Stable random signing key; if empty, app creates a process-local key and logs a warning |
| `SESSION_COOKIE_SECURE` | `false` for local HTTP; set `true` for HTTPS |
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
4. Container App secrets for registry password, OpenAI key, Entra client secret, session signing key, and Cosmos key.
5. Application environment values pointing the app at Cosmos DB.

The template's Container App has 0.5 CPU, 1 GiB memory, 0–3 replicas, and external ingress. A minimum of zero permits scale-to-zero behavior. The template outputs the HTTPS Container App URL. The Container App uses Cosmos DB rather than the local SQLite file because its Cosmos endpoint/key environment values are populated.

The template accepts Entra tenant/client IDs, client secret, callback URI, and session key. Register the exact HTTPS callback URI before deployment and define/assign the three app roles in Entra. The template accepts image and registry parameters, but does not create an Azure Container Registry or build/push the image. It also creates a public endpoint; review network restrictions, secret rotation, and production security requirements before broad use.

## 7. Source-code walkthrough (line-oriented)

Each subsection below explains the complete authored code file by related line ranges. Imports and module-level initialization are included so the map is useful when reading the source from top to bottom.

### [`app/auth.py`](../app/auth.py) — Microsoft Entra identity and authorization

| Area | What the code does |
|---|---|
| OpenID Connect client | Creates a tenant-specific Authlib client from the Entra tenant, client ID, and client secret. |
| Session identity | Converts validated claims into a minimal user identity containing Entra object ID, display name, email, and app roles. The callback rejects invalid profiles and the API checks the signed session on every protected request. |
| Authorization | `require_roles()` enforces Admin, Analyst, and Reviewer permissions; `require_csrf_token()` uses a constant-time comparison for state-changing requests. |

### [`app/main.py`](../app/main.py) — HTTP composition and routes

| Area | What the code does |
|---|---|
| Initialization and middleware | Loads settings, installs truststore, mounts static assets, configures signed HTTP-only session middleware, and logs request IDs/timing without request bodies or headers. An unset session secret triggers a warning and a random process-local key. |
| Entra routes | `/auth/login` begins tenant-specific OIDC; `/auth/callback` verifies tenant and creates the minimal session; `/auth/me` returns the current identity and CSRF token; `/auth/logout` clears the session with CSRF protection. |
| Dependency factories | Cached factories provide settings, the analyzer, and the configured store. |
| Rate limiting | The analyze route applies the process-local sliding-window limit keyed by Entra object ID. |
| Analyze route | Requires Analyst/Admin plus CSRF, analyzes and saves the description with server-derived creator identity, and maps known OpenAI/Pydantic/runtime failures to safe HTTP errors. |
| List route | Requires any assigned app role, validates filters/pagination, delegates to the selected store, and emits pagination/metric headers. |
| Review route | Requires Reviewer/Admin plus CSRF, derives reviewer name/ID from the validated session, persists status/history, and translates missing incidents to 404. |

### [`app/static/index.html`](../app/static/index.html), [`app/static/styles.css`](../app/static/styles.css), and [`app/static/app.js`](../app/static/app.js) — browser dashboard

- `index.html` supplies the semantic page structure: Entra sign-in state, incident-description form, assessment results, queue metrics, filters, CSV export, incident cards, and review controls. Labels and live feedback regions support keyboard and assistive-technology use.
- `styles.css` provides the responsive desktop/mobile layout, role-aware display, queue search/pagination, status/severity styles, and focus states. It has no CSS framework or external font/image requests.
- `app.js` fetches the signed-in identity, keeps only the CSRF token in memory, sends same-origin cookie-authenticated requests, hides actions not granted by the user's app roles, attributes incidents to their creator/reviewer, and exports matching incidents as CSV. Dynamic content uses DOM APIs and `textContent`.

| File and lines | What the code does |
|---|---|
| `index.html` 1–12 | Declares the document language, encoding, viewport, description, page title, stylesheet, and deferred JavaScript. |
| `index.html` 14–41 | Builds the top navigation, sign-in/sign-out controls, page introduction, and human-review notice. |
| `index.html` 43–55 | Defines the initially hidden Entra sign-in panel and role guidance. |
| `index.html` 57–83 | Defines the incident description input, length limit/count, submit action, feedback region, and structured analysis result container. |
| `index.html` 85–116 | Defines matching incident totals and filtered, all-match review/severity metrics. |
| `index.html` 118–171 | Defines the role-protected history section, search/status/severity/date filters, refresh and CSV export controls, incident list, and pagination. |
| `index.html` 173–179 | Renders the footer and closes the document. |
| `styles.css` 1–184 | Defines the color/type tokens, reset, app shell, navigation, buttons, and focus/hover states. |
| `styles.css` 186–353 | Styles the hero, sign-in state, identity summary, and primary workspace columns. |
| `styles.css` 354–498 | Styles form controls, feedback messages, and the AI assessment result. |
| `styles.css` 500–628 | Styles assessment lists, queue statistics, and overview notes. |
| `styles.css` 630–797 | Styles history heading, filters, incident cards, status and severity badges. |
| `styles.css` 799–973 | Styles incident details, review history/form, empty state, footer, and screen-reader-only text. |
| `styles.css` 975–1045 | At widths up to 760px, stacks main panels and adapts history/review controls for tablets and phones. |
| `styles.css` 1047–1108 | At widths up to 440px, tightens spacing and stacks forms/details for narrow phones. |
| `app.js` 1–51 | Resolves page elements, defines page sizes/CSV fields, and tracks the current identity and CSRF token in memory. |
| `app.js` 53–97 | Provides live feedback, busy buttons, role checks, and role-aware sign-in/workspace visibility. |
| `app.js` 99–141 | Provides safe DOM construction, badges, date formatting, and list-section rendering. |
| `app.js` 143–183 | Renders the latest structured AI assessment and the audit history for an incident. |
| `app.js` 185–226 | Builds a review form without caller-editable reviewer identity and binds it to the selected incident. |
| `app.js` 227–258 | Builds each incident card, including description, category, severity, status, causes, checks, review history, and update controls. |
| `app.js` 260–302 | Renders empty states, updates queue metrics and pagination controls, and validates pagination metadata headers. |
| `app.js` 293–326 | Validates pagination metadata and builds shared search, status, severity, and UTC date-filter parameters. |
| `app.js` 327–412 | Safely encodes CSV cells and exports all matching API pages with progress and error feedback. |
| `app.js` 413–458 | Performs session-cookie authenticated same-origin JSON requests, adds CSRF headers to mutations, and translates auth/role/config/rate-limit errors into user-readable feedback. |
| `app.js` 459–514 | Loads server-side search/filter/page results, reads pagination headers, renders page metadata, and handles loading/error states. |
| `app.js` 515–546 | Validates and sends human-review changes, then refreshes the list. |
| `app.js` 547–584 | Submits incident analysis, renders its result, updates the character count, and restores button state. |
| `app.js` 585–710 | Handles Entra redirect/logout, refresh/export/filter/pagination events, and identity/session initialization. |

### [`app/models.py`](../app/models.py) — validation and API/persistence shapes

| Lines | What the code does |
|---|---|
| 1–8 | Imports `datetime`, `Literal`, and Pydantic `BaseModel`/`Field`; defines closed sets of valid review statuses and severities. |
| 10–12 | `IncidentRequest`: validates the caller's description length. |
| 14–28 | `IncidentAnalysis`: restricts category and severity; requires a non-empty summary; provides empty-list defaults for causes and steps; defaults human review to true. |
| 30–35 | `ReviewHistoryEntry`: one audit-history event with status, optional reviewer display name/object ID and notes, and timestamp. |
| 37–49 | `IncidentRecord`: complete persisted/API record with nested analysis, creator and reviewer identities, current review state, timestamps, and history. |
| 51–54 | `IncidentReviewRequest`: required valid status and bounded optional notes; caller-supplied reviewer identity is not accepted. |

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
| 92–136 | `list()` preserves the legacy list behavior by delegating to `list_page()`. The paged query applies status/severity/search predicates before counting and applying limit/offset. |
| 108–141 | `update_review()` loads the existing record, appends an ISO UTC history entry, updates current review values and timestamps, sets/clears `resolved_at` based on status, and returns the refreshed record. |
| 143–151 | `get_by_request_id()` fetches using the unique request ID or raises `LookupError`. |
| 153–168 | `_to_record()` parses stored analysis JSON and review-history JSON back into Pydantic models. |
| 170–182 | `PostgreSQLIncidentStore` constructor chooses either a complete `conninfo` URL or individual connection parameters, then initializes the database. |
| 184–206 | PostgreSQL `initialize()` creates the incidents table with JSONB/time-aware columns and adds review columns if they do not already exist. |
| 208–220 | PostgreSQL `save()` inserts a record with parameterized SQL and returns database-generated fields; absence of a returned row is treated as a runtime error. |
| 252–298 | PostgreSQL `list()` delegates to `list_page()`, which applies parameterized filters before its total-count and newest-first page queries. |
| 236–264 | PostgreSQL `update_review()` reads current history, appends an entry, updates review fields, returns the updated database row, and raises `LookupError` if no incident matches. |
| 266–279 | `get_by_request_id()` selects one row by unique ID and raises when absent. |
| 281–303 | PostgreSQL `_to_record()` handles driver output where JSONB might already be a Python value or might be string data, then maps positional columns into `IncidentRecord`. |
| 305–312 | `CosmosIncidentStore` creates a Cosmos client, creates the database if needed, and creates the container using `/request_id` as partition key. |
| 314–333 | Cosmos `save()` builds a document with IDs, generated `record_id`, incident content, serialized analysis, review defaults, and UTC creation time, then upserts it. |
| 398–456 | Cosmos `list()` delegates to `list_page()`, which counts filtered matches and uses an ordered cross-partition `OFFSET`/`LIMIT` query. |
| 342–362 | Cosmos `update_review()` reads by document/partition ID, appends review history, updates current fields/timestamp, optionally sets resolution time, replaces the document, and returns the converted record. |
| 364–381 | Cosmos `_to_record()` maps document fields to the API model and supplies defaults for optional review fields/history. |
| 383–402 | `create_incident_store()` implements the Cosmos → PostgreSQL URL → PostgreSQL host → SQLite selection order described above. |

### [`app/rate_limit.py`](../app/rate_limit.py) — process-local sliding window (37 lines)

| Lines | What the code does |
|---|---|
| 1–8 | Imports a default dictionary of timestamp queues, SHA-256, monotonic clock, and a lock. Creates shared in-process state. |
| 11–32 | `check_rate_limit()` returns zero for invalid configuration; hashes the Entra object ID rather than using it as a dictionary key; removes timestamps outside the window; returns remaining wait seconds when at capacity; otherwise records this request and allows it. The lock protects concurrent updates inside one process. |
| 35–37 | `reset_rate_limits()` clears shared state under the same lock, principally useful for tests. |

### [`app/settings.py`](../app/settings.py) — runtime settings (22 lines)

| Lines | What the code does |
|---|---|
| 1 | Imports Pydantic Settings types. |
| 4–19 | Declares OpenAI, Entra, session, rate-limit, SQLite, PostgreSQL, and Cosmos configuration fields with defaults. |
| 21–22 | Configures `.env` loading and ignores unrecognized environment variables. |

### [`app/__init__.py`](../app/__init__.py) — package marker (0 lines)

This is intentionally empty. Its presence marks `app` as a Python package for imports such as `app.main`.

### [`tests/test_main.py`](../tests/test_main.py) — behavior tests

The suite uses FastAPI's in-process `TestClient`; it does not start a network server or call OpenAI. Analyzer calls are replaced with async mocks. Each test runs against a temporary SQLite file.

| Lines | What the code does |
|---|---|
| 1–19 | Imports test utilities, app dependencies, models, and rate-limit reset helper; constructs the client and a test-only Entra identity. |
| 21–29 | Autouse fixture clears dependency overrides and rate limits, creates a temporary SQLite store for each test, installs the store override, then cleans up overrides/counters. |
| 31–36 | `configure_authentication()` overrides the authenticated-user dependency and CSRF check with a test identity and small request limit. |
| 38–42 | Confirms health returns HTTP 200 and the expected JSON. |
| 44–67 | Confirms the public dashboard and its CSS/JavaScript assets are served without API authentication. |
| 69–72 | Confirms health responses have a request ID. |
| 74–80 | Confirms a caller-provided request ID is preserved. |
| 82–100 | Confirms request logging is JSON and excludes headers and incident payload data. |
| 102–133 | Mocks the analyzer and checks a successful authenticated analyze response has structured fields and human review enabled. |
| 135–165 | Checks end-to-end within the test client that analysis is stored and then returned from the authenticated incident list. |
| 167–204 | Confirms status/severity filters are applied before the default record limit so older matching incidents still appear. |
| 206–266 | Confirms paged list results, metadata headers, filtered substring search, and literal wildcard escaping. |
| 267–277 | Confirms invalid pagination values are rejected by FastAPI. |
| 278–334 | Mocks PostgreSQL INSERT response conversion and asserts all fields used by `IncidentRecord` are returned. |
| 335–371 | Checks PostgreSQL's parameterized filters, search pattern, count query, and offset/limit query. |
| 372–412 | Checks Cosmos' filtered count query and cross-partition paginated search query. |
| 307–315 | Confirms an empty description fails Pydantic request validation with HTTP 422. |
| Auth tests | Confirm missing sessions and incorrect roles are rejected, CSRF is validated, callback tenant claims are checked, and session identity is exposed safely. |
| 336–359 | Confirms the configured limit allows two analyze requests and rejects the third with HTTP 429 and a numeric `Retry-After`. |
| 361–405 | Seeds an incident, applies review updates, verifies status/timestamp/history, checks filtering, and confirms an unknown incident returns HTTP 404. |

### [`infra/main.bicep`](../infra/main.bicep) — Azure resources (173 lines)

| Lines | What the code does |
|---|---|
| 1–19 | Targets a resource group and declares location, app/image/registry parameters, secure registry/OpenAI/Entra/session values, model, and a generated Cosmos account name. |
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
| 2 | Authlib OpenID Connect client. |
| 3 | `itsdangerous`, required by Starlette signed session cookies. |
| 4 | OpenAI Python SDK. |
| 5–14 | Pydantic Settings, dotenv, Uvicorn, HTTPX, pytest, Playwright, truststore, PostgreSQL, and Cosmos DB dependencies. |

The manifest uses version ranges rather than pinning a full lockfile.

### [`.env.example`](../.env.example) — safe configuration template (13 lines)

| Lines | What the code/config does |
|---|---|
| 1–9 | Shows OpenAI model, Entra app/client settings, redirect URI, session settings, and rate defaults. It contains no secrets. |
| 10–18 | Documents SQLite/PostgreSQL and Cosmos settings with blank credential placeholders. |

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

## 8. Operational and implementation boundaries

- **AI output is advisory:** output is model-generated, root cause is expressly unconfirmed, and the service forces human review true.
- **Incident text goes to the AI provider:** callers should use synthetic or otherwise approved data and avoid sending sensitive customer details unless the applicable privacy controls permit it.
- **Dashboard implementation:** `/` serves `app/static/index.html`; `/static/styles.css` and `/static/app.js` provide responsive styling and same-origin API interactions. No frontend packages or build tooling are required.
- **Retrieval boundary:** troubleshooting citations come from a small keyword-matched curated catalog; there is no vector search or semantic evaluation.
- **Rate limit scope:** process-local counters do not provide a coordinated limit across multiple Container App replicas.
- **Authentication boundary:** user sign-in and app roles are provided by Entra; this application does not provision users or assign directory roles. Entra app roles must be configured and assigned by an administrator.
- **Session boundary:** session cookies are signed, not encrypted. Only minimal identity claims are stored in the cookie; a stable `SESSION_SECRET` and HTTPS-only cookies are required in production.
- **No explicit state-machine validation:** status values are constrained, but transition order (for example `new` directly to `closed`) is not enforced.
- **Backend differences:** Cosmos list reads all query results before slicing to the limit; list filters occur in the API process. SQLite, PostgreSQL, and Cosmos use different ID and timestamp representations.
- **Deployment inputs:** the Bicep template expects an existing container image and registry details. It provisions the application/database resources but does not build the image or create the registry.

## 9. Local verification

From the repository root in PowerShell:

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload
```

The automated tests use fake analyzer results, a test Entra identity, and a temporary SQLite database, so they do not call OpenAI or require a real tenant. To test sign-in end to end, configure the Entra app registration and redirect URI in `.env`, then open `http://127.0.0.1:8000/`. Real AI requests require a valid `OPENAI_API_KEY` and may incur API charges.

## 10. Glossary

- **ASGI:** asynchronous Python web-server interface used by FastAPI and Uvicorn.
- **Dependency override:** FastAPI test feature that substitutes real services/settings with test instances.
- **Pydantic:** Python library that parses, validates, and serializes data structures.
- **Request ID:** correlation identifier passed in `X-Request-ID` or generated by the middleware; also used as the persisted incident request ID.
- **Structured output:** model response constrained and parsed against the `IncidentAnalysis` schema.
- **TTL:** time-to-live; Cosmos DB's configured default expiry for stored incident documents.
