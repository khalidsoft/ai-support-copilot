# AI Support Copilot

A portfolio-ready **first milestone** of an enterprise AI incident-triage assistant built with **Python, FastAPI, Pydantic, and the OpenAI Responses API**.

The service asks an LLM for a structured incident analysis and lets the model decide whether local evidence would help. It can call up to three read-only tools that search synthetic runbooks and sample logs, then returns an incident category, severity, tentative causes, suggested diagnostic steps, and evidence excerpts. It **does not** verify the root cause or automatically perform actions. Every incident requires human review.

## What is included

- `POST /api/incidents/analyze` — LLM-based incident analysis using structured output
- `GET /health` — local health check
- `data/troubleshooting_knowledge.json` — curated Oracle, PostgreSQL, OpenTelemetry, and OWASP guidance with source links
- `data/sample_logs.json` — synthetic application log excerpts available to the local search tool
- `data/logs/` — optional synthetic `.log` files an analyst can select for bounded local excerpt search
- `GET /api/incidents` — role-protected incident history, with search, status/severity/date filters, pagination, and filtered queue metrics
- `PATCH /api/incidents/{request_id}/review` — Reviewer/Admin-only human-review updates with trusted identity attribution
- Microsoft Entra ID sign-in with Admin, Analyst, and Reviewer app roles; signed, HTTP-only sessions and CSRF protection
- Browser dashboard at `/` — analyze incidents, search/filter/page through history, update reviews, and export matching incidents to CSV
- Pydantic input and output validation, including validated citation links
- `.env.example` for local configuration (real `.env` excluded by Git)
- VS Code debugging configuration, Python extensions, and test discovery
- Mocked pytest tests; tests do **not** require an Entra tenant or call OpenAI
- Five synthetic incidents in `data/sample_incidents.json`
- SQLite by default, with optional PostgreSQL and Azure Cosmos DB backends

## Prerequisites

- Python **3.11 or newer**
- VS Code with the Python extension
- An OpenAI API key and available API credits for real AI requests. ChatGPT subscription and API billing are separate.

## Install — Windows PowerShell

Open this folder in VS Code, then open **Terminal → New Terminal** and run:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
```

If PowerShell blocks activation, use the virtual environment's Python directly:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Then create `.env` by copying `.env.example` (if you have not already done so). **Edit `.env` and add your actual OpenAI API key**. Keep it local and private. You can change `OPENAI_MODEL` to another model that supports structured output and is enabled for your API account.

Microsoft Entra sign-in is enabled by default. For local development without authentication, set `AUTH_ENABLED=false` in `.env`. The app will use a shared `Local User` Admin identity; this bypasses access control and must only be used on localhost. Set `AUTH_ENABLED=true` to restore Entra sign-in.

Register a single-tenant Microsoft Entra application and add the dashboard callback URL (`http://127.0.0.1:8000/auth/callback`) as a **Web** redirect URI. Create a client secret and configure `ENTRA_TENANT_ID`, `ENTRA_CLIENT_ID`, `ENTRA_CLIENT_SECRET`, and `ENTRA_REDIRECT_URI` in `.env`. Define and assign these application roles in the app registration:

| Role value | Permissions                                 |
| ---------- | ------------------------------------------- |
| `Admin`    | Analyze, view incidents, and update reviews |
| `Analyst`  | Analyze incidents and view the queue        |
| `Reviewer` | View the queue and update reviews           |

Generate a long random `SESSION_SECRET` (for example, `python -c "import secrets; print(secrets.token_urlsafe(48))"`). Keep the secret local and set `SESSION_COOKIE_SECURE=true` when serving the app over HTTPS.

The incident endpoint is limited to 10 requests per 60-second window by default. Change `RATE_LIMIT_REQUESTS` and `RATE_LIMIT_WINDOW_SECONDS` in `.env` to adjust the local limits. A blocked request returns HTTP 429 and a `Retry-After` header.

**Select interpreter in VS Code:** `Ctrl+Shift+P` → **Python: Select Interpreter** → choose `.venv`.

## Run the application

From the project root:

```powershell
python -m uvicorn app.main:app --reload
```

Or press **F5** and select **FastAPI: Debug AI Support Copilot** (debug mode, no auto-reload).

Open the API documentation: **http://127.0.0.1:8000/docs**

Check health: **http://127.0.0.1:8000/health**

Open the dashboard at **http://127.0.0.1:8000/** and choose **Sign in**. Analysts and Admins can analyze incidents; Reviewers and Admins can update review status. Authenticated activity is attributed to the Entra user, not a caller-entered name. Use **Created from** and **Created through** to filter by an inclusive UTC date range; these filters also apply to queue totals and CSV exports. **Export CSV** downloads every incident matching the current search and filters across all pages.

For API testing, sign in through the browser first so the same-origin session cookie is established, then use the dashboard or an HTTP client that preserves cookies and sends the CSRF token returned by `GET /auth/me`. The analysis API no longer accepts a shared `X-API-Key`. To search an optional log file, put an approved `.log` file directly under `data/logs` on the machine running the app and supply only its filename. Files are limited to 1 MB; paths, traversal, and non-`.log` extensions are rejected. The app reads the file locally and sends only short matching excerpts to the configured OpenAI API for analysis. Do not use real company logs or sensitive data without approval. Example analysis request body:

```json
{
  "description": "Our Java API returns HTTP 500 after deployment, and logs show Oracle connection timeouts. Users cannot process orders.",
  "log_filename": "incident-404.log"
}
```

Expected response shape (values vary by model and question):

```json
{
  "category": "database",
  "severity": "high",
  "summary": "Database connectivity problems after deployment",
  "potential_causes": ["Connection configuration may have changed"],
  "troubleshooting_steps": [
    "Review stack traces",
    "Verify Oracle connectivity"
  ],
  "requires_human_review": true
}
```

## Run automated tests

Install the browser used by the dashboard interaction tests once:

```powershell
python -m playwright install chromium
```

Then run the test suite:

```powershell
python -m pytest -q
```

Tests mock authentication and the API, so they do not require an Entra tenant or make OpenAI requests. Dashboard interaction tests run in Chromium.

## Run with Docker

Build the image:

```powershell
docker build -t ai-support-copilot .
```

Run it locally with environment values supplied directly from PowerShell:

```powershell
docker run --rm -p 8000:8000 `
  -e OPENAI_API_KEY="$env:OPENAI_API_KEY" `
  -e OPENAI_MODEL="gpt-4.1-mini" `
  -e ENTRA_TENANT_ID="$env:ENTRA_TENANT_ID" `
  -e ENTRA_CLIENT_ID="$env:ENTRA_CLIENT_ID" `
  -e ENTRA_CLIENT_SECRET="$env:ENTRA_CLIENT_SECRET" `
  -e ENTRA_REDIRECT_URI="$env:ENTRA_REDIRECT_URI" `
  -e SESSION_SECRET="$env:SESSION_SECRET" `
  -e SESSION_COOKIE_SECURE="true" `
  -e DATABASE_PATH="/app/data/incidents.db" `
    ai-support-copilot
```

The container reads environment variables. Do not copy `.env` into the image.
For persistent local SQLite data, add `-v ai-support-data:/app/data` to the `docker run` command. Without a volume, container-local database changes are lost when the container is removed.

## How it works

During analysis, the Responses API model may call `search_runbooks(query)` or `search_sample_logs(query)` when local evidence would help. The application validates each query, dispatches only these two read-only tools, and caps an investigation at three calls. Log search uses the checked-in synthetic sample data and, when selected, a `.log` file read locally from `data/logs`; only short matching excerpts are sent to the configured OpenAI API, and log contents are not saved or logged. File paths are relative to the machine running the app.

```text
User / API Client
      │ POST /api/incidents/analyze
      ▼
FastAPI request validation (Pydantic)
      │
      ▼
OpenAI Responses API (structured output)
      │
      ▼
Pydantic IncidentAnalysis object
      │
      ▼
JSON response for human review
```

## Security and privacy

- Never upload `.env`, keys, private logs, real customer incidents, or secrets to GitHub or external AI services.
- Use only synthetic incidents during portfolio development.
- Incident APIs require an authenticated Entra session and the required app role. Session cookies are HTTP-only, SameSite=Strict, and eight hours in duration; set `SESSION_COOKIE_SECURE=true` for HTTPS deployments.
- State-changing requests require a CSRF token. The dashboard keeps this short-lived token in memory and sends it only to same-origin API endpoints.
- CSV exports are created in the browser and may contain incident descriptions, notes, or other sensitive details. Share and store exported files only in approved locations.
- Incident descriptions are sent to the configured OpenAI API for analysis and are stored in the selected database. Do not send sensitive information unless you have approval and appropriate privacy controls.
- When an analyst selects a log file, the app reads it from `data/logs` on the machine running the app and sends matching excerpts to the configured OpenAI API for analysis. Log contents are not stored in incident history or application logs; use approved synthetic or non-sensitive logs only.
- The in-memory rate limit is not shared across multiple app processes or Azure replicas; it is not a distributed abuse-prevention control.
- The `/health` endpoint does not verify OpenAI connectivity.
- Responses may be inaccurate; severity and suspected causes require human verification.
- Knowledge retrieval is a keyword-matching baseline over a small curated set, not a comprehensive or semantically evaluated knowledge system. Open citations to verify recommendations; references do not establish that a source applies to every environment.
- The Azure Bicep template creates public ingress. Before production use, review access restrictions, managed identity/secret management, TLS, distributed rate limiting, request-size controls, redaction, telemetry, and usage/budget controls.
- Incident history is stored by the configured database. The Azure template configures a 30-day Cosmos DB container TTL. Knowledge citations currently use local curated sources; vector search is not implemented.

## Troubleshooting

| Issue                        | Fix                                                       |
| ---------------------------- | --------------------------------------------------------- |
| `No module named fastapi`    | Select `.venv` interpreter and install `requirements.txt` |
| Missing `OPENAI_API_KEY`     | Copy `.env.example` to `.env` and add your key            |
| Authentication error         | Verify key and API organization/project access            |
| Quota/billing error          | Check OpenAI API billing and usage limits                 |
| Model not available          | Update `OPENAI_MODEL` to an accessible supported model    |
| Port 8000 in use             | Run `python -m uvicorn app.main:app --reload --port 8001` |
| PowerShell blocks activation | Use `.\.venv\Scripts\python.exe` directly                 |

## Portfolio roadmap

1. **Team access and accountability (implemented):** Use Microsoft Entra ID sign-in and role-based permissions; record who analyzes and reviews incidents.
2. **Incident ownership and collaboration:** Add assignment, comments, and clear review queues so every incident has an owner and next action.
3. **Recurring-issue insights:** Group similar incidents and show trends by service, category, severity, and resolution time.
4. **Troubleshooting quality:** Collect reviewer feedback, evaluate citation relevance and unsupported-claim rates, and refresh curated sources.
5. **Production readiness:** Add monitoring, safe retries for long analyses, backups, retention controls, and deployment access restrictions.

Suggested portfolio metrics: classification accuracy, severity agreement, recall@3 for retrieval, reviewer usefulness ratings, unsupported-claim rate, latency, and cost per analysis.

## GitHub publishing

Before publishing, confirm you have rotated any credentials that may have been shared, and check that local files such as `.env`, local databases, and deployment secrets are not staged. `.gitignore` excludes these files, but always review the staged file list before committing.

The project includes a GitHub Actions workflow that runs the pytest suite on pushes and pull requests. To publish:

```powershell
git status --short
git add .
git diff --cached --name-only
```

Review the staged paths. If `.env`, a database file, or `.azure-deployment-secrets` appears, stop and unstage it before continuing. Then create the first commit and connect the empty GitHub repository:

```powershell
git commit -m "Build AI support incident analyzer MVP"
git branch -M main
git remote add origin https://github.com/<your-account>/ai-support-copilot.git
git push -u origin main
```

Create the GitHub repository without pre-populating it with a README, license, or `.gitignore`, since those files already exist locally. No license is included; choose and add one if you want to grant others permission to reuse the project.

See the [technical specification and code guide](docs/TECHNICAL_SPECIFICATION.md) for the architecture and detailed source walkthrough.
