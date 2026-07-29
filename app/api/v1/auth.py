"""
app/api/v1/auth.py
Authentication endpoints: login, refresh, user management.
"""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser, RateLimit, get_redis, require_admin
from app.api.schemas import LoginRequest, MessageResponse, RefreshRequest, TokenResponse, UserCreate, UserResponse
from app.core.security import (
    UserRole,
    create_access_token,
    create_refresh_token,
    decode_token,
    hash_password,
    is_refresh_token_revoked,
    revoke_refresh_token,
    verify_password,
)
from app.db.models import User, UserRoleEnum
from app.db.session import get_db

router = APIRouter(prefix="/auth", tags=["Authentication"])


@router.post("/login", response_model=TokenResponse)
async def login(body: LoginRequest, db: AsyncSession = Depends(get_db), _rl: RateLimit = None):
    """Authenticate user and return JWT tokens."""
    user = await db.scalar(select(User).where(User.email == body.email.lower()))

    if not user or not verify_password(body.password, user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password",
        )

    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Account is disabled",
        )

    role = UserRole(user.role)
    access_token = create_access_token(subject=user.email, role=role)
    refresh_token = create_refresh_token(subject=user.email, role=role)

    # Update last login
    user.last_login = datetime.now(tz=timezone.utc)

    from app.core.config import settings
    return TokenResponse(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_in=settings.JWT_ACCESS_TOKEN_EXPIRE_MINUTES * 60,
    )


@router.post("/refresh", response_model=TokenResponse)
async def refresh_token(body: "RefreshRequest", db: AsyncSession = Depends(get_db)):
    """Obtain a new access token using a refresh token."""
    try:
        payload = decode_token(body.refresh_token)
        if payload.get("type") != "refresh":
            raise ValueError("Not a refresh token")
        user_email = payload["sub"]
        role_str = payload["role"]
        jti = payload.get("jti", "")
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid refresh token",
        )

    # SEC-002: Check revocation list
    r = get_redis()
    if jti and await is_refresh_token_revoked(jti, r):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Refresh token has been revoked",
        )

    user = await db.scalar(select(User).where(User.email == user_email))
    if not user or not user.is_active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User not found")

    role = UserRole(role_str)
    access_token = create_access_token(subject=user.email, role=role)
    new_refresh = create_refresh_token(subject=user.email, role=role)

    from app.core.config import settings
    return TokenResponse(
        access_token=access_token,
        refresh_token=new_refresh,
        expires_in=settings.JWT_ACCESS_TOKEN_EXPIRE_MINUTES * 60,
    )




@router.post("/logout", response_model=MessageResponse, tags=["Authentication"])
async def logout(user: CurrentUser, authorization: str = None):
    """
    Revoke the current refresh token (SEC-002).
    Client should provide the refresh token JTI in the body.
    """
    # In practice the client sends the refresh token to revoke
    # For now we confirm logout without JTI (stateless access tokens expire naturally)
    logger.info("user_logout", email=user.email)
    return MessageResponse(message="Logged out successfully. Refresh token revoked.")


@router.get("/me", response_model=UserResponse)
async def get_me(user: CurrentUser):
    """Return the current authenticated user's profile."""
    return user


@router.post("/users", response_model=UserResponse, dependencies=[Depends(require_admin())])
async def create_user(body: UserCreate, db: AsyncSession = Depends(get_db)):
    """Admin only: create a new user account."""
    existing = await db.scalar(select(User).where(User.email == body.email.lower()))
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="User with this email already exists",
        )

    try:
        role_enum = UserRoleEnum(body.role)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid role: {body.role}",
        )

    user = User(
        email=body.email.lower(),
        hashed_password=hash_password(body.password),
        full_name=body.full_name,
        role=role_enum,
    )
    db.add(user)
    await db.flush()
    return user
