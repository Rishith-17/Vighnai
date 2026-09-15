"""Structured logging helpers restricted to non-sensitive metadata."""

from __future__ import annotations

import logging
from typing import Any

_logger = logging.getLogger("app.fundamentals")
_ALLOWED = {"event", "session_id", "client_section_id", "status", "error_code", "attempt"}


def log_fundamentals(event: str, **fields: Any) -> None:
    """Log only allow-listed operational metadata; never payloads or secrets."""
    safe = {"event": str(event)[:64]}
    for key, value in fields.items():
        if key in _ALLOWED and value is not None:
            safe[key] = str(value)[:128]
    _logger.info("fundamentals_event", extra={"fundamentals": safe})
