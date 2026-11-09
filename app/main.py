from functools import lru_cache
from hmac import compare_digest
import json
import logging
from time import perf_counter
from typing import Annotated
from uuid import uuid4

from fastapi import Depends, FastAPI, HTTPException, Request, Security
from fastapi.security import APIKeyHeader
from openai import APIConnectionError, AuthenticationError, RateLimitError
from pydantic import ValidationError
from truststore import inject_into_ssl

from app.incident_service import IncidentAnalyzer
from app.models import IncidentAnalysis, IncidentRequest, IncidentRecord, IncidentReviewRequest, IncidentStatus, IncidentSeverity
from app.rate_limit import check_rate_limit
from app.database import IncidentStore, PostgreSQLIncidentStore, CosmosIncidentStore, create_incident_store
from app.settings import Settings

inject_into_ssl()

app = FastAPI(title="AI Support Copilot", version="1.0.0")
api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)
logger = logging.getLogger("ai_support_copilot")
logger.setLevel(logging.INFO)

if not logger.handlers:
    logger.addHandler(logging.StreamHandler())


@app.middleware("http")
async def add_request_id(request, call_next):
    request_id = request.headers.get("X-Request-ID") or str(uuid4())
    request.state.request_id = request_id
    started_at = perf_counter()
    try:
        response = await call_next(request)
        status_code = response.status_code
        return response
    except Exception:
        status_code = 500
        raise
    finally:
        logger.info(
            json.dumps(
                {
                    "event": "http_request",
                    "request_id": request_id,
                    "method": request.method,
                    "path": request.url.path,
                    "status": status_code,
                    "duration_ms": round((perf_counter() - started_at) * 1000, 2),
                }
            )
        )
        response = locals().get("response")
        if response is not None:
            response.headers["X-Request-ID"] = request_id


@lru_cache
def get_settings() -> Settings:
    return Settings()


@lru_cache
def get_analyzer() -> IncidentAnalyzer:
    settings = get_settings()
    return IncidentAnalyzer(settings.openai_api_key, settings.openai_model)


@lru_cache
def get_incident_store() -> IncidentStore | PostgreSQLIncidentStore | CosmosIncidentStore:
    return create_incident_store(get_settings())


def require_api_key(
    settings: Annotated[Settings, Depends(get_settings)],
    api_key: Annotated[str | None, Security(api_key_header)] = None,
) -> None:
    if not settings.api_auth_token or settings.api_auth_token == "replace-with-a-private-app-token":
        raise HTTPException(status_code=503, detail="API authentication is not configured")
    if api_key is None:
        raise HTTPException(status_code=401, detail="Missing X-API-Key header")
    if not compare_digest(api_key, settings.api_auth_token):
        raise HTTPException(status_code=403, detail="Invalid X-API-Key")


def enforce_rate_limit(
    settings: Annotated[Settings, Depends(get_settings)],
    api_key: Annotated[str | None, Security(api_key_header)] = None,
) -> None:
    if api_key is None:
        return

    retry_after = check_rate_limit(
        api_key,
        settings.rate_limit_requests,
        settings.rate_limit_window_seconds,
    )
    if retry_after is not None:
        raise HTTPException(
            status_code=429,
            detail="Rate limit exceeded",
            headers={"Retry-After": str(retry_after)},
        )


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post(
    "/api/incidents/analyze",
    response_model=IncidentAnalysis,
    dependencies=[Depends(require_api_key), Depends(enforce_rate_limit)],
)
async def analyze_incident(
    http_request: Request,
    request: IncidentRequest,
    analyzer: IncidentAnalyzer = Depends(get_analyzer),
    incident_store: IncidentStore | PostgreSQLIncidentStore | CosmosIncidentStore = Depends(get_incident_store),
) -> IncidentAnalysis:
    try:
        analysis = await analyzer.analyze(request.description)
        incident_store.save(
            http_request.state.request_id,
            request.description,
            analysis,
        )
        return analysis
    except ValidationError as exc:
        raise HTTPException(status_code=502, detail="The model returned invalid analysis") from exc
    except APIConnectionError as exc:
        raise HTTPException(status_code=502, detail="Could not connect to OpenAI") from exc
    except AuthenticationError as exc:
        raise HTTPException(status_code=502, detail="OpenAI rejected the configured API key") from exc
    except RateLimitError as exc:
        raise HTTPException(status_code=502, detail="OpenAI quota or rate limit has been exceeded") from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get(
    "/api/incidents",
    response_model=list[IncidentRecord],
    dependencies=[Depends(require_api_key)],
)
async def list_incidents(
    incident_store: IncidentStore | PostgreSQLIncidentStore | CosmosIncidentStore = Depends(get_incident_store),
    status: IncidentStatus | None = None,
    severity: IncidentSeverity | None = None,
) -> list[IncidentRecord]:
    records = incident_store.list()
    if status is not None:
        records = [record for record in records if record.status == status]
    if severity is not None:
        records = [record for record in records if record.analysis.severity == severity]
    return records


@app.patch(
    "/api/incidents/{request_id}/review",
    response_model=IncidentRecord,
    dependencies=[Depends(require_api_key)],
)
async def review_incident(
    request_id: str,
    review: IncidentReviewRequest,
    incident_store: IncidentStore | PostgreSQLIncidentStore | CosmosIncidentStore = Depends(get_incident_store),
) -> IncidentRecord:
    try:
        return incident_store.update_review(request_id, review)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="Incident was not found") from exc
    except Exception as exc:
        if "NotFound" in type(exc).__name__:
            raise HTTPException(status_code=404, detail="Incident was not found") from exc
        raise
