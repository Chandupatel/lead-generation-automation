"""
app/api/deps.py
FastAPI dependency injection: JWT auth, RBAC enforcement, DB sessions,
rate limiting.
"""
from __future__ import annotations

import uuid
from typing import Annotated, Optional

from fastapi import Depends, HTTPException, Request, Security, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jose import JWTError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.logging import get_logger
from app.core.security import UserRole, decode_token, has_permission
from app.db.models import User
from app.db.session import get_db

logger = get_logger(__name__)

bearer_scheme = HTTPBearer(auto_error=False)


# ── Current User ─────────────────────────────────────────────────

async def get_current_user(
    credentials: Annotated[Optional[HTTPAuthorizationCredentials], Security(bearer_scheme)],
    db: AsyncSession = Depends(get_db),
) -> User:
    """Extract and validate JWT, return the User from DB."""
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or missing authentication token",
        headers={"WWW-Authenticate": "Bearer"},
    )

    if not credentials:
        raise credentials_exception

    try:
        payload = decode_token(credentials.credentials)
        user_email: str = payload.get("sub")
        token_type: str = payload.get("type", "access")
        if not user_email or token_type != "access":
            raise credentials_exception
    except JWTError:
        raise credentials_exception

    user = await db.scalar(select(User).where(User.email == user_email))
    if not user or not user.is_active:
        raise credentials_exception

    return user


CurrentUser = Annotated[User, Depends(get_current_user)]


# ── RBAC ─────────────────────────────────────────────────────────

def require_permission(permission: str):
    """Dependency factory: require a specific RBAC permission."""
    async def _check(user: CurrentUser) -> User:
        try:
            role = UserRole(user.role)
        except ValueError:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Unknown role",
            )
        if not has_permission(role, permission):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Permission denied: requires '{permission}'",
            )
        return user
    return _check


def require_admin():
    return require_permission("*")


# ── Rate Limiting ─────────────────────────────────────────────────

import redis.asyncio as aioredis

# PERF-003 fix: use connection pool (thread-safe) instead of a global mutable singleton.
# The pool is created once at module load and handles concurrent connections safely.
_redis_pool: Optional[aioredis.ConnectionPool] = None


def _get_pool() -> aioredis.ConnectionPool:
    global _redis_pool
    if _redis_pool is None:
        _redis_pool = aioredis.ConnectionPool.from_url(
            settings.REDIS_URL,
            decode_responses=True,
            max_connections=20,
        )
    return _redis_pool


def get_redis() -> aioredis.Redis:
    """Return a Redis client backed by a shared connection pool (thread-safe)."""
    return aioredis.Redis(connection_pool=_get_pool())


async def rate_limit(
    request: Request,
    limit: int = 60,
    window: int = 60,
) -> None:
    """
    Simple sliding-window rate limiter using Redis.
    Default: 60 requests/minute per IP.
    """
    if settings.APP_ENV == "test":
        return

    client_ip = request.client.host if request.client else "unknown"
    key = f"fbip:ratelimit:{client_ip}:{request.url.path}"
    r = get_redis()

    try:
        count = await r.incr(key)
        if count == 1:
            await r.expire(key, window)
        if count > limit:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Rate limit exceeded. Please slow down.",
                headers={"Retry-After": str(window)},
            )
    except HTTPException:
        raise
    except Exception as e:
        logger.warning("rate_limit_redis_error", error=str(e))
        # Fail open — don't block requests if Redis is down


RateLimit = Annotated[None, Depends(rate_limit)]


# ── Pagination ────────────────────────────────────────────────────

from fastapi import Query


def pagination_params(
    page: int = Query(default=1, ge=1, description="Page number"),
    page_size: int = Query(default=50, ge=1, le=200, description="Results per page"),
):
    return {"page": page, "page_size": page_size, "offset": (page - 1) * page_size}


Pagination = Annotated[dict, Depends(pagination_params)]
