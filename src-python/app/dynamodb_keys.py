"""Server-owned DynamoDB key construction for the user aggregate."""

from __future__ import annotations

import hashlib
import re
import secrets

from app.auth import UserContext

_MAX_REVERSE_EPOCH_MS = 9_999_999_999_999
_COMPONENT = re.compile(r"^[A-Za-z0-9._:-]{1,200}$")


class InvalidDynamoKey(ValueError):
    """A repository identifier cannot be represented safely in a sort key."""


def _component(value: str, name: str) -> str:
    if not isinstance(value, str) or not _COMPONENT.fullmatch(value) or "#" in value:
        raise InvalidDynamoKey(f"{name} is not a valid key component.")
    return value


def owner_partition(user: UserContext) -> str:
    """Derive the only legal partition key from a verified request identity."""
    if not isinstance(user, UserContext) or not user.user_id.strip():
        raise InvalidDynamoKey("A verified UserContext is required.")
    return f"USER#{user.user_id}"


def new_opaque_id() -> str:
    """Return a cryptographically random, URL-safe server identifier."""
    return secrets.token_urlsafe(18)


def profile_key() -> str:
    return "PROFILE"


def session_meta_key(session_id: str) -> str:
    return f"SESSION#{_component(session_id, 'session_id')}#META"


def session_state_key(session_id: str) -> str:
    return f"SESSION#{_component(session_id, 'session_id')}#STATE"


def session_report_key(session_id: str) -> str:
    return f"SESSION#{_component(session_id, 'session_id')}#REPORT"


def session_feedback_key(session_id: str) -> str:
    """Coaching analysis is a separate artifact from the mode's strict report."""
    return f"SESSION#{_component(session_id, 'session_id')}#FEEDBACK"


def session_operation_key(session_id: str, operation_id: str) -> str:
    return f"SESSION#{_component(session_id, 'session_id')}#OP#{_component(operation_id, 'operation_id')}"


def session_turn_key(session_id: str, sequence: int, operation_id: str) -> str:
    if sequence < 0:
        raise InvalidDynamoKey("sequence must be non-negative.")
    return f"SESSION#{_component(session_id, 'session_id')}#TURN#{sequence:012d}#{_component(operation_id, 'operation_id')}"


def session_turn_prefix(session_id: str) -> str:
    return f"SESSION#{_component(session_id, 'session_id')}#TURN#"


def session_section_key(session_id: str, sequence: int, operation_id: str) -> str:
    if sequence < 0:
        raise InvalidDynamoKey("sequence must be non-negative.")
    return f"SESSION#{_component(session_id, 'session_id')}#SECTION#{sequence:012d}#{_component(operation_id, 'operation_id')}"


def session_section_prefix(session_id: str) -> str:
    return f"SESSION#{_component(session_id, 'session_id')}#SECTION#"


def reverse_epoch_ms(epoch_ms: int) -> str:
    if not 0 <= epoch_ms <= _MAX_REVERSE_EPOCH_MS:
        raise InvalidDynamoKey("epoch_ms is outside the supported range.")
    return f"{_MAX_REVERSE_EPOCH_MS - epoch_ms:013d}"


def session_list_key(mode: str, status: str, created_epoch_ms: int, session_id: str) -> str:
    return (
        f"SESSION_LIST#{_component(mode, 'mode')}#{_component(status, 'status')}#"
        f"{reverse_epoch_ms(created_epoch_ms)}#{_component(session_id, 'session_id')}"
    )


def session_list_prefix(mode: str, status: str) -> str:
    return f"SESSION_LIST#{_component(mode, 'mode')}#{_component(status, 'status')}#"


def session_index_key(created_epoch_ms: int, session_id: str) -> str:
    """Newest-first chronological index of every session this owner has, any mode."""
    return f"SESSION_INDEX#{reverse_epoch_ms(created_epoch_ms)}#{_component(session_id, 'session_id')}"


def session_index_prefix() -> str:
    return "SESSION_INDEX#"


def progress_overall_key() -> str:
    return "PROGRESS#OVERALL"


def progress_mode_key(mode: str) -> str:
    return f"PROGRESS#MODE#{_component(mode, 'mode')}"


def progress_skill_key(mode: str, skill: str) -> str:
    return f"PROGRESS#SKILL#{_component(mode, 'mode')}#{_component(skill, 'skill')}"


def normalize_vocabulary_word(word: str) -> str:
    """Return the canonical spelling used for vocabulary identity and lookup."""
    if not isinstance(word, str):
        raise InvalidDynamoKey("word cannot be blank.")
    normalized = " ".join(word.casefold().split())
    if not normalized:
        raise InvalidDynamoKey("word cannot be blank.")
    return normalized


def vocabulary_key(word: str) -> str:
    normalized = normalize_vocabulary_word(word)
    return f"VOCAB#{hashlib.sha256(normalized.encode('utf-8')).hexdigest()}"


def vocabulary_prefix() -> str:
    return "VOCAB#"


def normalize_mistake_signature(signature: str) -> str:
    """Return the canonical spelling used for mistake identity and lookup."""
    if not isinstance(signature, str):
        raise InvalidDynamoKey("signature cannot be blank.")
    normalized = " ".join(signature.casefold().split())
    if not normalized:
        raise InvalidDynamoKey("signature cannot be blank.")
    return normalized


def mistake_key(status: str, signature: str) -> str:
    normalized = normalize_mistake_signature(signature)
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
    return f"MISTAKE#{_component(status, 'status')}#{digest}"


def mistake_prefix(status: str) -> str:
    return f"MISTAKE#{_component(status, 'status')}#"


def memory_key(name: str) -> str:
    return f"MEMORY#{_component(name, 'name')}"


def artifact_key(artifact_id: str) -> str:
    return f"ARTIFACT#{_component(artifact_id, 'artifact_id')}"


def event_key(created_epoch_ms: int, event_id: str) -> str:
    return f"EVENT#{reverse_epoch_ms(created_epoch_ms)}#{_component(event_id, 'event_id')}"
