"""Privacy-safe first-party product telemetry routes."""

from typing import Literal

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, ConfigDict, model_validator

from app.owner_persistence import OwnerPersistence, get_owner_persistence

router = APIRouter(prefix="/api/telemetry", tags=["telemetry"])

ModeId = Literal[
    "conversation",
    "interview",
    "confidence",
    "presentation",
    "resume-interview",
    "fundamentals",
    "social",
    "project-defense",
]
EventName = Literal[
    "onboarding_completed",
    "recommendation_selected",
    "session_started",
    "first_turn",
    "session_completed",
    "report_opened",
    "retry_selected",
    "retry_completed",
]
EventSource = Literal["coach", "coach_fallback", "daily_plan", "section", "direct"]
OnboardingOutcome = Literal["persisted", "offline"]


class ProductEventRequest(BaseModel):
    """Closed event schema: free-form text and identifiers are intentionally forbidden."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1]
    event_name: EventName
    mode: ModeId | None = None
    source: EventSource | None = None
    outcome: OnboardingOutcome | None = None

    @model_validator(mode="after")
    def validate_dimensions(self):
        if self.event_name == "onboarding_completed":
            if self.outcome is None or self.mode is not None or self.source is not None:
                raise ValueError("onboarding_completed accepts only outcome")
            return self

        if self.mode is None:
            raise ValueError("mode is required for this event")
        if self.outcome is not None:
            raise ValueError("outcome is valid only for onboarding_completed")

        if self.event_name == "recommendation_selected":
            if self.source not in {"coach", "coach_fallback", "daily_plan"}:
                raise ValueError("recommendation_selected requires a recommendation source")
        elif self.event_name == "session_started":
            if self.source is None:
                raise ValueError("session_started requires a launch source")
        elif self.source is not None:
            raise ValueError("source is not valid for this event")
        return self


@router.post("/events", status_code=status.HTTP_202_ACCEPTED)
def record_product_event(
    request: ProductEventRequest,
    persistence: OwnerPersistence = Depends(get_owner_persistence),
):
    """Record one closed-schema event in the calling owner's own partition."""
    persistence.record_event({
        "schema_version": request.schema_version,
        "event_name": request.event_name,
        "mode": request.mode,
        "source": request.source,
        "outcome": request.outcome,
    })
    return {"status": "accepted"}
