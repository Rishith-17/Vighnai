"""Owner-scoped neutral-record repository for the approved DynamoDB model."""

from __future__ import annotations

import base64
import json
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Callable, Mapping, Sequence

from botocore.exceptions import BotoCoreError, ClientError

from app.auth import UserContext
from app.dynamodb_client import DynamoDBClientAdapter
from app.dynamodb_codec import deserialize_item, serialize_item, serialize_values
from app.dynamodb_keys import (
    artifact_key,
    event_key,
    memory_key,
    mistake_key,
    mistake_prefix,
    new_opaque_id,
    normalize_mistake_signature,
    owner_partition,
    profile_key,
    progress_mode_key,
    progress_overall_key,
    progress_skill_key,
    session_feedback_key,
    session_index_key,
    session_index_prefix,
    session_list_key,
    session_list_prefix,
    session_meta_key,
    session_operation_key,
    session_report_key,
    session_section_key,
    session_section_prefix,
    session_state_key,
    session_turn_key,
    session_turn_prefix,
    normalize_vocabulary_word,
    vocabulary_key,
    vocabulary_prefix,
)


class DynamoDBRepositoryError(RuntimeError):
    """Base error for owner-scoped persistence failures."""


class DynamoDBUnavailable(DynamoDBRepositoryError):
    """The backing service did not safely complete an operation."""


class ProfileConflict(DynamoDBRepositoryError):
    """A profile optimistic-version condition failed."""


class SessionConflict(DynamoDBRepositoryError):
    """A session create or lifecycle condition failed."""


class StateConflict(DynamoDBRepositoryError):
    """The expected session-state version was not current."""


class OperationConflict(DynamoDBRepositoryError):
    """An idempotent operation conflicts with its durable claim."""


class FinalizationConflict(DynamoDBRepositoryError):
    """A session could not be finalized from the expected state."""


class VocabularyConflict(DynamoDBRepositoryError):
    """A vocabulary optimistic-version condition failed."""


@dataclass(frozen=True, slots=True)
class Page:
    items: tuple[dict[str, Any], ...]
    cursor: str | None = None


@dataclass(frozen=True, slots=True)
class SessionCreated:
    session_id: str
    metadata: dict[str, Any]
    state: dict[str, Any]


@dataclass(frozen=True, slots=True)
class OperationClaim:
    operation_id: str
    claim_token: str | None = None
    replay_response: dict[str, Any] | None = None

    @property
    def is_replay(self) -> bool:
        return self.replay_response is not None


@dataclass(frozen=True, slots=True)
class SessionOperationClaim:
    """Lease for an operation serialized by the owning session state."""

    operation_id: str
    base_state_version: int
    state: dict[str, Any]
    claim_token: str | None = None
    replay_response: dict[str, Any] | None = None

    @property
    def is_replay(self) -> bool:
        return self.replay_response is not None


@dataclass(frozen=True, slots=True)
class ProgressProjection:
    """Complete replacement of one bounded progress card during finalization."""

    scope: str
    values: Mapping[str, Any]
    expected_version: int = 0
    mode: str | None = None
    skill: str | None = None


@dataclass(frozen=True, slots=True)
class FinalizationResult:
    report: dict[str, Any]
    replayed: bool


@dataclass(frozen=True, slots=True)
class DeletePageResult:
    deleted_count: int
    cursor: str | None


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _is_conditional(exc: ClientError) -> bool:
    return exc.response.get("Error", {}).get("Code") in {
        "ConditionalCheckFailedException",
        "TransactionCanceledException",
    }


def _public_record(wire: Mapping[str, Any]) -> dict[str, Any]:
    record = deserialize_item(wire)
    record.pop("pk", None)
    record.pop("sk", None)
    return record


def _retention_fields(source: Mapping[str, Any] | None) -> dict[str, Any]:
    """Copy application retention intent onto item roots for future TTL wiring."""
    values = dict(source or {})
    return {
        key: values[key]
        for key in ("retention_expires_at", "retention_expires_epoch")
        if values.get(key) is not None
    }


def _bounded_text(value: Any, maximum: int) -> str:
    return str(value or "")[:maximum]


def report_list_summary(report: Mapping[str, Any]) -> dict[str, Any]:
    """Project only the bounded score fields the owner's progress views read.

    Embedding this in the completed SESSION_LIST record lets progress be built
    from owner prefix queries alone, without fetching every full report.
    """
    source = dict(report or {})
    summary: dict[str, Any] = {}
    score = source.get("overall_score")
    if isinstance(score, (int, float)):
        summary["overall_score"] = round(float(score), 1)
    categories = source.get("category_scores")
    if isinstance(categories, Mapping):
        bounded: dict[str, Any] = {}
        for name, value in list(categories.items())[:15]:
            if value is None or isinstance(value, (int, float)):
                bounded[_bounded_text(name, 60)] = value
        summary["category_scores"] = bounded
    for field, limit, count in (("top_actions", 240, 3), ("strengths", 240, 3)):
        values = source.get(field)
        if isinstance(values, (list, tuple)):
            summary[field] = [_bounded_text(item, limit) for item in values[:count] if str(item or "").strip()]
    return summary


def _cursor_encode(sk: str) -> str:
    raw = json.dumps({"sk": sk}, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _cursor_decode(cursor: str) -> str:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        value = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
        sk = value["sk"]
    except (ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        raise ValueError("Invalid pagination cursor.") from exc
    if not isinstance(sk, str) or not sk:
        raise ValueError("Invalid pagination cursor.")
    return sk


class DynamoDBRepository:
    """All public operations require verified identity and derive their own pk."""

    def __init__(
        self,
        adapter: DynamoDBClientAdapter,
        *,
        id_factory: Callable[[], str] = new_opaque_id,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._db = adapter
        self._id_factory = id_factory
        self._clock = clock

    def _pk(self, user: UserContext) -> str:
        return owner_partition(user)

    @staticmethod
    def _key(pk: str, sk: str) -> dict[str, Any]:
        return serialize_values({"pk": pk, "sk": sk})

    def _call(self, method: Callable[..., Mapping[str, Any]], **request: Any) -> Mapping[str, Any]:
        try:
            return method(**request)
        except ClientError as exc:
            if _is_conditional(exc):
                raise
            raise DynamoDBUnavailable("DynamoDB request failed.") from exc
        except BotoCoreError as exc:
            raise DynamoDBUnavailable("DynamoDB request failed.") from exc

    def _get(self, user: UserContext, sk: str, *, consistent: bool = False) -> dict[str, Any] | None:
        response = self._call(
            self._db.get_item,
            Key=self._key(self._pk(user), sk),
            ConsistentRead=consistent,
        )
        item = response.get("Item")
        return _public_record(item) if item else None

    def ensure_profile(self, user: UserContext, values: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Create version-one profile once, or return the owner's existing profile."""
        pk = self._pk(user)
        now = _iso(self._clock())
        item = {
            "pk": pk,
            "sk": profile_key(),
            "entity_type": "profile",
            "schema_version": 1,
            "version": 1,
            "created_at": now,
            "updated_at": now,
            **dict(values or {}),
        }
        item["pk"], item["sk"] = pk, profile_key()
        wire = serialize_item(item)
        try:
            self._call(
                self._db.put_item,
                Item=wire,
                ConditionExpression="attribute_not_exists(#pk) AND attribute_not_exists(#sk)",
                ExpressionAttributeNames={"#pk": "pk", "#sk": "sk"},
            )
            return _public_record(wire)
        except ClientError as exc:
            if not _is_conditional(exc):
                raise
            existing = self.get_profile(user, consistent=True)
            if existing is None:
                raise ProfileConflict("Profile initialization conflicted.") from exc
            return existing

    def get_profile(self, user: UserContext, *, consistent: bool = False) -> dict[str, Any] | None:
        return self._get(user, profile_key(), consistent=consistent)

    def update_profile(
        self,
        user: UserContext,
        *,
        expected_version: int,
        values: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Replace allowed profile fields under an optimistic version condition."""
        current = self.get_profile(user, consistent=True)
        if current is None or current.get("version") != expected_version:
            raise ProfileConflict("Profile version is not current.")
        forbidden = {"pk", "sk", "entity_type", "schema_version", "version", "created_at"}
        if forbidden.intersection(values):
            raise ValueError("Profile patch contains repository-owned fields.")
        merged = {**current, **dict(values), "version": expected_version + 1, "updated_at": _iso(self._clock())}
        serialize_item({"pk": self._pk(user), "sk": profile_key(), **merged})
        names = {"#version": "version", "#updated": "updated_at"}
        update_parts = ["#version = :next", "#updated = :updated"]
        attribute_values: dict[str, Any] = {
            ":expected": expected_version,
            ":next": expected_version + 1,
            ":updated": merged["updated_at"],
        }
        for index, (name, value) in enumerate(values.items()):
            names[f"#field{index}"] = name
            attribute_values[f":value{index}"] = value
            update_parts.append(f"#field{index} = :value{index}")
        try:
            response = self._call(
                self._db.update_item,
                Key=self._key(self._pk(user), profile_key()),
                UpdateExpression="SET " + ", ".join(update_parts),
                ConditionExpression="#version = :expected",
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=serialize_values(attribute_values),
                ReturnValues="ALL_NEW",
            )
        except ClientError as exc:
            if _is_conditional(exc):
                raise ProfileConflict("Profile version is not current.") from exc
            raise
        attributes = response.get("Attributes")
        return _public_record(attributes) if attributes else merged

    def create_session(
        self,
        user: UserContext,
        *,
        mode: str,
        initial_state: Mapping[str, Any],
        title: str = "",
        metadata: Mapping[str, Any] | None = None,
    ) -> SessionCreated:
        """Atomically create META, STATE, and active SESSION_LIST records."""
        pk = self._pk(user)
        session_id = self._id_factory()
        created = self._clock()
        created_at = _iso(created)
        created_ms = int(created.timestamp() * 1000)
        meta = {
            "pk": pk,
            "sk": session_meta_key(session_id),
            "entity_type": "session_meta",
            "schema_version": 1,
            "session_id": session_id,
            "mode": mode,
            "status": "active",
            "title": title,
            "created_epoch_ms": created_ms,
            "created_at": created_at,
            "updated_at": created_at,
            **dict(metadata or {}),
        }
        meta["pk"], meta["sk"], meta["session_id"] = pk, session_meta_key(session_id), session_id
        state = {
            "pk": pk,
            "sk": session_state_key(session_id),
            "entity_type": "session_state",
            "schema_version": 1,
            "session_id": session_id,
            "version": 1,
            "status": "active",
            "state": dict(initial_state),
            "created_at": created_at,
            "updated_at": created_at,
            **_retention_fields(initial_state),
        }
        projection = {
            "pk": pk,
            "sk": session_list_key(mode, "active", created_ms, session_id),
            "entity_type": "session_list",
            "schema_version": 1,
            "session_id": session_id,
            "mode": mode,
            "status": "active",
            "title": title,
            "created_epoch_ms": created_ms,
            "created_at": created_at,
            **_retention_fields(metadata),
        }
        index = {
            "pk": pk,
            "sk": session_index_key(created_ms, session_id),
            "entity_type": "session_list",
            "schema_version": 1,
            "session_id": session_id,
            "mode": mode,
            "status": "active",
            "title": title,
            "created_epoch_ms": created_ms,
            "created_at": created_at,
            "updated_at": created_at,
            **_retention_fields(metadata),
        }
        actions = [
            {
                "Put": {
                    "TableName": self._db.table_name,
                    "Item": serialize_item(record),
                    "ConditionExpression": "attribute_not_exists(#pk) AND attribute_not_exists(#sk)",
                    "ExpressionAttributeNames": {"#pk": "pk", "#sk": "sk"},
                }
            }
            for record in (meta, state, projection, index)
        ]
        try:
            self._call(self._db.transact_write, actions=actions)
        except ClientError as exc:
            if _is_conditional(exc):
                raise SessionConflict("Session identifier already exists.") from exc
            raise
        return SessionCreated(session_id, _public_record(serialize_item(meta)), _public_record(serialize_item(state)))

    def get_session_meta(self, user: UserContext, session_id: str, *, consistent: bool = False) -> dict[str, Any] | None:
        return self._get(user, session_meta_key(session_id), consistent=consistent)

    def get_session_state(self, user: UserContext, session_id: str, *, consistent: bool = False) -> dict[str, Any] | None:
        return self._get(user, session_state_key(session_id), consistent=consistent)

    def list_recent_sessions(
        self,
        user: UserContext,
        *,
        mode: str,
        status: str,
        limit: int = 20,
        cursor: str | None = None,
    ) -> Page:
        if not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100.")
        pk = self._pk(user)
        request: dict[str, Any] = {
            "KeyConditionExpression": "#pk = :pk AND begins_with(#sk, :prefix)",
            "ExpressionAttributeNames": {"#pk": "pk", "#sk": "sk"},
            "ExpressionAttributeValues": serialize_values({":pk": pk, ":prefix": session_list_prefix(mode, status)}),
            "Limit": limit,
            "ScanIndexForward": True,
        }
        if cursor:
            request["ExclusiveStartKey"] = self._key(pk, _cursor_decode(cursor))
        response = self._call(self._db.query, **request)
        items = tuple(_public_record(item) for item in response.get("Items", ()))
        last_key = response.get("LastEvaluatedKey")
        next_cursor = _cursor_encode(deserialize_item(last_key)["sk"]) if last_key else None
        return Page(items, next_cursor)

    def compare_and_set_state(
        self,
        user: UserContext,
        session_id: str,
        *,
        expected_version: int,
        state: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Atomically replace bounded state only while active and at expected version."""
        now = _iso(self._clock())
        candidate = {
            "pk": self._pk(user),
            "sk": session_state_key(session_id),
            "entity_type": "session_state",
            "session_id": session_id,
            "version": expected_version + 1,
            "status": "active",
            "state": dict(state),
            "updated_at": now,
        }
        serialize_item(candidate)
        try:
            response = self._call(
                self._db.update_item,
                Key=self._key(self._pk(user), session_state_key(session_id)),
                UpdateExpression="SET #state = :state, #version = :next, #updated = :updated",
                ConditionExpression="#version = :expected AND #status = :active",
                ExpressionAttributeNames={"#state": "state", "#version": "version", "#updated": "updated_at", "#status": "status"},
                ExpressionAttributeValues=serialize_values({
                    ":state": dict(state), ":next": expected_version + 1, ":updated": now,
                    ":expected": expected_version, ":active": "active",
                }),
                ReturnValues="ALL_NEW",
            )
        except ClientError as exc:
            if _is_conditional(exc):
                raise StateConflict("Session state version or lifecycle is not current.") from exc
            raise
        attributes = response.get("Attributes")
        return _public_record(attributes) if attributes else {key: value for key, value in candidate.items() if key not in {"pk", "sk"}}

    def claim_operation(
        self,
        user: UserContext,
        session_id: str,
        *,
        request_hash: str,
        operation_id: str | None = None,
        lease_seconds: int = 300,
    ) -> OperationClaim:
        """Claim a server-generated operation ID, reclaim expiry, or replay completion."""
        if lease_seconds <= 0:
            raise ValueError("lease_seconds must be positive.")
        operation_id = operation_id or self._id_factory()
        sk = session_operation_key(session_id, operation_id)
        existing = self._get(user, sk, consistent=True)
        if existing:
            return self._resolve_existing_claim(user, sk, existing, request_hash, lease_seconds)
        now = self._clock()
        token = self._id_factory()
        item = {
            "pk": self._pk(user), "sk": sk, "entity_type": "operation", "schema_version": 1,
            "session_id": session_id, "operation_id": operation_id, "request_hash": request_hash,
            "status": "pending", "lease_token": token,
            "lease_expires_at": int(now.timestamp()) + lease_seconds,
            "created_at": _iso(now), "updated_at": _iso(now),
        }
        try:
            self._call(
                self._db.put_item,
                Item=serialize_item(item),
                ConditionExpression="attribute_not_exists(#pk) AND attribute_not_exists(#sk)",
                ExpressionAttributeNames={"#pk": "pk", "#sk": "sk"},
            )
            return OperationClaim(operation_id, claim_token=token)
        except ClientError as exc:
            if not _is_conditional(exc):
                raise
            raced = self._get(user, sk, consistent=True)
            if raced is None:
                raise OperationConflict("Operation claim conflicted.") from exc
            return self._resolve_existing_claim(user, sk, raced, request_hash, lease_seconds)

    def _resolve_existing_claim(
        self,
        user: UserContext,
        sk: str,
        existing: Mapping[str, Any],
        request_hash: str,
        lease_seconds: int,
    ) -> OperationClaim:
        if existing.get("request_hash") != request_hash:
            raise OperationConflict("Operation ID was already used for a different request.")
        operation_id = str(existing["operation_id"])
        if existing.get("status") == "completed":
            response = existing.get("response")
            return OperationClaim(operation_id, replay_response=dict(response or {}))
        now_epoch = int(self._clock().timestamp())
        old_expiry = int(existing.get("lease_expires_at", 0))
        if old_expiry >= now_epoch:
            raise OperationConflict("Operation is already in progress.")
        token = self._id_factory()
        try:
            self._call(
                self._db.update_item,
                Key=self._key(self._pk(user), sk),
                UpdateExpression="SET #token = :token, #expiry = :new_expiry, #updated = :updated",
                ConditionExpression="#status = :pending AND #hash = :hash AND #expiry = :old_expiry",
                ExpressionAttributeNames={
                    "#token": "lease_token", "#expiry": "lease_expires_at", "#updated": "updated_at",
                    "#status": "status", "#hash": "request_hash",
                },
                ExpressionAttributeValues=serialize_values({
                    ":token": token, ":new_expiry": now_epoch + lease_seconds, ":updated": _iso(self._clock()),
                    ":pending": "pending", ":hash": request_hash, ":old_expiry": old_expiry,
                }),
            )
        except ClientError as exc:
            if _is_conditional(exc):
                raise OperationConflict("Operation lease changed before it could be reclaimed.") from exc
            raise
        return OperationClaim(operation_id, claim_token=token)

    def replay_operation(
        self,
        user: UserContext,
        session_id: str,
        operation_id: str,
        *,
        request_hash: str,
    ) -> dict[str, Any] | None:
        record = self._get(user, session_operation_key(session_id, operation_id))
        if record is None:
            return None
        if record.get("request_hash") != request_hash:
            raise OperationConflict("Operation ID was already used for a different request.")
        if record.get("status") != "completed":
            return None
        return dict(record.get("response") or {})

    def complete_operation(
        self,
        user: UserContext,
        session_id: str,
        operation_id: str,
        *,
        request_hash: str,
        claim_token: str,
        response: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Persist one bounded replay response only for the current lease owner."""
        now = _iso(self._clock())
        serialize_item({
            "pk": self._pk(user), "sk": session_operation_key(session_id, operation_id),
            "entity_type": "operation", "response": dict(response),
        })
        try:
            self._call(
                self._db.update_item,
                Key=self._key(self._pk(user), session_operation_key(session_id, operation_id)),
                UpdateExpression="SET #status = :completed, #response = :response, #updated = :updated REMOVE #token, #expiry",
                ConditionExpression="#status = :pending AND #hash = :hash AND #token = :token",
                ExpressionAttributeNames={
                    "#status": "status", "#response": "response", "#updated": "updated_at",
                    "#token": "lease_token", "#expiry": "lease_expires_at", "#hash": "request_hash",
                },
                ExpressionAttributeValues=serialize_values({
                    ":completed": "completed", ":pending": "pending", ":response": dict(response),
                    ":updated": now, ":hash": request_hash, ":token": claim_token,
                }),
            )
        except ClientError as exc:
            if _is_conditional(exc):
                replay = self.replay_operation(user, session_id, operation_id, request_hash=request_hash)
                if replay is not None and replay == dict(response):
                    return replay
                raise OperationConflict("Operation completion does not own the active lease.") from exc
            raise
        return dict(response)

    def release_operation(
        self,
        user: UserContext,
        session_id: str,
        operation_id: str,
        *,
        claim_token: str,
    ) -> None:
        try:
            self._call(
                self._db.delete_item,
                Key=self._key(self._pk(user), session_operation_key(session_id, operation_id)),
                ConditionExpression="#status = :pending AND #token = :token",
                ExpressionAttributeNames={"#status": "status", "#token": "lease_token"},
                ExpressionAttributeValues=serialize_values({":pending": "pending", ":token": claim_token}),
            )
        except ClientError as exc:
            if _is_conditional(exc):
                raise OperationConflict("Operation release does not own the active lease.") from exc
            raise

    def claim_session_operation(
        self,
        user: UserContext,
        session_id: str,
        *,
        operation_id: str,
        operation_kind: str,
        request_hash: str,
        lease_seconds: int = 300,
        expected_mode: str | None = None,
    ) -> SessionOperationClaim:
        """Acquire one per-session mutex and one hash-bound operation lease atomically."""
        if lease_seconds <= 0:
            raise ValueError("lease_seconds must be positive.")
        meta = self.get_session_meta(user, session_id, consistent=True)
        state_record = self.get_session_state(user, session_id, consistent=True)
        if meta is None or state_record is None:
            raise SessionConflict("Session does not exist in this owner partition.")
        if expected_mode is not None and meta.get("mode") != expected_mode:
            raise SessionConflict("Session mode does not match expected mode.")

        op_sk = session_operation_key(session_id, operation_id)
        existing = self._get(user, op_sk, consistent=True)
        if existing is not None:
            if existing.get("request_hash") != request_hash:
                raise OperationConflict("Operation ID was already used for a different request.")
            if existing.get("status") == "completed":
                return SessionOperationClaim(
                    operation_id=operation_id,
                    base_state_version=int(state_record["version"]),
                    state=dict(state_record.get("state") or {}),
                    replay_response=dict(existing.get("response") or {}),
                )
        if meta.get("status") != "active" or state_record.get("status") != "active":
            raise SessionConflict("Session is not active.")

        now = self._clock()
        now_epoch = int(now.timestamp())
        state_token = state_record.get("operation_token")
        state_expiry = int(state_record.get("operation_expires_at") or 0)
        if state_token and state_expiry >= now_epoch:
            raise OperationConflict("Another session operation is still processing.")
        if existing is not None and int(existing.get("lease_expires_at") or 0) >= now_epoch:
            raise OperationConflict("Operation is already in progress.")

        token = self._id_factory()
        expiry = now_epoch + lease_seconds
        pk = self._pk(user)
        state_key = self._key(pk, session_state_key(session_id))
        state_names = {
            "#status": "status", "#version": "version", "#kind": "operation_kind",
            "#token": "operation_token", "#expiry": "operation_expires_at", "#updated": "updated_at",
        }
        state_values = serialize_values({
            ":active": "active", ":expected": int(state_record["version"]),
            ":kind": operation_kind, ":token": token, ":expiry": expiry,
            ":now": now_epoch, ":updated": _iso(now),
        })
        state_condition = "#status = :active AND #version = :expected AND (attribute_not_exists(#token) OR #expiry < :now)"
        actions: list[dict[str, Any]] = [{"Update": {
            "TableName": self._db.table_name,
            "Key": state_key,
            "UpdateExpression": "SET #kind = :kind, #token = :token, #expiry = :expiry, #updated = :updated",
            "ConditionExpression": state_condition,
            "ExpressionAttributeNames": state_names,
            "ExpressionAttributeValues": state_values,
        }}]
        if existing is None:
            operation = {
                "pk": pk, "sk": op_sk, "entity_type": "operation", "schema_version": 1,
                "session_id": session_id, "operation_id": operation_id,
                "operation_kind": operation_kind, "request_hash": request_hash,
                "status": "pending", "lease_token": token, "lease_expires_at": expiry,
                "created_at": _iso(now), "updated_at": _iso(now),
                **_retention_fields(state_record.get("state") or state_record),
            }
            actions.append({"Put": {
                "TableName": self._db.table_name,
                "Item": serialize_item(operation),
                "ConditionExpression": "attribute_not_exists(#pk) AND attribute_not_exists(#sk)",
                "ExpressionAttributeNames": {"#pk": "pk", "#sk": "sk"},
            }})
        else:
            op_names = {
                "#status": "status", "#hash": "request_hash", "#token": "lease_token",
                "#expiry": "lease_expires_at", "#updated": "updated_at",
            }
            op_value_data = {
                ":pending": "pending", ":hash": request_hash, ":token": token,
                ":expiry": expiry, ":updated": _iso(now),
            }
            if existing.get("lease_expires_at"):
                op_value_data[":now"] = now_epoch
                expiry_condition = "#expiry < :now"
            else:
                expiry_condition = "attribute_not_exists(#expiry)"
            op_values = serialize_values(op_value_data)
            actions.append({"Update": {
                "TableName": self._db.table_name,
                "Key": self._key(pk, op_sk),
                "UpdateExpression": "SET #status = :pending, #token = :token, #expiry = :expiry, #updated = :updated",
                "ConditionExpression": f"#status = :pending AND #hash = :hash AND {expiry_condition}",
                "ExpressionAttributeNames": op_names,
                "ExpressionAttributeValues": op_values,
            }})
        try:
            self._call(self._db.transact_write, actions=actions)
        except ClientError as exc:
            if not _is_conditional(exc):
                raise
            raced = self._get(user, op_sk, consistent=True)
            if raced and raced.get("request_hash") == request_hash and raced.get("status") == "completed":
                return SessionOperationClaim(
                    operation_id=operation_id,
                    base_state_version=int(state_record["version"]),
                    state=dict(state_record.get("state") or {}),
                    replay_response=dict(raced.get("response") or {}),
                )
            raise OperationConflict("Session operation claim conflicted.") from exc
        return SessionOperationClaim(
            operation_id=operation_id,
            claim_token=token,
            base_state_version=int(state_record["version"]),
            state=dict(state_record.get("state") or {}),
        )

    def renew_session_operation(
        self,
        user: UserContext,
        session_id: str,
        operation_id: str,
        *,
        operation_kind: str,
        claim_token: str,
        lease_seconds: int,
    ) -> None:
        """Renew both halves of an owned session operation lease."""
        if lease_seconds <= 0:
            raise ValueError("lease_seconds must be positive.")
        now = self._clock()
        expiry = int(now.timestamp()) + lease_seconds
        state_values = serialize_values({
            ":kind": operation_kind, ":token": claim_token,
            ":expiry": expiry, ":updated": _iso(now),
        })
        operation_values = serialize_values({
            ":pending": "pending", ":kind": operation_kind, ":token": claim_token,
            ":expiry": expiry, ":updated": _iso(now),
        })
        pk = self._pk(user)
        actions = [
            {"Update": {
                "TableName": self._db.table_name,
                "Key": self._key(pk, session_state_key(session_id)),
                "UpdateExpression": "SET #expiry = :expiry, #updated = :updated",
                "ConditionExpression": "#kind = :kind AND #token = :token",
                "ExpressionAttributeNames": {
                    "#kind": "operation_kind", "#token": "operation_token",
                    "#expiry": "operation_expires_at", "#updated": "updated_at",
                },
                "ExpressionAttributeValues": state_values,
            }},
            {"Update": {
                "TableName": self._db.table_name,
                "Key": self._key(pk, session_operation_key(session_id, operation_id)),
                "UpdateExpression": "SET #expiry = :expiry, #updated = :updated",
                "ConditionExpression": "#status = :pending AND #kind = :kind AND #token = :token",
                "ExpressionAttributeNames": {
                    "#status": "status", "#kind": "operation_kind", "#token": "lease_token",
                    "#expiry": "lease_expires_at", "#updated": "updated_at",
                },
                "ExpressionAttributeValues": operation_values,
            }},
        ]
        try:
            self._call(self._db.transact_write, actions=actions)
        except ClientError as exc:
            if _is_conditional(exc):
                raise OperationConflict("Session operation ownership was lost.") from exc
            raise

    def complete_session_operation(
        self,
        user: UserContext,
        session_id: str,
        operation_id: str,
        *,
        request_hash: str,
        operation_kind: str,
        claim_token: str,
        expected_state_version: int,
        state: Mapping[str, Any],
        response: Mapping[str, Any],
    ) -> None:
        """Atomically commit bounded STATE and its hash-bound OP replay response."""
        now = self._clock()
        pk = self._pk(user)
        state_candidate = {
            "pk": pk, "sk": session_state_key(session_id), "entity_type": "session_state",
            "session_id": session_id, "version": expected_state_version + 1,
            "status": "active", "state": dict(state), "updated_at": _iso(now),
        }
        operation_check = {
            "pk": pk, "sk": session_operation_key(session_id, operation_id),
            "entity_type": "operation", "response": dict(response),
        }
        serialize_item(state_candidate)
        serialize_item(operation_check)
        actions = [
            {"Update": {
                "TableName": self._db.table_name,
                "Key": self._key(pk, session_state_key(session_id)),
                "UpdateExpression": "SET #state = :state, #version = :next, #updated = :updated REMOVE #kind, #token, #expiry",
                "ConditionExpression": "#status = :active AND #version = :expected AND #kind = :kind_value AND #token = :token_value",
                "ExpressionAttributeNames": {
                    "#state": "state", "#version": "version", "#updated": "updated_at",
                    "#status": "status", "#kind": "operation_kind",
                    "#token": "operation_token", "#expiry": "operation_expires_at",
                },
                "ExpressionAttributeValues": serialize_values({
                    ":state": dict(state), ":next": expected_state_version + 1,
                    ":updated": _iso(now), ":active": "active", ":expected": expected_state_version,
                    ":kind_value": operation_kind, ":token_value": claim_token,
                }),
            }},
            {"Update": {
                "TableName": self._db.table_name,
                "Key": self._key(pk, session_operation_key(session_id, operation_id)),
                "UpdateExpression": "SET #status = :completed, #response = :response, #updated = :updated REMOVE #token, #expiry",
                "ConditionExpression": "#status = :pending AND #hash = :hash AND #kind = :kind_value AND #token = :token_value",
                "ExpressionAttributeNames": {
                    "#status": "status", "#response": "response", "#updated": "updated_at",
                    "#token": "lease_token", "#expiry": "lease_expires_at", "#hash": "request_hash",
                    "#kind": "operation_kind",
                },
                "ExpressionAttributeValues": serialize_values({
                    ":completed": "completed", ":pending": "pending", ":response": dict(response),
                    ":updated": _iso(now), ":hash": request_hash, ":kind_value": operation_kind,
                    ":token_value": claim_token,
                }),
            }},
        ]
        try:
            self._call(self._db.transact_write, actions=actions)
        except ClientError as exc:
            if _is_conditional(exc):
                replay = self.replay_operation(user, session_id, operation_id, request_hash=request_hash)
                if replay == dict(response):
                    return
                raise StateConflict("Session state changed while this operation was processing.") from exc
            raise

    def complete_session_turn(
        self,
        user: UserContext,
        session_id: str,
        operation_id: str,
        *,
        request_hash: str,
        operation_kind: str,
        claim_token: str,
        expected_state_version: int,
        state: Mapping[str, Any],
        turn_entries: Sequence[Mapping[str, Any]],
        response: Mapping[str, Any],
    ) -> None:
        """Commit state, immutable turn, and replay response in one transaction."""
        now = self._clock()
        pk = self._pk(user)
        state_candidate = {
            "pk": pk, "sk": session_state_key(session_id), "entity_type": "session_state",
            "session_id": session_id, "version": expected_state_version + 1,
            "status": "active", "state": dict(state), "updated_at": _iso(now),
        }
        serialize_item(state_candidate)
        turn = {
            "pk": pk,
            "sk": session_turn_key(session_id, expected_state_version + 1, operation_id),
            "entity_type": "turn", "schema_version": 1, "session_id": session_id,
            "sequence": expected_state_version + 1, "operation_id": operation_id,
            "entries": [dict(item) for item in turn_entries], "created_at": _iso(now),
        }
        operation_check = {
            "pk": pk, "sk": session_operation_key(session_id, operation_id),
            "entity_type": "operation", "response": dict(response),
        }
        serialize_item(turn)
        serialize_item(operation_check)
        actions = [
            {"Update": {
                "TableName": self._db.table_name,
                "Key": self._key(pk, session_state_key(session_id)),
                "UpdateExpression": "SET #state = :state, #version = :next, #updated = :updated REMOVE #kind, #token, #expiry",
                "ConditionExpression": "#status = :active AND #version = :expected AND #kind = :kind_value AND #token = :token_value",
                "ExpressionAttributeNames": {
                    "#state": "state", "#version": "version", "#updated": "updated_at",
                    "#status": "status", "#kind": "operation_kind",
                    "#token": "operation_token", "#expiry": "operation_expires_at",
                },
                "ExpressionAttributeValues": serialize_values({
                    ":state": dict(state), ":next": expected_state_version + 1,
                    ":updated": _iso(now), ":active": "active", ":expected": expected_state_version,
                    ":kind_value": operation_kind, ":token_value": claim_token,
                }),
            }},
            {"Put": {
                "TableName": self._db.table_name,
                "Item": serialize_item(turn),
                "ConditionExpression": "attribute_not_exists(#pk) AND attribute_not_exists(#sk)",
                "ExpressionAttributeNames": {"#pk": "pk", "#sk": "sk"},
            }},
            {"Update": {
                "TableName": self._db.table_name,
                "Key": self._key(pk, session_operation_key(session_id, operation_id)),
                "UpdateExpression": "SET #status = :completed, #response = :response, #updated = :updated REMOVE #token, #expiry",
                "ConditionExpression": "#status = :pending AND #hash = :hash AND #token = :token_value",
                "ExpressionAttributeNames": {
                    "#status": "status", "#response": "response", "#updated": "updated_at",
                    "#token": "lease_token", "#expiry": "lease_expires_at", "#hash": "request_hash",
                },
                "ExpressionAttributeValues": serialize_values({
                    ":completed": "completed", ":pending": "pending", ":response": dict(response),
                    ":updated": _iso(now), ":hash": request_hash, ":token_value": claim_token,
                }),
            }},
        ]
        try:
            self._call(self._db.transact_write, actions=actions)
        except ClientError as exc:
            if _is_conditional(exc):
                replay = self.replay_operation(user, session_id, operation_id, request_hash=request_hash)
                if replay == dict(response):
                    return
                raise StateConflict("Interview state changed while this turn was processing.") from exc
            raise

    def complete_session_section(
        self,
        user: UserContext,
        session_id: str,
        operation_id: str,
        *,
        request_hash: str,
        operation_kind: str,
        claim_token: str,
        expected_state_version: int,
        state: Mapping[str, Any],
        section: Mapping[str, Any],
        response: Mapping[str, Any],
    ) -> None:
        """Commit state, one immutable section, and its replay response atomically."""
        now = self._clock()
        pk = self._pk(user)
        next_version = expected_state_version + 1
        state_candidate = {
            "pk": pk, "sk": session_state_key(session_id), "entity_type": "session_state",
            "session_id": session_id, "version": next_version,
            "status": "active", "state": dict(state), "updated_at": _iso(now),
        }
        section_item = {
            "pk": pk,
            "sk": session_section_key(session_id, next_version, operation_id),
            "entity_type": "section", "schema_version": 1, "session_id": session_id,
            "sequence": next_version, "operation_id": operation_id,
            "section": dict(section), "created_at": _iso(now),
            **_retention_fields(section),
        }
        operation_check = {
            "pk": pk, "sk": session_operation_key(session_id, operation_id),
            "entity_type": "operation", "response": dict(response),
        }
        serialize_item(state_candidate)
        serialize_item(section_item)
        serialize_item(operation_check)
        actions = [
            {"Update": {
                "TableName": self._db.table_name,
                "Key": self._key(pk, session_state_key(session_id)),
                "UpdateExpression": "SET #state = :state, #version = :next, #updated = :updated REMOVE #kind, #token, #expiry",
                "ConditionExpression": "#status = :active AND #version = :expected AND #kind = :kind_value AND #token = :token_value",
                "ExpressionAttributeNames": {
                    "#state": "state", "#version": "version", "#updated": "updated_at",
                    "#status": "status", "#kind": "operation_kind",
                    "#token": "operation_token", "#expiry": "operation_expires_at",
                },
                "ExpressionAttributeValues": serialize_values({
                    ":state": dict(state), ":next": next_version,
                    ":updated": _iso(now), ":active": "active", ":expected": expected_state_version,
                    ":kind_value": operation_kind, ":token_value": claim_token,
                }),
            }},
            {"Put": {
                "TableName": self._db.table_name,
                "Item": serialize_item(section_item),
                "ConditionExpression": "attribute_not_exists(#pk) AND attribute_not_exists(#sk)",
                "ExpressionAttributeNames": {"#pk": "pk", "#sk": "sk"},
            }},
            {"Update": {
                "TableName": self._db.table_name,
                "Key": self._key(pk, session_operation_key(session_id, operation_id)),
                "UpdateExpression": "SET #status = :completed, #response = :response, #updated = :updated REMOVE #token, #expiry",
                "ConditionExpression": "#status = :pending AND #hash = :hash AND #token = :token_value",
                "ExpressionAttributeNames": {
                    "#status": "status", "#response": "response", "#updated": "updated_at",
                    "#token": "lease_token", "#expiry": "lease_expires_at", "#hash": "request_hash",
                },
                "ExpressionAttributeValues": serialize_values({
                    ":completed": "completed", ":pending": "pending", ":response": dict(response),
                    ":updated": _iso(now), ":hash": request_hash, ":token_value": claim_token,
                }),
            }},
        ]
        try:
            self._call(self._db.transact_write, actions=actions)
        except ClientError as exc:
            if _is_conditional(exc):
                replay = self.replay_operation(user, session_id, operation_id, request_hash=request_hash)
                if replay == dict(response):
                    return
                raise StateConflict("Session state changed while this section was processing.") from exc
            raise

    def release_session_operation(
        self,
        user: UserContext,
        session_id: str,
        operation_id: str,
        *,
        operation_kind: str,
        claim_token: str,
    ) -> None:
        """Release a lease while permanently retaining the operation's request hash."""
        now = _iso(self._clock())
        pk = self._pk(user)
        actions = [
            {"Update": {
                "TableName": self._db.table_name,
                "Key": self._key(pk, session_state_key(session_id)),
                "UpdateExpression": "SET #updated = :updated REMOVE #kind, #token, #expiry",
                "ConditionExpression": "#kind = :kind_value AND #token = :token_value",
                "ExpressionAttributeNames": {
                    "#updated": "updated_at", "#kind": "operation_kind",
                    "#token": "operation_token", "#expiry": "operation_expires_at",
                },
                "ExpressionAttributeValues": serialize_values({
                    ":updated": now, ":kind_value": operation_kind, ":token_value": claim_token,
                }),
            }},
            {"Update": {
                "TableName": self._db.table_name,
                "Key": self._key(pk, session_operation_key(session_id, operation_id)),
                "UpdateExpression": "SET #status = :pending, #updated = :updated REMOVE #token, #expiry",
                "ConditionExpression": "#status = :pending AND #kind = :kind_value AND #token = :token_value",
                "ExpressionAttributeNames": {
                    "#status": "status", "#kind": "operation_kind", "#updated": "updated_at",
                    "#token": "lease_token", "#expiry": "lease_expires_at",
                },
                "ExpressionAttributeValues": serialize_values({
                    ":pending": "pending", ":updated": now,
                    ":kind_value": operation_kind, ":token_value": claim_token,
                }),
            }},
        ]
        try:
            self._call(self._db.transact_write, actions=actions)
        except ClientError as exc:
            if _is_conditional(exc):
                raise OperationConflict("Session operation release does not own the active lease.") from exc
            raise

    def checkpoint_session_operation(
        self,
        user: UserContext,
        session_id: str,
        *,
        operation_kind: str,
        claim_token: str,
        expected_state_version: int,
        state: Mapping[str, Any],
    ) -> None:
        """Persist an external-call result without releasing or advancing its lease."""
        serialize_item({
            "pk": self._pk(user), "sk": session_state_key(session_id),
            "entity_type": "session_state", "state": dict(state),
        })
        try:
            self._call(
                self._db.update_item,
                Key=self._key(self._pk(user), session_state_key(session_id)),
                UpdateExpression="SET #state = :state, #updated = :updated",
                ConditionExpression="#status = :active AND #version = :expected AND #kind = :kind_value AND #token = :token_value",
                ExpressionAttributeNames={
                    "#state": "state", "#updated": "updated_at", "#status": "status",
                    "#version": "version", "#kind": "operation_kind", "#token": "operation_token",
                },
                ExpressionAttributeValues=serialize_values({
                    ":state": dict(state), ":updated": _iso(self._clock()), ":active": "active",
                    ":expected": expected_state_version, ":kind_value": operation_kind,
                    ":token_value": claim_token,
                }),
            )
        except ClientError as exc:
            if _is_conditional(exc):
                raise OperationConflict("Session operation checkpoint lost its lease.") from exc
            raise

    def list_session_turns(
        self,
        user: UserContext,
        session_id: str,
        *,
        limit: int = 100,
        cursor: str | None = None,
    ) -> Page:
        """Read immutable turns from one exact owner/session prefix."""
        if not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100.")
        pk = self._pk(user)
        request: dict[str, Any] = {
            "KeyConditionExpression": "#pk = :pk AND begins_with(#sk, :prefix)",
            "ExpressionAttributeNames": {"#pk": "pk", "#sk": "sk"},
            "ExpressionAttributeValues": serialize_values({
                ":pk": pk, ":prefix": session_turn_prefix(session_id),
            }),
            "Limit": limit,
            "ScanIndexForward": True,
        }
        if cursor:
            request["ExclusiveStartKey"] = self._key(pk, _cursor_decode(cursor))
        response = self._call(self._db.query, **request)
        items = tuple(_public_record(item) for item in response.get("Items", ()))
        last_key = response.get("LastEvaluatedKey")
        next_cursor = _cursor_encode(deserialize_item(last_key)["sk"]) if last_key else None
        return Page(items, next_cursor)

    def list_session_sections(
        self,
        user: UserContext,
        session_id: str,
        *,
        limit: int = 100,
        cursor: str | None = None,
    ) -> Page:
        """Read immutable sections chronologically from one owner/session prefix."""
        if not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100.")
        pk = self._pk(user)
        request: dict[str, Any] = {
            "KeyConditionExpression": "#pk = :pk AND begins_with(#sk, :prefix)",
            "ExpressionAttributeNames": {"#pk": "pk", "#sk": "sk"},
            "ExpressionAttributeValues": serialize_values({
                ":pk": pk, ":prefix": session_section_prefix(session_id),
            }),
            "Limit": limit,
            "ScanIndexForward": True,
        }
        if cursor:
            request["ExclusiveStartKey"] = self._key(pk, _cursor_decode(cursor))
        response = self._call(self._db.query, **request)
        items = tuple(_public_record(item) for item in response.get("Items", ()))
        last_key = response.get("LastEvaluatedKey")
        next_cursor = _cursor_encode(deserialize_item(last_key)["sk"]) if last_key else None
        return Page(items, next_cursor)

    def get_vocabulary(
        self,
        user: UserContext,
        word: str,
        *,
        consistent: bool = False,
    ) -> dict[str, Any] | None:
        """Read one owner's vocabulary record by canonical word identity."""
        return self._get(user, vocabulary_key(word), consistent=consistent)

    def upsert_vocabulary(
        self,
        user: UserContext,
        *,
        word: str,
        context: str = "",
        definition: str = "",
        example_usage: str = "",
    ) -> dict[str, Any]:
        """Create or refresh one normalized owner-scoped vocabulary record."""
        normalized = normalize_vocabulary_word(word)
        display_word = " ".join(word.split())
        pk = self._pk(user)
        sk = vocabulary_key(normalized)
        for _attempt in range(3):
            existing = self._get(user, sk, consistent=True)
            now = _iso(self._clock())
            if existing is None:
                item = {
                    "pk": pk, "sk": sk, "entity_type": "vocabulary", "schema_version": 1,
                    "version": 1, "word": display_word, "normalized_word": normalized,
                    "context": context, "definition": definition, "example_usage": example_usage,
                    "mastery_level": 1, "first_seen": now, "last_seen": now, "updated_at": now,
                }
                condition = "attribute_not_exists(#pk) AND attribute_not_exists(#sk)"
                names = {"#pk": "pk", "#sk": "sk"}
                values = None
            else:
                expected_version = int(existing.get("version") or 0)
                item = {
                    "pk": pk, "sk": sk, **dict(existing),
                    "entity_type": "vocabulary", "schema_version": int(existing.get("schema_version") or 1),
                    "version": expected_version + 1, "normalized_word": normalized,
                    "last_seen": now, "updated_at": now,
                }
                if context:
                    item["context"] = context
                if definition:
                    item["definition"] = definition
                if example_usage:
                    item["example_usage"] = example_usage
                condition = "#version = :expected"
                names = {"#version": "version"}
                values = serialize_values({":expected": expected_version})
            request: dict[str, Any] = {
                "Item": serialize_item(item),
                "ConditionExpression": condition,
                "ExpressionAttributeNames": names,
            }
            if values is not None:
                request["ExpressionAttributeValues"] = values
            try:
                self._call(self._db.put_item, **request)
                return _public_record(serialize_item(item))
            except ClientError as exc:
                if not _is_conditional(exc):
                    raise
        raise VocabularyConflict("Vocabulary changed before it could be saved.")

    def list_vocabulary(
        self,
        user: UserContext,
        *,
        limit: int = 100,
        cursor: str | None = None,
    ) -> Page:
        """List one owner's vocabulary records in deterministic hash-key order."""
        if not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100.")
        pk = self._pk(user)
        request: dict[str, Any] = {
            "KeyConditionExpression": "#pk = :pk AND begins_with(#sk, :prefix)",
            "ExpressionAttributeNames": {"#pk": "pk", "#sk": "sk"},
            "ExpressionAttributeValues": serialize_values({
                ":pk": pk, ":prefix": vocabulary_prefix(),
            }),
            "Limit": limit,
            "ScanIndexForward": True,
        }
        if cursor:
            request["ExclusiveStartKey"] = self._key(pk, _cursor_decode(cursor))
        response = self._call(self._db.query, **request)
        items = tuple(_public_record(item) for item in response.get("Items", ()))
        last_key = response.get("LastEvaluatedKey")
        next_cursor = _cursor_encode(deserialize_item(last_key)["sk"]) if last_key else None
        return Page(items, next_cursor)

    def update_vocabulary_mastery(
        self,
        user: UserContext,
        word: str,
        *,
        mastery_level: int,
        expected_version: int | None = None,
    ) -> dict[str, Any] | None:
        """Set mastery for one exact owner/word, optionally checking its version."""
        if mastery_level not in {1, 2, 3, 4}:
            raise ValueError("mastery_level must be between 1 and 4.")
        sk = vocabulary_key(word)
        for _attempt in range(3):
            existing = self._get(user, sk, consistent=True)
            if existing is None:
                return None
            current_version = int(existing.get("version") or 0)
            if expected_version is not None and current_version != expected_version:
                raise VocabularyConflict("Vocabulary version is not current.")
            now = _iso(self._clock())
            item = {
                "pk": self._pk(user), "sk": sk, **dict(existing),
                "entity_type": "vocabulary", "version": current_version + 1,
                "mastery_level": mastery_level, "last_seen": now, "updated_at": now,
            }
            try:
                self._call(
                    self._db.put_item,
                    Item=serialize_item(item),
                    ConditionExpression="#version = :expected",
                    ExpressionAttributeNames={"#version": "version"},
                    ExpressionAttributeValues=serialize_values({":expected": current_version}),
                )
                return _public_record(serialize_item(item))
            except ClientError as exc:
                if not _is_conditional(exc):
                    raise
                if expected_version is not None:
                    raise VocabularyConflict("Vocabulary version is not current.") from exc
        raise VocabularyConflict("Vocabulary changed before mastery could be updated.")

    def _list_prefix(
        self,
        user: UserContext,
        prefix: str,
        *,
        limit: int,
        cursor: str | None,
        ascending: bool = True,
    ) -> Page:
        """Query exactly one owner partition under one server-built prefix."""
        if not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100.")
        pk = self._pk(user)
        request: dict[str, Any] = {
            "KeyConditionExpression": "#pk = :pk AND begins_with(#sk, :prefix)",
            "ExpressionAttributeNames": {"#pk": "pk", "#sk": "sk"},
            "ExpressionAttributeValues": serialize_values({":pk": pk, ":prefix": prefix}),
            "Limit": limit,
            "ScanIndexForward": ascending,
        }
        if cursor:
            request["ExclusiveStartKey"] = self._key(pk, _cursor_decode(cursor))
        response = self._call(self._db.query, **request)
        items = tuple(_public_record(item) for item in response.get("Items", ()))
        last_key = response.get("LastEvaluatedKey")
        next_cursor = _cursor_encode(deserialize_item(last_key)["sk"]) if last_key else None
        return Page(items, next_cursor)

    def list_progress(self, user: UserContext, *, limit: int = 100, cursor: str | None = None) -> Page:
        """List every progress card this owner has, across scopes and modes."""
        return self._list_prefix(user, "PROGRESS#", limit=limit, cursor=cursor)

    def list_sessions(self, user: UserContext, *, limit: int = 20, cursor: str | None = None) -> Page:
        """List this owner's sessions newest-first across every mode in one query."""
        return self._list_prefix(user, session_index_prefix(), limit=limit, cursor=cursor)

    def _session_index_action(
        self,
        pk: str,
        meta: Mapping[str, Any],
        session_id: str,
        *,
        status: str,
        now: str,
        summary: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Keep the chronological index consistent with a lifecycle transition."""
        names = {"#status": "status", "#updated": "updated_at"}
        assignments = ["#status = :status", "#updated = :updated"]
        attribute_values: dict[str, Any] = {":status": status, ":updated": now}
        for index, (field, value) in enumerate(dict(summary or {}).items()):
            names[f"#summary{index}"] = field
            attribute_values[f":summary{index}"] = value
            assignments.append(f"#summary{index} = :summary{index}")
        return {"Update": {
            "TableName": self._db.table_name,
            "Key": self._key(pk, session_index_key(int(meta["created_epoch_ms"]), session_id)),
            "UpdateExpression": "SET " + ", ".join(assignments),
            "ExpressionAttributeNames": names,
            "ExpressionAttributeValues": serialize_values(attribute_values),
        }}

    def record_mistake(
        self,
        user: UserContext,
        *,
        signature: str,
        values: Mapping[str, Any],
        status: str = "open",
    ) -> dict[str, Any]:
        """Create or atomically increment one owner-scoped recurring mistake."""
        forbidden = {"pk", "sk", "entity_type", "schema_version", "frequency", "created_at"}
        if forbidden.intersection(values):
            raise ValueError("Mistake patch contains repository-owned fields.")
        pk = self._pk(user)
        sk = mistake_key(status, signature)
        now = _iso(self._clock())
        names = {"#frequency": "frequency", "#updated": "updated_at", "#created": "created_at",
                 "#entity": "entity_type", "#schema": "schema_version", "#signature": "signature",
                 "#status": "status"}
        attribute_values: dict[str, Any] = {
            ":one": 1, ":updated": now, ":created": now,
            ":entity": "mistake", ":schema": 1,
            ":signature": normalize_mistake_signature(signature), ":status": status,
        }
        assignments = [
            "#updated = :updated", "#entity = :entity", "#schema = :schema",
            "#signature = :signature", "#status = :status",
            "#created = if_not_exists(#created, :created)",
        ]
        for index, (name, value) in enumerate(dict(values).items()):
            names[f"#field{index}"] = name
            attribute_values[f":value{index}"] = value
            assignments.append(f"#field{index} = :value{index}")
        serialize_item({
            "pk": pk, "sk": sk, "entity_type": "mistake", "schema_version": 1,
            "frequency": 1, "created_at": now, "updated_at": now,
            "signature": normalize_mistake_signature(signature), "status": status, **dict(values),
        })
        response = self._call(
            self._db.update_item,
            Key=self._key(pk, sk),
            UpdateExpression=(
                "SET " + ", ".join(assignments)
                + " ADD #frequency :one"
            ),
            ExpressionAttributeNames=names,
            ExpressionAttributeValues=serialize_values(attribute_values),
            ReturnValues="ALL_NEW",
        )
        attributes = response.get("Attributes")
        return _public_record(attributes) if attributes else {}

    def list_mistakes(
        self,
        user: UserContext,
        *,
        status: str = "open",
        limit: int = 100,
        cursor: str | None = None,
    ) -> Page:
        """List one owner's mistakes for a single lifecycle status."""
        return self._list_prefix(user, mistake_prefix(status), limit=limit, cursor=cursor)

    def resolve_mistake(self, user: UserContext, signature: str) -> bool:
        """Atomically move one mistake from open to resolved for this owner."""
        open_sk = mistake_key("open", signature)
        existing = self._get(user, open_sk, consistent=True)
        if existing is None:
            return False
        pk = self._pk(user)
        now = _iso(self._clock())
        resolved = {
            **{key: value for key, value in existing.items() if key not in {"pk", "sk"}},
            "pk": pk, "sk": mistake_key("resolved", signature), "entity_type": "mistake",
            "status": "resolved", "resolved_at": now, "updated_at": now,
        }
        actions = [
            {"Delete": {"TableName": self._db.table_name, "Key": self._key(pk, open_sk)}},
            {"Put": {"TableName": self._db.table_name, "Item": serialize_item(resolved)}},
        ]
        self._call(self._db.transact_write, actions=actions)
        return True

    def put_memory(self, user: UserContext, name: str, values: Mapping[str, Any]) -> dict[str, Any]:
        """Replace one bounded, owner-scoped coaching-memory record."""
        forbidden = {"pk", "sk", "entity_type", "schema_version"}
        if forbidden.intersection(values):
            raise ValueError("Memory patch contains repository-owned fields.")
        pk = self._pk(user)
        now = _iso(self._clock())
        existing = self._get(user, memory_key(name), consistent=True)
        item = {
            "pk": pk, "sk": memory_key(name), "entity_type": "memory", "schema_version": 1,
            "name": name, "created_at": (existing or {}).get("created_at", now),
            "updated_at": now, **dict(values),
        }
        item["pk"], item["sk"], item["name"] = pk, memory_key(name), name
        wire = serialize_item(item)
        self._call(self._db.put_item, Item=wire)
        return _public_record(wire)

    def get_memory(self, user: UserContext, name: str, *, consistent: bool = False) -> dict[str, Any] | None:
        return self._get(user, memory_key(name), consistent=consistent)

    def list_memory(self, user: UserContext, *, limit: int = 100, cursor: str | None = None) -> Page:
        return self._list_prefix(user, "MEMORY#", limit=limit, cursor=cursor)

    def record_event(
        self,
        user: UserContext,
        *,
        values: Mapping[str, Any],
        retention_days: int = 90,
    ) -> dict[str, Any]:
        """Append one bounded, owner-scoped telemetry event with a retention stamp."""
        forbidden = {"pk", "sk", "entity_type", "schema_version", "created_at", "event_id"}
        if forbidden.intersection(values):
            raise ValueError("Event patch contains repository-owned fields.")
        if retention_days <= 0:
            raise ValueError("retention_days must be positive.")
        pk = self._pk(user)
        now = self._clock()
        created_ms = int(now.timestamp() * 1000)
        event_id = self._id_factory()
        expiry = int(now.timestamp()) + (retention_days * 86_400)
        item = {
            "pk": pk, "sk": event_key(created_ms, event_id), "entity_type": "telemetry",
            "schema_version": 1, "event_id": event_id, "created_at": _iso(now),
            "retention_expires_epoch": expiry, **dict(values),
        }
        item["pk"], item["sk"], item["event_id"] = pk, event_key(created_ms, event_id), event_id
        wire = serialize_item(item)
        self._call(
            self._db.put_item,
            Item=wire,
            ConditionExpression="attribute_not_exists(#pk) AND attribute_not_exists(#sk)",
            ExpressionAttributeNames={"#pk": "pk", "#sk": "sk"},
        )
        return _public_record(wire)

    def get_progress(
        self,
        user: UserContext,
        *,
        scope: str,
        mode: str | None = None,
        skill: str | None = None,
        consistent: bool = False,
    ) -> dict[str, Any] | None:
        projection = ProgressProjection(scope=scope, mode=mode, skill=skill, values={})
        return self._get(user, self._progress_sk(projection), consistent=consistent)

    def finalize_claimed_session(
        self,
        user: UserContext,
        session_id: str,
        *,
        operation_id: str,
        operation_kind: str,
        claim_token: str,
        expected_state_version: int,
        state: Mapping[str, Any],
        report: Mapping[str, Any],
        progress: Sequence[ProgressProjection] = (),
        profile_values: Mapping[str, Any] | None = None,
    ) -> FinalizationResult:
        """Finalize a session only for the current lease owner, in one transaction."""
        existing = self.get_report(user, session_id, consistent=True)
        if existing is not None:
            return FinalizationResult(existing, replayed=True)
        if len(progress) > 3:
            raise ValueError("Finalization supports at most three progress projections.")
        meta = self.get_session_meta(user, session_id, consistent=True)
        if meta is None:
            raise FinalizationConflict("Session does not exist in this owner partition.")
        pk = self._pk(user)
        now = _iso(self._clock())
        profile_action: dict[str, Any] | None = None
        if profile_values is not None:
            current_profile = self.get_profile(user, consistent=True)
            if current_profile is None:
                raise FinalizationConflict("Owner profile does not exist.")
            expected_profile_version = int(current_profile.get("version") or 0)
            forbidden = {"pk", "sk", "entity_type", "schema_version", "version", "created_at", "updated_at"}
            if forbidden.intersection(profile_values):
                raise ValueError("Profile finalization patch contains repository-owned fields.")
            merged_profile = {
                "pk": pk, "sk": profile_key(), "entity_type": "profile",
                "schema_version": int(current_profile.get("schema_version") or 1),
                "version": expected_profile_version + 1,
                "created_at": current_profile.get("created_at", now),
                **{key: value for key, value in current_profile.items() if key not in forbidden},
                **dict(profile_values),
                "updated_at": now,
            }
            profile_action = {"Put": {
                "TableName": self._db.table_name,
                "Item": serialize_item(merged_profile),
                "ConditionExpression": "#version = :profile_expected",
                "ExpressionAttributeNames": {"#version": "version"},
                "ExpressionAttributeValues": serialize_values({
                    ":profile_expected": expected_profile_version,
                }),
            }}
        mode = str(meta["mode"])
        created_ms = int(meta["created_epoch_ms"])
        report_item = {
            "pk": pk, "sk": session_report_key(session_id), "entity_type": "report",
            "schema_version": 1, "session_id": session_id, "report": dict(report), "created_at": now,
            **_retention_fields(report),
        }
        completed_projection = {
            "pk": pk,
            "sk": session_list_key(mode, "completed", created_ms, session_id),
            "entity_type": "session_list", "schema_version": 1, "session_id": session_id,
            "mode": mode, "status": "completed", "title": meta.get("title", ""),
            "created_epoch_ms": created_ms, "created_at": meta.get("created_at", now), "updated_at": now,
            **_retention_fields(report),
            **report_list_summary(report),
        }
        serialize_item({
            "pk": pk, "sk": session_state_key(session_id), "entity_type": "session_state",
            "state": dict(state),
        })
        actions: list[dict[str, Any]] = [
            {"Update": {
                "TableName": self._db.table_name,
                "Key": self._key(pk, session_state_key(session_id)),
                "UpdateExpression": "SET #state = :state, #status = :completed, #version = :next, #updated = :updated REMOVE #kind, #token, #expiry",
                "ConditionExpression": "#status = :active AND #version = :expected AND #kind = :kind_value AND #token = :token_value",
                "ExpressionAttributeNames": {
                    "#state": "state", "#status": "status", "#version": "version", "#updated": "updated_at",
                    "#kind": "operation_kind", "#token": "operation_token", "#expiry": "operation_expires_at",
                },
                "ExpressionAttributeValues": serialize_values({
                    ":state": dict(state), ":completed": "completed", ":next": expected_state_version + 1,
                    ":updated": now, ":active": "active", ":expected": expected_state_version,
                    ":kind_value": operation_kind, ":token_value": claim_token,
                }),
            }},
            {"Update": {
                "TableName": self._db.table_name,
                "Key": self._key(pk, session_meta_key(session_id)),
                "UpdateExpression": "SET #status = :completed, #updated = :updated",
                "ConditionExpression": "#status = :active",
                "ExpressionAttributeNames": {"#status": "status", "#updated": "updated_at"},
                "ExpressionAttributeValues": serialize_values({
                    ":active": "active", ":completed": "completed", ":updated": now,
                }),
            }},
            {"Put": {
                "TableName": self._db.table_name,
                "Item": serialize_item(report_item),
                "ConditionExpression": "attribute_not_exists(#pk) AND attribute_not_exists(#sk)",
                "ExpressionAttributeNames": {"#pk": "pk", "#sk": "sk"},
            }},
            {"Update": {
                "TableName": self._db.table_name,
                "Key": self._key(pk, session_operation_key(session_id, operation_id)),
                "UpdateExpression": "SET #status = :completed, #response = :response, #updated = :updated REMOVE #token, #expiry",
                "ConditionExpression": "#status = :pending AND #kind = :kind_value AND #token = :token_value",
                "ExpressionAttributeNames": {
                    "#status": "status", "#response": "response", "#updated": "updated_at",
                    "#kind": "operation_kind", "#token": "lease_token", "#expiry": "lease_expires_at",
                },
                "ExpressionAttributeValues": serialize_values({
                    ":pending": "pending", ":completed": "completed", ":response": {"completed": True},
                    ":updated": now, ":kind_value": operation_kind, ":token_value": claim_token,
                }),
            }},
        ]
        if profile_action is not None:
            actions.append(profile_action)
        for projection in progress:
            sk = self._progress_sk(projection)
            item = {
                "pk": pk, "sk": sk, "entity_type": "progress", "schema_version": 1,
                "version": projection.expected_version + 1, "applied_session_id": session_id,
                "updated_at": now, **dict(projection.values),
            }
            item["pk"], item["sk"], item["version"] = pk, sk, projection.expected_version + 1
            item.update(self._progress_identity(projection))
            put: dict[str, Any] = {
                "TableName": self._db.table_name, "Item": serialize_item(item),
                "ExpressionAttributeNames": {"#version": "version"},
            }
            if projection.expected_version == 0:
                put["ConditionExpression"] = "attribute_not_exists(#version)"
            else:
                put["ConditionExpression"] = "#version = :progress_expected"
                put["ExpressionAttributeValues"] = serialize_values({
                    ":progress_expected": projection.expected_version,
                })
            actions.append({"Put": put})
        actions.extend([
            {"Delete": {
                "TableName": self._db.table_name,
                "Key": self._key(pk, session_list_key(mode, "active", created_ms, session_id)),
            }},
            {"Put": {
                "TableName": self._db.table_name,
                "Item": serialize_item(completed_projection),
                "ConditionExpression": "attribute_not_exists(#pk) AND attribute_not_exists(#sk)",
                "ExpressionAttributeNames": {"#pk": "pk", "#sk": "sk"},
            }},
            self._session_index_action(
                pk, meta, session_id, status="completed", now=now,
                summary=report_list_summary(report),
            ),
        ])
        try:
            self._call(self._db.transact_write, actions=actions)
        except ClientError as exc:
            if not _is_conditional(exc):
                raise
            canonical = self.get_report(user, session_id, consistent=True)
            if canonical is not None:
                return FinalizationResult(canonical, replayed=True)
            raise FinalizationConflict("Claimed session finalization condition failed.") from exc
        return FinalizationResult(_public_record(serialize_item(report_item)), replayed=False)

    def abandon_session(
        self,
        user: UserContext,
        session_id: str,
        *,
        expected_state_version: int,
        state: Mapping[str, Any] | None = None,
        expected_mode: str | None = None,
    ) -> None:
        """Idempotently abandon an idle session and optionally persist its final snapshot."""
        current = self.get_session_state(user, session_id, consistent=True)
        meta = self.get_session_meta(user, session_id, consistent=True)
        if current is None or meta is None:
            raise SessionConflict("Session does not exist in this owner partition.")
        if expected_mode is not None and meta.get("mode") != expected_mode:
            raise SessionConflict("Session mode does not match expected mode.")
        if current.get("status") == "abandoned" and meta.get("status") == "abandoned":
            return
        if current.get("status") == "completed" or meta.get("status") == "completed":
            raise SessionConflict("A completed session cannot be abandoned.")
        now_value = self._clock()
        if current.get("operation_token") and int(current.get("operation_expires_at") or 0) >= int(now_value.timestamp()):
            raise OperationConflict("Another session operation is still processing.")
        pk = self._pk(user)
        now = _iso(now_value)
        mode, created_ms = str(meta["mode"]), int(meta["created_epoch_ms"])
        abandoned_projection = {
            "pk": pk, "sk": session_list_key(mode, "abandoned", created_ms, session_id),
            "entity_type": "session_list", "schema_version": 1, "session_id": session_id,
            "mode": mode, "status": "abandoned", "title": meta.get("title", ""),
            "created_epoch_ms": created_ms, "created_at": meta.get("created_at", now), "updated_at": now,
        }
        final_state = dict(current.get("state") or {}) if state is None else dict(state)
        serialize_item({
            "pk": pk, "sk": session_state_key(session_id), "entity_type": "session_state",
            "state": final_state,
        })
        actions = [
            {"Update": {
                "TableName": self._db.table_name,
                "Key": self._key(pk, session_state_key(session_id)),
                "UpdateExpression": "SET #state = :state, #status = :abandoned, #version = :next, #updated = :updated REMOVE #kind, #token, #expiry",
                "ConditionExpression": "#status = :active AND #version = :expected AND (attribute_not_exists(#token) OR #expiry < :now_epoch)",
                "ExpressionAttributeNames": {
                    "#state": "state", "#status": "status", "#version": "version", "#updated": "updated_at",
                    "#kind": "operation_kind", "#token": "operation_token", "#expiry": "operation_expires_at",
                },
                "ExpressionAttributeValues": serialize_values({
                    ":state": final_state, ":abandoned": "abandoned", ":next": expected_state_version + 1,
                    ":updated": now, ":active": "active", ":expected": expected_state_version,
                    ":now_epoch": int(now_value.timestamp()),
                }),
            }},
            {"Update": {
                "TableName": self._db.table_name,
                "Key": self._key(pk, session_meta_key(session_id)),
                "UpdateExpression": "SET #status = :abandoned, #updated = :updated",
                "ConditionExpression": "#status = :active",
                "ExpressionAttributeNames": {"#status": "status", "#updated": "updated_at"},
                "ExpressionAttributeValues": serialize_values({
                    ":active": "active", ":abandoned": "abandoned", ":updated": now,
                }),
            }},
            {"Delete": {
                "TableName": self._db.table_name,
                "Key": self._key(pk, session_list_key(mode, "active", created_ms, session_id)),
            }},
            {"Put": {
                "TableName": self._db.table_name,
                "Item": serialize_item(abandoned_projection),
                "ConditionExpression": "attribute_not_exists(#pk) AND attribute_not_exists(#sk)",
                "ExpressionAttributeNames": {"#pk": "pk", "#sk": "sk"},
            }},
            self._session_index_action(pk, meta, session_id, status="abandoned", now=now),
        ]
        try:
            self._call(self._db.transact_write, actions=actions)
        except ClientError as exc:
            if not _is_conditional(exc):
                raise
            raced = self.get_session_state(user, session_id, consistent=True)
            if raced and raced.get("status") == "abandoned":
                return
            raise SessionConflict("Session abandon condition failed.") from exc

    def get_report(self, user: UserContext, session_id: str, *, consistent: bool = False) -> dict[str, Any] | None:
        return self._get(user, session_report_key(session_id), consistent=consistent)

    def put_artifact(
        self,
        user: UserContext,
        *,
        doc_type: str,
        filename: str,
        parsed_content: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Store one owner-scoped parsed document under a server-generated ID."""
        pk = self._pk(user)
        artifact_id = self._id_factory()
        now = _iso(self._clock())
        item = {
            "pk": pk, "sk": artifact_key(artifact_id), "entity_type": "artifact",
            "schema_version": 1, "artifact_id": artifact_id, "doc_type": doc_type,
            "filename": filename, "parsed_content": dict(parsed_content),
            "created_at": now, "updated_at": now,
        }
        wire = serialize_item(item)
        self._call(
            self._db.put_item,
            Item=wire,
            ConditionExpression="attribute_not_exists(#pk) AND attribute_not_exists(#sk)",
            ExpressionAttributeNames={"#pk": "pk", "#sk": "sk"},
        )
        return _public_record(wire)

    def get_artifact(self, user: UserContext, artifact_id: str, *, consistent: bool = False) -> dict[str, Any] | None:
        return self._get(user, artifact_key(artifact_id), consistent=consistent)

    def get_session_feedback(self, user: UserContext, session_id: str, *, consistent: bool = False) -> dict[str, Any] | None:
        return self._get(user, session_feedback_key(session_id), consistent=consistent)

    def put_session_feedback(
        self,
        user: UserContext,
        session_id: str,
        *,
        feedback: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Store one owner-scoped coaching analysis, replacing any prior run."""
        pk = self._pk(user)
        now = _iso(self._clock())
        existing = self._get(user, session_feedback_key(session_id), consistent=True)
        item = {
            "pk": pk, "sk": session_feedback_key(session_id), "entity_type": "feedback",
            "schema_version": 1, "session_id": session_id, "feedback": dict(feedback),
            "created_at": (existing or {}).get("created_at", now), "updated_at": now,
        }
        wire = serialize_item(item)
        self._call(self._db.put_item, Item=wire)
        return _public_record(wire)

    @staticmethod
    def _progress_identity(projection: ProgressProjection) -> dict[str, Any]:
        """Make each progress card self-describing so readers need no key parsing."""
        identity: dict[str, Any] = {"scope": projection.scope}
        if projection.mode:
            identity["mode"] = projection.mode
        if projection.skill:
            identity["skill"] = projection.skill
        return identity

    def _progress_sk(self, projection: ProgressProjection) -> str:
        if projection.scope == "overall":
            return progress_overall_key()
        if projection.scope == "mode" and projection.mode:
            return progress_mode_key(projection.mode)
        if projection.scope == "skill" and projection.mode and projection.skill:
            return progress_skill_key(projection.mode, projection.skill)
        raise ValueError("Invalid progress projection scope.")

    def finalize_session(
        self,
        user: UserContext,
        session_id: str,
        *,
        expected_state_version: int,
        report: Mapping[str, Any],
        progress: Sequence[ProgressProjection] = (),
    ) -> FinalizationResult:
        """Atomically finalize once; retries return the canonical stored report."""
        existing = self.get_report(user, session_id, consistent=True)
        if existing is not None:
            return FinalizationResult(existing, replayed=True)
        if len(progress) > 3:
            raise ValueError("Finalization supports at most three progress projections.")
        meta = self.get_session_meta(user, session_id, consistent=True)
        if meta is None:
            raise FinalizationConflict("Session does not exist in this owner partition.")
        pk = self._pk(user)
        now = _iso(self._clock())
        mode = str(meta["mode"])
        created_ms = int(meta["created_epoch_ms"])
        active_list_sk = session_list_key(mode, "active", created_ms, session_id)
        completed_list_sk = session_list_key(mode, "completed", created_ms, session_id)
        report_item = {
            "pk": pk, "sk": session_report_key(session_id), "entity_type": "report",
            "schema_version": 1, "session_id": session_id, "report": dict(report), "created_at": now,
            **_retention_fields(report),
        }
        completed_projection = {
            "pk": pk, "sk": completed_list_sk, "entity_type": "session_list", "schema_version": 1,
            "session_id": session_id, "mode": mode, "status": "completed", "title": meta.get("title", ""),
            "created_epoch_ms": created_ms, "created_at": meta.get("created_at", now), "updated_at": now,
            **_retention_fields(report),
            **report_list_summary(report),
        }
        values = serialize_values({
            ":active": "active", ":completed": "completed", ":expected": expected_state_version,
            ":next": expected_state_version + 1, ":updated": now,
        })
        actions: list[dict[str, Any]] = [
            {"Update": {
                "TableName": self._db.table_name, "Key": self._key(pk, session_state_key(session_id)),
                "UpdateExpression": "SET #status = :completed, #version = :next, #updated = :updated",
                "ConditionExpression": "#status = :active AND #version = :expected",
                "ExpressionAttributeNames": {"#status": "status", "#version": "version", "#updated": "updated_at"},
                "ExpressionAttributeValues": values,
            }},
            {"Update": {
                "TableName": self._db.table_name, "Key": self._key(pk, session_meta_key(session_id)),
                "UpdateExpression": "SET #status = :completed, #updated = :updated",
                "ConditionExpression": "#status = :active",
                "ExpressionAttributeNames": {"#status": "status", "#updated": "updated_at"},
                "ExpressionAttributeValues": serialize_values({":active": "active", ":completed": "completed", ":updated": now}),
            }},
            {"Put": {
                "TableName": self._db.table_name, "Item": serialize_item(report_item),
                "ConditionExpression": "attribute_not_exists(#pk) AND attribute_not_exists(#sk)",
                "ExpressionAttributeNames": {"#pk": "pk", "#sk": "sk"},
            }},
        ]
        for projection in progress:
            if projection.expected_version < 0:
                raise ValueError("Progress expected_version cannot be negative.")
            sk = self._progress_sk(projection)
            item = {
                "pk": pk, "sk": sk, "entity_type": "progress", "schema_version": 1,
                "version": projection.expected_version + 1, "applied_session_id": session_id,
                "updated_at": now, **dict(projection.values),
            }
            item["pk"], item["sk"], item["version"] = pk, sk, projection.expected_version + 1
            item.update(self._progress_identity(projection))
            put: dict[str, Any] = {
                "TableName": self._db.table_name, "Item": serialize_item(item),
                "ExpressionAttributeNames": {"#version": "version"},
            }
            if projection.expected_version == 0:
                put["ConditionExpression"] = "attribute_not_exists(#version)"
            else:
                put["ConditionExpression"] = "#version = :expected"
                put["ExpressionAttributeValues"] = serialize_values({":expected": projection.expected_version})
            actions.append({"Put": put})
        actions.extend([
            {"Delete": {"TableName": self._db.table_name, "Key": self._key(pk, active_list_sk)}},
            {"Put": {
                "TableName": self._db.table_name, "Item": serialize_item(completed_projection),
                "ConditionExpression": "attribute_not_exists(#pk) AND attribute_not_exists(#sk)",
                "ExpressionAttributeNames": {"#pk": "pk", "#sk": "sk"},
            }},
            self._session_index_action(
                pk, meta, session_id, status="completed", now=now,
                summary=report_list_summary(report),
            ),
        ])
        try:
            self._call(self._db.transact_write, actions=actions)
        except ClientError as exc:
            if not _is_conditional(exc):
                raise
            canonical = self.get_report(user, session_id, consistent=True)
            if canonical is not None:
                return FinalizationResult(canonical, replayed=True)
            raise FinalizationConflict("Session finalization condition failed.") from exc
        return FinalizationResult(_public_record(serialize_item(report_item)), replayed=False)

    def abandon_interview_session(
        self,
        user: UserContext,
        session_id: str,
        *,
        expected_state_version: int,
        state: Mapping[str, Any],
    ) -> None:
        """Compatibility alias for the mode-checked generic abandonment API."""
        self.abandon_session(
            user,
            session_id,
            expected_state_version=expected_state_version,
            state=state,
            expected_mode="interview",
        )

    def export_owner_page(
        self,
        user: UserContext,
        *,
        limit: int = 100,
        cursor: str | None = None,
    ) -> Page:
        """Query one exact owner partition; the cursor never carries an owner key."""
        if not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100.")
        pk = self._pk(user)
        request: dict[str, Any] = {
            "KeyConditionExpression": "#pk = :pk",
            "ExpressionAttributeNames": {"#pk": "pk"},
            "ExpressionAttributeValues": serialize_values({":pk": pk}),
            "Limit": limit,
        }
        if cursor:
            request["ExclusiveStartKey"] = self._key(pk, _cursor_decode(cursor))
        response = self._call(self._db.query, **request)
        items = tuple(_public_record(item) for item in response.get("Items", ()))
        last_key = response.get("LastEvaluatedKey")
        next_cursor = _cursor_encode(deserialize_item(last_key)["sk"]) if last_key else None
        return Page(items, next_cursor)

    def delete_owner_page(
        self,
        user: UserContext,
        *,
        limit: int = 100,
        cursor: str | None = None,
        max_unprocessed_retries: int = 4,
    ) -> DeletePageResult:
        """Query then delete one owner page in service-limited batches of 25."""
        if not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100.")
        pk = self._pk(user)
        request: dict[str, Any] = {
            "KeyConditionExpression": "#pk = :pk",
            "ExpressionAttributeNames": {"#pk": "pk"},
            "ExpressionAttributeValues": serialize_values({":pk": pk}),
            "ProjectionExpression": "#pk, #sk",
            "Limit": limit,
        }
        request["ExpressionAttributeNames"]["#sk"] = "sk"
        if cursor:
            request["ExclusiveStartKey"] = self._key(pk, _cursor_decode(cursor))
        response = self._call(self._db.query, **request)
        keys = [{"pk": item["pk"], "sk": item["sk"]} for item in response.get("Items", ())]
        deleted = 0
        for offset in range(0, len(keys), 25):
            pending = keys[offset:offset + 25]
            for attempt in range(max_unprocessed_retries + 1):
                result = self._call(self._db.batch_delete, keys=pending)
                unprocessed = result.get("UnprocessedItems", {}).get(self._db.table_name, ())
                if not unprocessed:
                    deleted += len(pending)
                    break
                pending = [entry["DeleteRequest"]["Key"] for entry in unprocessed]
                if attempt == max_unprocessed_retries:
                    raise DynamoDBUnavailable("DynamoDB did not complete the owner deletion batch.")
                time.sleep(min(0.05 * (2**attempt), 0.4))
        last_key = response.get("LastEvaluatedKey")
        next_cursor = _cursor_encode(deserialize_item(last_key)["sk"]) if last_key else None
        return DeletePageResult(deleted, next_cursor)
