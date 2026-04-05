"""
app/core/security.py
JWT authentication, password hashing, HMAC webhook verification, RBAC.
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
    payload: dict[str, Any] = {
        "sub": subject,
        "role": role.value,
        "exp": expire,
        "iat": datetime.now(tz=timezone.utc),
        "jti": str(uuid.uuid4()),
        "type": "access",
    }
    if extra:
        payload.update(extra)
    return jwt.encode(payload, settings.JWT_SECRET_KEY, algorithm=settings.JWT_ALGORITHM)


def create_refresh_token(subject: str, role: UserRole) -> str:
    expire = datetime.now(tz=timezone.utc) + timedelta(
        days=settings.JWT_REFRESH_TOKEN_EXPIRE_DAYS
    )
    payload: dict[str, Any] = {
        "sub": subject,
        "role": role.value,
        "exp": expire,
        "iat": datetime.now(tz=timezone.utc),
        "jti": str(uuid.uuid4()),
        "type": "refresh",
    }
    return jwt.encode(payload, settings.JWT_SECRET_KEY, algorithm=settings.JWT_ALGORITHM)


def decode_token(token: str) -> dict[str, Any]:
    """Decode and validate JWT. Raises JWTError on failure."""
    return jwt.decode(token, settings.JWT_SECRET_KEY, algorithms=[settings.JWT_ALGORITHM])


# ── HMAC Webhook Verification ────────────────────────────────────

def verify_calendly_signature(payload_bytes: bytes, signature_header: str) -> bool:
    """Verify Calendly webhook HMAC-SHA256 signature."""
    if not settings.CALENDLY_WEBHOOK_SIGNING_KEY:
        logger.warning("Calendly webhook signing key not configured — skipping verification")
        return True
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
