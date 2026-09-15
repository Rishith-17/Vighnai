"""Low-level DynamoDB serialization with per-entity item-size ceilings."""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any, Mapping

from boto3.dynamodb.types import TypeDeserializer, TypeSerializer

GENERAL_MAX_BYTES = 64 * 1024
ENTITY_MAX_BYTES: dict[str, int] = {
    "profile": 8 * 1024,
    "session_meta": 8 * 1024,
    "session_state": GENERAL_MAX_BYTES,
    "report": GENERAL_MAX_BYTES,
    "operation": 8 * 1024,
    "turn": 16 * 1024,
    "section": 48 * 1024,
    "session_list": 4 * 1024,
    "progress": 4 * 1024,
    "vocabulary": 8 * 1024,
    "mistake": 8 * 1024,
    "memory": 8 * 1024,
    # Parsed document text is bounded by the upload routes before storage.
    # Documents larger than this belong in owner-scoped object storage, which
    # is provisioned with the infrastructure work rather than inlined here.
    "artifact": 48 * 1024,
    "feedback": 16 * 1024,
    "telemetry": 1024,
}


class ItemTooLarge(ValueError):
    """A modeled item exceeds its pre-persistence safety ceiling."""


class InvalidItem(ValueError):
    """A neutral record cannot be serialized safely."""


def _normalize(value: Any) -> Any:
    if isinstance(value, float):
        return Decimal(str(value))
    if isinstance(value, Mapping):
        return {str(key): _normalize(child) for key, child in value.items()}
    if isinstance(value, (list, tuple)):
        return [_normalize(child) for child in value]
    if isinstance(value, set):
        return {_normalize(child) for child in value}
    return value


def serialize_item(item: Mapping[str, Any], *, entity_type: str | None = None) -> dict[str, Any]:
    """Serialize one neutral record and reject it before DynamoDB if oversized."""
    kind = entity_type or item.get("entity_type")
    if not isinstance(kind, str) or kind not in ENTITY_MAX_BYTES:
        raise InvalidItem("entity_type must identify a bounded DynamoDB entity.")
    try:
        wire = {str(key): TypeSerializer().serialize(_normalize(value)) for key, value in item.items()}
    except (TypeError, ValueError) as exc:
        raise InvalidItem("Item contains an unsupported DynamoDB value.") from exc
    # The compact wire representation is deliberately conservative because its
    # JSON type wrappers add bytes not counted by DynamoDB's item-size formula.
    size = len(json.dumps(wire, ensure_ascii=False, separators=(",", ":"), default=str).encode("utf-8"))
    maximum = ENTITY_MAX_BYTES[kind]
    if size > maximum:
        raise ItemTooLarge(f"{kind} item is {size} bytes; maximum is {maximum} bytes.")
    return wire


def deserialize_item(item: Mapping[str, Any]) -> dict[str, Any]:
    """Return ordinary Python records; boto3 wire values never escape the adapter."""
    decoded = {key: TypeDeserializer().deserialize(value) for key, value in item.items()}

    def neutral(value: Any) -> Any:
        if isinstance(value, Decimal):
            return int(value) if value == value.to_integral_value() else float(value)
        if isinstance(value, dict):
            return {key: neutral(child) for key, child in value.items()}
        if isinstance(value, list):
            return [neutral(child) for child in value]
        if isinstance(value, set):
            return {neutral(child) for child in value}
        return value

    return neutral(decoded)


def serialize_values(values: Mapping[str, Any]) -> dict[str, Any]:
    return {name: TypeSerializer().serialize(_normalize(value)) for name, value in values.items()}
