# AI Support Copilot

A portfolio-ready **first milestone** of an enterprise AI incident-triage assistant built with **Python, FastAPI, Pydantic, and the OpenAI Responses API**.

The service retrieves relevant guidance from a small, curated knowledge base, then asks an LLM for a cited, structured incident analysis. It returns an incident category, severity, tentative causes, and suggested diagnostic steps. This first retrieval version uses local keyword matching, not embeddings. It **does not** verify the root cause or automatically perform actions. Every incident requires human review.

## What is included

- `POST /api/incidents/analyze` — LLM-based incident analysis using structured output
- `GET /health` — local health check
- `data/troubleshooting_knowledge.json` — curated Oracle, PostgreSQL, OpenTelemetry, and OWASP guidance with source links
- `GET /api/incidents` — authenticated incident history, with search, status/severity/date filters, pagination, and filtered queue metrics
- `PATCH /api/incidents/{request_id}/review` — authenticated human-review updates
- Browser dashboard at `/` — analyze incidents, search/filter/page through history, update reviews, and export matching incidents to CSV
- Pydantic input and output validation, including validated citation links
- `.env.example` for local configuration (real `.env` excluded by Git)
- VS Code debugging configuration, Python extensions, and test discovery
- Mocked pytest tests; tests do **not** require an API key or call OpenAI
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

Then create `.env` by copying `.env.example` (if you have not already done so). **Edit `.env` and replace the placeholder with your actual OpenAI API key**. Keep it local and private. You can change `OPENAI_MODEL` to another model that supports structured output and is enabled for your API account.

You must also replace `API_AUTH_TOKEN` in `.env` with a private application token. Send that value in the `X-API-Key` header when calling the incident endpoint.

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

Open the dashboard at **http://127.0.0.1:8000/**. Choose **API connection** and enter the `API_AUTH_TOKEN` from your local `.env`, then analyze incidents and review the queue. Use **Created from** and **Created through** to filter by an inclusive UTC date range; these filters also apply to queue totals and CSV exports. The dashboard keeps the token in the current browser tab's session storage and sends it only to this app. Use **Clear** to remove it from the tab. **Export CSV** downloads every incident matching the current search and filters across all pages.

Alternatively, open the API documentation at **http://127.0.0.1:8000/docs**, expand `POST /api/incidents/analyze`, click **Try it out**, and submit:

```json
{
  "description": "Our Java API returns HTTP 500 after deployment, and logs show Oracle connection timeouts. Users cannot process orders."
}
```

Expected response shape (values vary by model and question):

```json
{
  "category": "database",
  "severity": "high",
  "summary": "Database connectivity problems after deployment",
  "potential_causes": ["Connection configuration may have changed"],
  "troubleshooting_steps": ["Review stack traces", "Verify Oracle connectivity"],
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

Tests mock the API, so they do not require an API key or make OpenAI requests. Dashboard interaction tests run in Chromium.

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
  -e API_AUTH_TOKEN="$env:API_AUTH_TOKEN" `
  -e DATABASE_PATH="/app/data/incidents.db" `
    ai-support-copilot
```

The container reads environment variables. Do not copy `.env` into the image.
For persistent local SQLite data, add `-v ai-support-data:/app/data` to the `docker run` command. Without a volume, container-local database changes are lost when the container is removed.

## How it works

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
- The analysis, history, and review endpoints require the `X-API-Key` header. The analysis endpoint has an in-process rate limit; the default is 10 requests per 60 seconds. The health endpoint is public.
- The dashboard keeps the application token in the current tab's `sessionStorage`; this does not protect it from malicious scripts executing on the same origin. Keep the application and its static assets trusted.
- CSV exports are created in the browser and may contain incident descriptions, notes, or other sensitive details. Share and store exported files only in approved locations.
- Incident descriptions are sent to the configured OpenAI API for analysis and are stored in the selected database. Do not send sensitive information unless you have approval and appropriate privacy controls.
- The in-memory rate limit is not shared across multiple app processes or Azure replicas; it is not a distributed abuse-prevention control.
- The `/health` endpoint does not verify OpenAI connectivity.
- Responses may be inaccurate; severity and suspected causes require human verification.
- Knowledge retrieval is a keyword-matching baseline over a small curated set, not a comprehensive or semantically evaluated knowledge system. Open citations to verify recommendations; references do not establish that a source applies to every environment.
- The Azure Bicep template creates public ingress. Before production use, review access restrictions, managed identity/secret management, TLS, distributed rate limiting, request-size controls, redaction, telemetry, and usage/budget controls.
- Incident history is stored by the configured database. The Azure template configures a 30-day Cosmos DB container TTL. No vector search or document citations are implemented yet.

## Troubleshooting

| Issue | Fix |
|---|---|
| `No module named fastapi` | Select `.venv` interpreter and install `requirements.txt` |
| Missing `OPENAI_API_KEY` | Copy `.env.example` to `.env` and add your key |
| Authentication error | Verify key and API organization/project access |
| Quota/billing error | Check OpenAI API billing and usage limits |
| Model not available | Update `OPENAI_MODEL` to an accessible supported model |
| Port 8000 in use | Run `python -m uvicorn app.main:app --reload --port 8001` |
| PowerShell blocks activation | Use `.\.venv\Scripts\python.exe` directly |

## Portfolio roadmap

1. **Milestone 1 (this starter):** Run the API locally, analyze five synthetic incidents, add tests, commit code without secrets.
2. **Milestone 2 (baseline included):** Expand and evaluate the curated knowledge base; add embeddings and semantic retrieval when a larger corpus justifies them.
3. **Milestone 3:** Measure retrieval quality and unsupported-claim rates, then improve RAG grounding and citations based on evaluation results.
4. **Milestone 4:** Improve deployment security, add screenshots, and publish an evaluation report.

Suggested portfolio metrics: classification accuracy, severity agreement, recall@3 for retrieval, unsupported-claim rate, latency, and cost per analysis.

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
