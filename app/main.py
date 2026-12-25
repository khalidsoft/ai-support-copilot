from functools import lru_cache
import json
import logging
from collections.abc import Mapping
from datetime import date
from pathlib import Path
from secrets import token_urlsafe
from time import perf_counter
from typing import Annotated
from uuid import uuid4

from authlib.integrations.base_client.errors import OAuthError
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from openai import APIConnectionError, AuthenticationError, NotFoundError, RateLimitError
from pydantic import ValidationError
from starlette.middleware.sessions import SessionMiddleware
from truststore import inject_into_ssl

from app.auth import (
    AuthenticatedUser,
    ROLE_ADMIN,
    ROLE_ANALYST,
    ROLE_REVIEWER,
    create_session_claims,
    get_current_user,
    get_entra_client,
    require_csrf_token,
    require_roles,
)
from app.incident_service import IncidentAnalyzer
from app.log_files import LogFileError, read_selected_log
from app.models import IncidentAnalysis, IncidentRequest, IncidentRecord, IncidentReviewRequest, IncidentStatus, IncidentSeverity
from app.rate_limit import check_rate_limit
from app.database import IncidentStore, PostgreSQLIncidentStore, CosmosIncidentStore, create_incident_store
from app.settings import Settings, get_settings

inject_into_ssl()

logger = logging.getLogger("ai_support_copilot")
logger.setLevel(logging.INFO)

if not logger.handlers:
    logger.addHandler(logging.StreamHandler())

app = FastAPI(title="AI Support Copilot", version="1.0.0")
static_directory = Path(__file__).parent / "static"
app.mount("/static", StaticFiles(directory=static_directory), name="static")
session_settings = Settings()

# Enforce production security: SESSION_SECRET is mandatory when secure cookies are enabled.
# Prevent fallback to random session secret as it would be lost on restart, invalidating all sessions.
if session_settings.session_cookie_secure and not session_settings.session_secret:
    raise RuntimeError(
        "SESSION_SECRET is required when SESSION_COOKIE_SECURE=true (production). "
        "Generate a secure random string and set it in your .env file: "
        "python -c 'import secrets; print(secrets.token_urlsafe(48))'"
    )

session_secret = session_settings.session_secret
if not session_secret:
    logger.warning(
        "SESSION_SECRET is unset and SESSION_COOKIE_SECURE is false. "
        "Session data will not persist across application restarts. "
        "For production, set both SESSION_SECRET and SESSION_COOKIE_SECURE=true."
    )
    session_secret = token_urlsafe(48)

if not session_settings.auth_enabled:
    logger.warning("Authentication is disabled. Use this mode only on localhost.")

app.add_middleware(
    SessionMiddleware,
    secret_key=session_secret,
    session_cookie="ai_support_session",
    max_age=8 * 60 * 60,
    same_site="strict",  # Changed from 'lax' for stricter CSRF protection
    https_only=session_settings.session_cookie_secure,
)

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
            if request.url.path == "/" or request.url.path.startswith("/static/"):
                response.headers["Cache-Control"] = "no-cache"


@lru_cache
def get_analyzer() -> IncidentAnalyzer:
    settings = get_settings()
    return IncidentAnalyzer(settings.openai_api_key, settings.openai_model)


@lru_cache
def get_incident_store() -> IncidentStore | PostgreSQLIncidentStore | CosmosIncidentStore:
    return create_incident_store(get_settings())


def enforce_rate_limit(
    user: Annotated[AuthenticatedUser, Depends(require_roles(ROLE_ANALYST, ROLE_ADMIN))],
    settings: Annotated[Settings, Depends(get_settings)],
) -> None:
    retry_after = check_rate_limit(
        user.object_id,
        settings.rate_limit_requests,
        settings.rate_limit_window_seconds,
    )
    if retry_after is not None:
        raise HTTPException(
            status_code=429,
            detail="Rate limit exceeded",
            headers={"Retry-After": str(retry_after)},
        )


@app.get("/", include_in_schema=False)
async def dashboard() -> FileResponse:
    return FileResponse(static_directory / "index.html")


@app.get("/auth/login", include_in_schema=False)
async def auth_login(
    request: Request,
    settings: Settings = Depends(get_settings),
) -> RedirectResponse:
    client = get_entra_client(settings)
    return await client.authorize_redirect(request, settings.entra_redirect_uri)


@app.get("/auth/callback", include_in_schema=False)
async def auth_callback(
    request: Request,
    settings: Settings = Depends(get_settings),
) -> RedirectResponse:
    client = get_entra_client(settings)
    try:
        token = await client.authorize_access_token(request)
    except OAuthError as exc:
        logger.warning("Microsoft Entra sign-in callback was rejected: %s", exc.error)
        raise HTTPException(status_code=401, detail="Microsoft Entra sign-in failed") from exc

    userinfo = token.get("userinfo")
    if not isinstance(userinfo, Mapping):
        raise HTTPException(status_code=401, detail="Microsoft Entra returned invalid user information")

    # Explicitly validate tenant ID ('tid') claim is present and matches configured tenant
    tenant_id = userinfo.get("tid")
    if not isinstance(tenant_id, str) or not tenant_id:
        raise HTTPException(
            status_code=401,
            detail="Microsoft Entra did not return required tenant information (tid claim)"
        )

    if tenant_id.casefold() != settings.entra_tenant_id.casefold():
        raise HTTPException(
            status_code=401,
            detail="Microsoft Entra user is from an unexpected tenant"
        )

    user, csrf_token = create_session_claims(userinfo)
    request.session.clear()
    request.session["user"] = user.model_dump()
    request.session["csrf_token"] = csrf_token
    return RedirectResponse("/", status_code=303)


@app.get("/auth/me")
async def auth_me(
    request: Request,
    user: AuthenticatedUser = Depends(get_current_user),
    settings: Settings = Depends(get_settings),
) -> dict[str, object]:
    csrf_token = request.session.get("csrf_token")
    if not settings.auth_enabled and not isinstance(csrf_token, str):
        csrf_token = token_urlsafe(32)
        request.session["csrf_token"] = csrf_token
    if not isinstance(csrf_token, str):
        request.session.clear()
        raise HTTPException(status_code=401, detail="Sign-in session is invalid")
    return {
        "object_id": user.object_id,
        "display_name": user.display_name,
        "email": user.email,
        "roles": user.roles,
        "csrf_token": csrf_token,
        "auth_mode": "entra" if settings.auth_enabled else "local",
    }


@app.post(
    "/auth/logout",
    status_code=204,
    dependencies=[Depends(get_current_user), Depends(require_csrf_token)],
)
async def auth_logout(request: Request) -> Response:
    request.session.clear()
    return Response(status_code=204)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post(
    "/api/incidents/analyze",
    response_model=IncidentAnalysis,
    dependencies=[
        Depends(require_roles(ROLE_ANALYST, ROLE_ADMIN)),
        Depends(require_csrf_token),
        Depends(enforce_rate_limit),
    ],
)
async def analyze_incident(
    http_request: Request,
    request: IncidentRequest,
    user: AuthenticatedUser = Depends(require_roles(ROLE_ANALYST, ROLE_ADMIN)),
    analyzer: IncidentAnalyzer = Depends(get_analyzer),
    incident_store: IncidentStore | PostgreSQLIncidentStore | CosmosIncidentStore = Depends(get_incident_store),
) -> IncidentAnalysis:
    try:
        selected_log = (
            read_selected_log(request.log_filename)
            if request.log_filename is not None
            else None
        )
    except LogFileError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

    try:
        analysis = await analyzer.analyze(request.description, selected_log)
        incident_store.save(
            http_request.state.request_id,
            request.description,
            analysis,
            created_by_id=user.object_id,
            created_by_name=user.display_name,
        )
        return analysis
    except ValidationError as exc:
        raise HTTPException(status_code=502, detail="The model returned invalid analysis") from exc
    except APIConnectionError as exc:
        raise HTTPException(status_code=502, detail="Could not connect to OpenAI") from exc
    except AuthenticationError as exc:
        raise HTTPException(status_code=502, detail="OpenAI rejected the configured API key") from exc
    except NotFoundError as exc:
        raise HTTPException(
            status_code=502,
            detail="Configured OpenAI model was not found or is unavailable to this API account",
        ) from exc
    except RateLimitError as exc:
        raise HTTPException(status_code=502, detail="OpenAI quota or rate limit has been exceeded") from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get(
    "/api/incidents",
    response_model=list[IncidentRecord],
    dependencies=[Depends(require_roles(ROLE_ADMIN, ROLE_ANALYST, ROLE_REVIEWER))],
)
async def list_incidents(
    response: Response,
    incident_store: IncidentStore | PostgreSQLIncidentStore | CosmosIncidentStore = Depends(get_incident_store),
    status: IncidentStatus | None = None,
    severity: IncidentSeverity | None = None,
    search: str | None = Query(default=None, max_length=200),
    created_from: date | None = None,
    created_to: date | None = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=100, ge=1, le=100),
) -> list[IncidentRecord]:
    if created_from is not None and created_to is not None and created_from > created_to:
        raise HTTPException(
            status_code=422,
            detail="created_from must be on or before created_to",
        )

    records, metrics = incident_store.list_page(
        limit=page_size,
        offset=(page - 1) * page_size,
        status=status,
        severity=severity,
        search=search.strip() if search and search.strip() else None,
        created_from=created_from,
        created_to=created_to,
    )
    total_pages = (metrics.total_count + page_size - 1) // page_size
    response.headers["X-Total-Count"] = str(metrics.total_count)
    response.headers["X-Total-Pages"] = str(total_pages)
    response.headers["X-Page"] = str(page)
    response.headers["X-Page-Size"] = str(page_size)
    response.headers["X-Needs-Review-Count"] = str(metrics.needs_review_count)
    response.headers["X-High-Severity-Count"] = str(metrics.high_severity_count)
    return records


@app.patch(
    "/api/incidents/{request_id}/review",
    response_model=IncidentRecord,
    dependencies=[
        Depends(require_roles(ROLE_ADMIN, ROLE_REVIEWER)),
        Depends(require_csrf_token),
    ],
)
async def review_incident(
    request_id: str,
    review: IncidentReviewRequest,
    user: AuthenticatedUser = Depends(require_roles(ROLE_ADMIN, ROLE_REVIEWER)),
    incident_store: IncidentStore | PostgreSQLIncidentStore | CosmosIncidentStore = Depends(get_incident_store),
) -> IncidentRecord:
    try:
        return incident_store.update_review(
            request_id,
            review,
            reviewer_id=user.object_id,
            reviewer_name=user.display_name,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="Incident was not found") from exc
    except Exception as exc:
        if "NotFound" in type(exc).__name__:
            raise HTTPException(status_code=404, detail="Incident was not found") from exc
        raise
