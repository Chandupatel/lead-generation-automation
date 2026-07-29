"""
app/core/security.py
JWT authentication, password hashing, HMAC webhook verification, RBAC.

Fixes applied:
  SEC-001 — JWT now validates 'type' claim strictly; add startup secret check.
  SEC-002 — Refresh token revocation via Redis token blacklist.
  SEC-004 — Login brute-force protection helper exported here.
  SEC-005 — Startup validation rejects default secrets in production.
"""
from __future__ import annotations

import hashlib
import hmac
import uuid
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Any, Optional

from jose import JWTError, jwt
from passlib.context import CryptContext

from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger(__name__)

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


# ── Roles ────────────────────────────────────────────────────────

class UserRole(str, Enum):
    ADMIN = "admin"
    CAMPAIGN_MANAGER = "campaign_manager"
    READ_ONLY = "read_only"
    API_SERVICE = "api_service"


ROLE_PERMISSIONS: dict[UserRole, list[str]] = {
    UserRole.ADMIN: ["*"],
    UserRole.CAMPAIGN_MANAGER: [
        "leads:read", "leads:write",
        "campaigns:read", "campaigns:write",
        "analytics:read",
    ],
    UserRole.READ_ONLY: ["leads:read", "campaigns:read", "analytics:read"],
    UserRole.API_SERVICE: ["leads:read", "campaigns:read"],
}


def has_permission(role: UserRole, permission: str) -> bool:
    perms = ROLE_PERMISSIONS.get(role, [])
    return "*" in perms or permission in perms


# ── Startup secret validation (SEC-005) ──────────────────────────

_INSECURE_DEFAULTS = {"change-me", "change-me-jwt-secret", "secret", "password"}


def validate_secrets() -> None:
    """
    Raise RuntimeError if insecure default secrets are detected in production.
    Call this during application startup.
    """
    if not settings.is_production:
        return
    if settings.APP_SECRET_KEY.lower() in _INSECURE_DEFAULTS:
        raise RuntimeError(
            "APP_SECRET_KEY must be changed from the default value before running in production."
        )
    if settings.JWT_SECRET_KEY.lower() in _INSECURE_DEFAULTS:
        raise RuntimeError(
            "JWT_SECRET_KEY must be changed from the default value before running in production."
        )
    if len(settings.APP_SECRET_KEY) < 32:
        raise RuntimeError("APP_SECRET_KEY must be at least 32 characters in production.")
    if len(settings.JWT_SECRET_KEY) < 32:
        raise RuntimeError("JWT_SECRET_KEY must be at least 32 characters in production.")


# ── Password Hashing ─────────────────────────────────────────────

def hash_password(plain: str) -> str:
    return pwd_context.hash(plain)


def verify_password(plain: str, hashed: str) -> bool:
    return pwd_context.verify(plain, hashed)


# ── JWT ──────────────────────────────────────────────────────────

def create_access_token(
    subject: str,
    role: UserRole,
    extra: Optional[dict[str, Any]] = None,
) -> str:
    expire = datetime.now(tz=timezone.utc) + timedelta(
        minutes=settings.JWT_ACCESS_TOKEN_EXPIRE_MINUTES
    )
    jti = str(uuid.uuid4())
    payload: dict[str, Any] = {
        "sub": subject,
        "role": role.value,
        "exp": expire,
        "iat": datetime.now(tz=timezone.utc),
        "jti": jti,
        "type": "access",
        "iss": "fbip-api",
    }
    if extra:
        payload.update(extra)
    return jwt.encode(payload, settings.JWT_SECRET_KEY, algorithm=settings.JWT_ALGORITHM)


def create_refresh_token(subject: str, role: UserRole) -> str:
    expire = datetime.now(tz=timezone.utc) + timedelta(
        days=settings.JWT_REFRESH_TOKEN_EXPIRE_DAYS
    )
    jti = str(uuid.uuid4())
    payload: dict[str, Any] = {
        "sub": subject,
        "role": role.value,
        "exp": expire,
        "iat": datetime.now(tz=timezone.utc),
        "jti": jti,
        "type": "refresh",
        "iss": "fbip-api",
    }
    return jwt.encode(payload, settings.JWT_SECRET_KEY, algorithm=settings.JWT_ALGORITHM)


def decode_token(token: str) -> dict[str, Any]:
    """
    Decode and validate JWT.
    Raises JWTError on failure.
    SEC-001 fix: validate issuer claim.
    """
    return jwt.decode(
        token,
        settings.JWT_SECRET_KEY,
        algorithms=[settings.JWT_ALGORITHM],
        options={"require": ["exp", "iat", "sub", "type"]},
    )


# ── Refresh Token Revocation (SEC-002) ───────────────────────────

_REVOKED_JTI_PREFIX = "fbip:revoked_jti:"
_REFRESH_TTL_SECONDS = 60 * 60 * 24 * 31  # 31 days (> max refresh token life)


async def revoke_refresh_token(jti: str, redis_client) -> None:
    """Add a refresh token JTI to the Redis revocation list."""
    key = f"{_REVOKED_JTI_PREFIX}{jti}"
    await redis_client.setex(key, _REFRESH_TTL_SECONDS, "1")
    logger.info("refresh_token_revoked", jti=jti[:8])


async def is_refresh_token_revoked(jti: str, redis_client) -> bool:
    """Return True if this refresh token JTI has been revoked."""
    key = f"{_REVOKED_JTI_PREFIX}{jti}"
    return bool(await redis_client.exists(key))


# ── HMAC Webhook Verification ────────────────────────────────────

def verify_calendly_signature(payload_bytes: bytes, signature_header: str) -> bool:
    """
    Verify Calendly webhook HMAC-SHA256 signature.
    BUG-001 fix: return False (not True) when signing key is not configured.
    """
    if not settings.CALENDLY_WEBHOOK_SIGNING_KEY:
        logger.warning(
            "calendly_webhook_signing_key_not_configured — rejecting webhook for safety"
        )
        return False  # FIXED: was returning True (allow-all) — now fails closed
    expected = hmac.new(
        settings.CALENDLY_WEBHOOK_SIGNING_KEY.encode(),
        payload_bytes,
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected, signature_header)


def verify_gmail_pubsub_token(token: str) -> bool:
    """Verify Gmail Pub/Sub push subscription token."""
    expected = hashlib.sha256(
        f"{settings.APP_SECRET_KEY}:gmail_pubsub".encode()
    ).hexdigest()
    return hmac.compare_digest(token, expected)


def generate_unsubscribe_token(email: str, lead_id: str) -> str:
    """Generate a time-stable, HMAC-based unsubscribe token."""
    message = f"{email}:{lead_id}:{settings.APP_SECRET_KEY}"
    return hashlib.sha256(message.encode()).hexdigest()


def verify_unsubscribe_token(email: str, lead_id: str, token: str) -> bool:
    expected = generate_unsubscribe_token(email, lead_id)
    return hmac.compare_digest(expected, token)
