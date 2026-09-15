"""Fail-closed FastAPI dependencies for owner-scoped DynamoDB repositories."""

from __future__ import annotations

from fastapi import HTTPException, Request, status

from app.auth import UserContext
from app.dynamodb_repository import DynamoDBRepository


def get_current_user(request: Request) -> UserContext:
    """Return only middleware-verified identity; never synthesize a fallback user."""
    current_user = getattr(request.state, "current_user", None)
    if not isinstance(current_user, UserContext) or not current_user.user_id.strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return current_user


def get_dynamodb_repository(request: Request) -> DynamoDBRepository:
    """Resolve the configured repository from application state, failing closed."""
    repository = getattr(request.app.state, "dynamodb_repository", None)
    if not isinstance(repository, DynamoDBRepository):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Persistence service unavailable.",
        )
    return repository
