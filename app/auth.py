from collections.abc import Mapping
from functools import lru_cache
from hmac import compare_digest
from secrets import token_urlsafe
from typing import Annotated, Any
from urllib.parse import quote

from authlib.integrations.starlette_client import OAuth
from fastapi import Depends, HTTPException, Request
from pydantic import BaseModel, Field, ValidationError

from app.settings import Settings, get_settings

ROLE_ADMIN = "Admin"
ROLE_ANALYST = "Analyst"
ROLE_REVIEWER = "Reviewer"


class AuthenticatedUser(BaseModel):
    object_id: str = Field(min_length=1)
    display_name: str = Field(min_length=1, max_length=200)
    email: str | None = None
    roles: list[str] = Field(default_factory=list)


def _require_entra_configuration(settings: Settings) -> None:
    if not all(
        (
            settings.entra_tenant_id,
            settings.entra_client_id,
            settings.entra_client_secret,
            settings.entra_redirect_uri,
        )
    ):
        raise HTTPException(
            status_code=503,
            detail="Microsoft Entra sign-in is not configured on the server",
        )


# Cache only by tenant_id to prevent caching across different security contexts.
# Each tenant gets its own OAuth client instance.
@lru_cache(maxsize=8)
def _create_entra_client(
    tenant_id: str,
) -> Any:
    # Note: client_id and client_secret are intentionally not part of the cache key
    # to avoid storing them as cache identifiers. They are retrieved from the current Settings instance.
    # This prevents accidental exposure of secrets in cache introspection or debugging.
    oauth = OAuth()
    # Get fresh settings to ensure current client credentials (should match the tenant_id context)
    settings = Settings()
    oauth.register(
        name="entra",
        client_id=settings.entra_client_id,
        client_secret=settings.entra_client_secret,
        server_metadata_url=(
            "https://login.microsoftonline.com/"
            f"{quote(tenant_id, safe='')}/v2.0/.well-known/openid-configuration"
        ),
        client_kwargs={
            "scope": "openid profile email",
            "code_challenge_method": "S256",
        },
    )
    return oauth.create_client("entra")


def get_entra_client(settings: Settings) -> Any:
    _require_entra_configuration(settings)
    return _create_entra_client(settings.entra_tenant_id)


def get_current_user(
    request: Request,
    settings: Settings = Depends(get_settings),
) -> AuthenticatedUser:
    if not settings.auth_enabled:
        return AuthenticatedUser(
            object_id="local-user",
            display_name="Local User",
            roles=[ROLE_ADMIN],
        )

    claims = request.session.get("user")
    if not isinstance(claims, dict):
        raise HTTPException(status_code=401, detail="Sign-in is required")
    try:
        return AuthenticatedUser.model_validate(claims)
    except ValidationError as exc:
        request.session.clear()
        raise HTTPException(status_code=401, detail="The sign-in session is invalid") from exc


def require_roles(*roles: str):
    async def dependency(
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    ) -> AuthenticatedUser:
        if not set(user.roles).intersection(roles):
            raise HTTPException(status_code=403, detail="Your account is not assigned a required role")
        return user

    return dependency


def require_csrf_token(request: Request) -> None:
    expected = request.session.get("csrf_token")
    supplied = request.headers.get("X-CSRF-Token")
    if not isinstance(expected, str) or not supplied or not compare_digest(expected, supplied):
        raise HTTPException(status_code=403, detail="Missing or invalid CSRF token")


def create_session_claims(userinfo: Any) -> tuple[AuthenticatedUser, str]:
    if not isinstance(userinfo, Mapping):
        raise HTTPException(status_code=401, detail="Microsoft Entra did not return valid user information")
    object_id = userinfo.get("oid")
    display_name = userinfo.get("name") or userinfo.get("preferred_username")
    if not isinstance(object_id, str) or not isinstance(display_name, str):
        raise HTTPException(status_code=401, detail="Microsoft Entra returned an incomplete user profile")
    roles = userinfo.get("roles", [])
    if not isinstance(roles, list) or not all(isinstance(role, str) for role in roles):
        raise HTTPException(status_code=401, detail="Microsoft Entra returned invalid application roles")
    email = userinfo.get("email") or userinfo.get("preferred_username")
    if email is not None and not isinstance(email, str):
        raise HTTPException(status_code=401, detail="Microsoft Entra returned an invalid email claim")
    try:
        user = AuthenticatedUser(
            object_id=object_id,
            display_name=display_name,
            email=email,
            roles=roles,
        )
    except ValidationError as exc:
        raise HTTPException(status_code=401, detail="Microsoft Entra returned an invalid user profile") from exc
    return user, token_urlsafe(32)
