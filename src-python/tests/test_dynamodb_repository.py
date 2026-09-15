"""Focused contract tests for the owner-scoped DynamoDB foundation."""

from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime
from typing import Any
from unittest.mock import patch

import pytest
from botocore.exceptions import ClientError
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.requests import Request

from app.auth import UserContext
from app.config import Settings
from app.dynamodb_client import DynamoDBClientAdapter, create_dynamodb_adapter
from app.dynamodb_codec import ItemTooLarge, deserialize_item, serialize_item, serialize_values
from app.dynamodb_dependencies import get_current_user, get_dynamodb_repository
from app.dynamodb_repository import (
    DynamoDBRepository,
    FinalizationConflict,
    OperationConflict,
    ProgressProjection,
    SessionConflict,
    StateConflict,
    VocabularyConflict,
)


def _conditional(operation: str = "Write") -> ClientError:
    return ClientError(
        {"Error": {"Code": "ConditionalCheckFailedException", "Message": "condition"}},
        operation,
    )


def _transaction_conflict() -> ClientError:
    return ClientError(
        {"Error": {"Code": "TransactionCanceledException", "Message": "cancelled"}},
        "TransactWriteItems",
    )


class RecordingDynamoClient:
    """Small deterministic low-level fake supporting the repository expressions."""

    def __init__(self) -> None:
        self.items: dict[tuple[str, str], dict[str, Any]] = {}
        self.calls: list[tuple[str, dict[str, Any]]] = []

    @staticmethod
    def _plain(values: dict[str, Any] | None) -> dict[str, Any]:
        return deserialize_item(values or {})

    @staticmethod
    def _key(wire: dict[str, Any]) -> tuple[str, str]:
        plain = deserialize_item(wire)
        return str(plain["pk"]), str(plain["sk"])

    @staticmethod
    def _condition_matches(request: dict[str, Any], existing: dict[str, Any] | None) -> bool:
        expression = request.get("ConditionExpression")
        if not expression:
            return True
        names = request.get("ExpressionAttributeNames", {})
        values = RecordingDynamoClient._plain(request.get("ExpressionAttributeValues"))
        plain = deserialize_item(existing) if existing else {}

        def strip_group(text: str) -> str:
            text = text.strip()
            while text.startswith("(") and text.endswith(")"):
                depth = 0
                wraps = True
                for index, char in enumerate(text):
                    depth += 1 if char == "(" else -1 if char == ")" else 0
                    if depth == 0 and index != len(text) - 1:
                        wraps = False
                        break
                if not wraps:
                    break
                text = text[1:-1].strip()
            return text

        def split_top(text: str, operator: str) -> list[str]:
            parts: list[str] = []
            depth = 0
            start = 0
            marker = f" {operator} "
            index = 0
            while index <= len(text) - len(marker):
                char = text[index]
                depth += 1 if char == "(" else -1 if char == ")" else 0
                if depth == 0 and text[index:index + len(marker)] == marker:
                    parts.append(text[start:index])
                    index += len(marker)
                    start = index
                    continue
                index += 1
            if parts:
                parts.append(text[start:])
            return parts

        def evaluate(text: str) -> bool:
            text = strip_group(text)
            and_parts = split_top(text, "AND")
            if and_parts:
                return all(evaluate(part) for part in and_parts)
            or_parts = split_top(text, "OR")
            if or_parts:
                return any(evaluate(part) for part in or_parts)
            if text.startswith("attribute_not_exists("):
                alias = text[len("attribute_not_exists("):-1]
                return names.get(alias, alias) not in plain
            for operator in ("<", "="):
                if operator in text:
                    left, right = (part.strip() for part in text.split(operator, 1))
                    actual = plain.get(names.get(left, left))
                    expected = values[right]
                    return actual < expected if operator == "<" else actual == expected
            raise AssertionError(f"Unsupported condition: {text}")

        return evaluate(expression)

    @staticmethod
    def _split_clauses(text: str) -> list[str]:
        """Split on commas that are not inside a function call such as if_not_exists()."""
        parts: list[str] = []
        depth = 0
        current = ""
        for char in text:
            depth += 1 if char == "(" else -1 if char == ")" else 0
            if char == "," and depth == 0:
                parts.append(current)
                current = ""
                continue
            current += char
        parts.append(current)
        return [part.strip() for part in parts if part.strip()]

    @staticmethod
    def _sections(expression: str) -> dict[str, str]:
        """Split one update expression into its SET / REMOVE / ADD clauses."""
        markers = [(expression.find(f"{name} "), name) for name in ("SET", "REMOVE", "ADD")]
        found = sorted((index, name) for index, name in markers if index >= 0)
        sections: dict[str, str] = {}
        for position, (index, name) in enumerate(found):
            end = found[position + 1][0] if position + 1 < len(found) else len(expression)
            sections[name] = expression[index + len(name):end].strip()
        return sections

    @staticmethod
    def _updated_item(request: dict[str, Any], existing: dict[str, Any]) -> dict[str, Any]:
        plain = deserialize_item(existing)
        names = request.get("ExpressionAttributeNames", {})
        values = RecordingDynamoClient._plain(request.get("ExpressionAttributeValues"))
        sections = RecordingDynamoClient._sections(request["UpdateExpression"])
        for assignment in RecordingDynamoClient._split_clauses(sections.get("SET", "")):
            left, right = (part.strip() for part in assignment.split("=", 1))
            name = names.get(left, left)
            if right.startswith("if_not_exists("):
                target, fallback = (part.strip() for part in right[len("if_not_exists("):-1].split(","))
                plain[name] = plain.get(names.get(target, target), values[fallback])
            else:
                plain[name] = values[right]
        for alias in RecordingDynamoClient._split_clauses(sections.get("REMOVE", "")):
            plain.pop(names.get(alias, alias), None)
        for addition in RecordingDynamoClient._split_clauses(sections.get("ADD", "")):
            left, right = (part.strip() for part in addition.split(None, 1))
            name = names.get(left, left)
            plain[name] = (plain.get(name) or 0) + values[right]
        entity = str(plain["entity_type"])
        return serialize_item(plain, entity_type=entity)

    def get_item(self, **request: Any) -> dict[str, Any]:
        self.calls.append(("get_item", deepcopy(request)))
        item = self.items.get(self._key(request["Key"]))
        return {"Item": deepcopy(item)} if item else {}

    def put_item(self, **request: Any) -> dict[str, Any]:
        self.calls.append(("put_item", deepcopy(request)))
        key = self._key(request["Item"])
        if not self._condition_matches(request, self.items.get(key)):
            raise _conditional("PutItem")
        self.items[key] = deepcopy(request["Item"])
        return {}

    def update_item(self, **request: Any) -> dict[str, Any]:
        self.calls.append(("update_item", deepcopy(request)))
        key = self._key(request["Key"])
        existing = self.items.get(key)
        if not self._condition_matches(request, existing):
            raise _conditional("UpdateItem")
        # DynamoDB's UpdateItem creates a missing item rather than failing.
        base = existing if existing is not None else serialize_values({"pk": key[0], "sk": key[1]})
        updated = self._updated_item(request, base)
        self.items[key] = updated
        return {"Attributes": deepcopy(updated)} if request.get("ReturnValues") == "ALL_NEW" else {}

    def delete_item(self, **request: Any) -> dict[str, Any]:
        self.calls.append(("delete_item", deepcopy(request)))
        key = self._key(request["Key"])
        existing = self.items.get(key)
        if existing is None or not self._condition_matches(request, existing):
            raise _conditional("DeleteItem")
        del self.items[key]
        return {}

    def query(self, **request: Any) -> dict[str, Any]:
        self.calls.append(("query", deepcopy(request)))
        values = self._plain(request["ExpressionAttributeValues"])
        pk = values[":pk"]
        prefix = values.get(":prefix", "")
        matching = sorted(
            (item for (item_pk, item_sk), item in self.items.items() if item_pk == pk and item_sk.startswith(prefix)),
            key=lambda item: deserialize_item(item)["sk"],
        )
        start = request.get("ExclusiveStartKey")
        if start:
            start_sk = self._key(start)[1]
            matching = [item for item in matching if deserialize_item(item)["sk"] > start_sk]
        limit = request["Limit"]
        page = matching[:limit]
        response: dict[str, Any] = {"Items": deepcopy(page)}
        if len(matching) > limit:
            last = deserialize_item(page[-1])
            response["LastEvaluatedKey"] = serialize_item(
                {"pk": last["pk"], "sk": last["sk"], "entity_type": last["entity_type"]},
                entity_type=last["entity_type"],
            )
            response["LastEvaluatedKey"] = {
                "pk": response["LastEvaluatedKey"]["pk"],
                "sk": response["LastEvaluatedKey"]["sk"],
            }
        return response

    def transact_write_items(self, **request: Any) -> dict[str, Any]:
        self.calls.append(("transact_write_items", deepcopy(request)))
        staged = deepcopy(self.items)
        try:
            for action in request["TransactItems"]:
                kind, body = next(iter(action.items()))
                if kind == "Put":
                    key = self._key(body["Item"])
                    if not self._condition_matches(body, staged.get(key)):
                        raise _conditional()
                    staged[key] = deepcopy(body["Item"])
                elif kind == "Update":
                    key = self._key(body["Key"])
                    existing = staged.get(key)
                    if existing is None or not self._condition_matches(body, existing):
                        raise _conditional()
                    staged[key] = self._updated_item(body, existing)
                elif kind == "Delete":
                    staged.pop(self._key(body["Key"]), None)
                else:  # pragma: no cover - catches accidental API expansion
                    raise AssertionError(f"Unexpected transaction action: {kind}")
        except ClientError as exc:
            raise _transaction_conflict() from exc
        self.items = staged
        return {}

    def batch_write_item(self, **request: Any) -> dict[str, Any]:
        self.calls.append(("batch_write_item", deepcopy(request)))
        for entries in request["RequestItems"].values():
            for entry in entries:
                self.items.pop(self._key(entry["DeleteRequest"]["Key"]), None)
        return {"UnprocessedItems": {}}


@pytest.fixture
def client() -> RecordingDynamoClient:
    return RecordingDynamoClient()


@pytest.fixture
def repository(client: RecordingDynamoClient) -> DynamoDBRepository:
    ids = iter([f"opaque-{index}" for index in range(100)])
    return DynamoDBRepository(
        DynamoDBClientAdapter(client, "test-table"),
        id_factory=lambda: next(ids),
        clock=lambda: datetime(2026, 9, 14, 10, 0, tzinfo=UTC),
    )


def _all_physical_pks(value: Any) -> list[str]:
    found: list[str] = []
    if isinstance(value, dict):
        if set(value) == {"S"} and isinstance(value["S"], str) and value["S"].startswith("USER#"):
            found.append(value["S"])
        for child in value.values():
            found.extend(_all_physical_pks(child))
    elif isinstance(value, list):
        for child in value:
            found.extend(_all_physical_pks(child))
    return found


def test_every_request_key_is_derived_from_user_context_and_no_scan_exists(
    repository: DynamoDBRepository,
    client: RecordingDynamoClient,
) -> None:
    alice = UserContext(user_id="alice")
    created = repository.create_session(alice, mode="interview", initial_state={"step": 1})
    repository.get_session_meta(alice, created.session_id)
    repository.get_session_state(alice, created.session_id)
    repository.list_recent_sessions(alice, mode="interview", status="active")
    repository.export_owner_page(alice)

    assert client.calls
    for operation, request in client.calls:
        assert operation != "scan"
        physical_pks = _all_physical_pks(request)
        assert physical_pks, f"{operation} issued without an owner-scoped physical key"
        assert set(physical_pks) == {"USER#alice"}
    assert not hasattr(DynamoDBClientAdapter(client, "test-table"), "scan")


def test_cross_user_exact_lookup_is_absent_and_same_operation_id_is_independent(
    repository: DynamoDBRepository,
) -> None:
    alice, bob = UserContext(user_id="alice"), UserContext(user_id="bob")
    session = repository.create_session(alice, mode="conversation", initial_state={})

    assert repository.get_session_meta(bob, session.session_id) is None
    alice_claim = repository.claim_operation(
        alice, session.session_id, operation_id="opaque-shared", request_hash="hash-a"
    )
    bob_claim = repository.claim_operation(
        bob, session.session_id, operation_id="opaque-shared", request_hash="hash-b"
    )
    assert alice_claim.claim_token != bob_claim.claim_token
    repository.complete_operation(
        alice,
        session.session_id,
        "opaque-shared",
        request_hash="hash-a",
        claim_token=alice_claim.claim_token or "",
        response={"answer": "alice"},
    )
    assert repository.replay_operation(
        bob, session.session_id, "opaque-shared", request_hash="hash-b"
    ) is None


def test_size_guards_reject_oversize_state_report_replay_and_small_items() -> None:
    base = {"pk": "USER#alice", "sk": "X"}
    with pytest.raises(ItemTooLarge):
        serialize_item({**base, "entity_type": "session_state", "state": {"text": "x" * (65 * 1024)}})
    with pytest.raises(ItemTooLarge):
        serialize_item({**base, "entity_type": "report", "report": {"text": "x" * (65 * 1024)}})
    with pytest.raises(ItemTooLarge):
        serialize_item({**base, "entity_type": "operation", "response": {"text": "x" * (9 * 1024)}})
    with pytest.raises(ItemTooLarge):
        serialize_item({**base, "entity_type": "telemetry", "event": "x" * 1100})


def test_state_compare_and_set_is_atomic(repository: DynamoDBRepository) -> None:
    user = UserContext(user_id="alice")
    session = repository.create_session(user, mode="interview", initial_state={"step": 1})

    updated = repository.compare_and_set_state(
        user, session.session_id, expected_version=1, state={"step": 2}
    )
    assert updated["version"] == 2
    assert updated["state"] == {"step": 2}
    with pytest.raises(StateConflict):
        repository.compare_and_set_state(
            user, session.session_id, expected_version=1, state={"step": 99}
        )
    assert repository.get_session_state(user, session.session_id, consistent=True)["state"] == {"step": 2}


def test_finalization_is_atomic_idempotent_and_updates_progress_and_list(
    repository: DynamoDBRepository,
) -> None:
    user = UserContext(user_id="alice")
    session = repository.create_session(user, mode="interview", initial_state={"step": 1}, title="Mock")
    projection = ProgressProjection(
        scope="overall",
        expected_version=0,
        values={"completed_sessions": 1, "average_score": 80},
    )

    first = repository.finalize_session(
        user,
        session.session_id,
        expected_state_version=1,
        report={"score": 80},
        progress=[projection],
    )
    second = repository.finalize_session(
        user,
        session.session_id,
        expected_state_version=1,
        report={"score": 1},
        progress=[projection],
    )

    assert first.replayed is False
    assert second.replayed is True
    assert second.report["report"] == {"score": 80}
    assert repository.get_session_state(user, session.session_id)["status"] == "completed"
    assert repository.list_recent_sessions(user, mode="interview", status="active").items == ()
    completed = repository.list_recent_sessions(user, mode="interview", status="completed").items
    assert len(completed) == 1
    exported = repository.export_owner_page(user).items
    progress_items = [item for item in exported if item["entity_type"] == "progress"]
    assert progress_items == [pytest.approx({
        "entity_type": "progress", "schema_version": 1, "version": 1,
        "applied_session_id": session.session_id, "completed_sessions": 1,
        "average_score": 80, "updated_at": "2026-09-14T10:00:00Z",
        # Each card records its own scope so readers never parse sort keys.
        "scope": "overall",
    })]


def test_finalization_conflict_leaves_no_partial_writes(repository: DynamoDBRepository) -> None:
    user = UserContext(user_id="alice")
    session = repository.create_session(user, mode="interview", initial_state={})
    with pytest.raises(FinalizationConflict):
        repository.finalize_session(
            user, session.session_id, expected_state_version=99, report={"score": 80}
        )
    assert repository.get_report(user, session.session_id) is None
    assert repository.get_session_state(user, session.session_id)["status"] == "active"


def test_owner_delete_is_partition_query_and_batches_at_most_25(
    repository: DynamoDBRepository,
    client: RecordingDynamoClient,
) -> None:
    user = UserContext(user_id="alice")
    for index in range(30):
        repository.claim_operation(
            user, "session", operation_id=f"op-{index}", request_hash=f"hash-{index}"
        )
    result = repository.delete_owner_page(user)
    assert result.deleted_count == 30
    assert repository.export_owner_page(user).items == ()
    batches = [request for operation, request in client.calls if operation == "batch_write_item"]
    assert [len(request["RequestItems"]["test-table"]) for request in batches] == [25, 5]


def test_dependencies_fail_closed_without_middleware_or_repository(repository: DynamoDBRepository) -> None:
    app = FastAPI()
    request = Request({"type": "http", "method": "GET", "path": "/", "headers": [], "app": app})
    with pytest.raises(Exception) as user_error:
        get_current_user(request)
    assert user_error.value.status_code == 401
    with pytest.raises(Exception) as repository_error:
        get_dynamodb_repository(request)
    assert repository_error.value.status_code == 503
    request.state.current_user = UserContext(user_id="alice")
    app.state.dynamodb_repository = repository
    assert get_current_user(request).user_id == "alice"
    assert get_dynamodb_repository(request) is repository


def test_client_factory_honors_region_table_and_local_endpoint_without_provisioning() -> None:
    config = Settings(
        dynamodb_table_name="local-table",
        dynamodb_region="ap-south-1",
        dynamodb_endpoint_url="http://127.0.0.1:8000",
        aws_access_key_id="",
        aws_secret_access_key="",
    )
    with patch("app.dynamodb_client.boto3.client", return_value=object()) as factory:
        adapter = create_dynamodb_adapter(config)
    assert adapter.table_name == "local-table"
    factory.assert_called_once_with(
        "dynamodb",
        region_name="ap-south-1",
        endpoint_url="http://127.0.0.1:8000",
        aws_access_key_id="local",
        aws_secret_access_key="local",
    )


def test_session_operation_serializes_turns_and_commits_replay_atomically(
    repository: DynamoDBRepository,
) -> None:
    user = UserContext(user_id="alice")
    session = repository.create_session(
        user,
        mode="interview",
        initial_state={"orchestrator": {"turn_count": 0}},
    )
    first = repository.claim_session_operation(
        user,
        session.session_id,
        operation_id="turn-a",
        operation_kind="turn",
        request_hash="audio-a",
        lease_seconds=60,
    )
    assert first.base_state_version == 1
    assert first.state["orchestrator"]["turn_count"] == 0
    with pytest.raises(OperationConflict, match="Another session operation"):
        repository.claim_session_operation(
            user,
            session.session_id,
            operation_id="turn-b",
            operation_kind="turn",
            request_hash="audio-b",
            lease_seconds=60,
        )

    repository.renew_session_operation(
        user,
        session.session_id,
        "turn-a",
        operation_kind="turn",
        claim_token=first.claim_token or "",
        lease_seconds=60,
    )
    response = {"response_text": "Next question?", "turn_count": 1}
    repository.complete_session_turn(
        user,
        session.session_id,
        "turn-a",
        request_hash="audio-a",
        operation_kind="turn",
        claim_token=first.claim_token or "",
        expected_state_version=first.base_state_version,
        state={"orchestrator": {"turn_count": 1}},
        turn_entries=[
            {"role": "user", "text": "My answer"},
            {"role": "assistant", "text": "Next question?"},
        ],
        response=response,
    )

    state = repository.get_session_state(user, session.session_id, consistent=True)
    assert state is not None
    assert state["version"] == 2
    assert state["state"]["orchestrator"]["turn_count"] == 1
    assert "operation_token" not in state
    turns = repository.list_session_turns(user, session.session_id).items
    assert len(turns) == 1
    assert turns[0]["entries"][0]["text"] == "My answer"
    replay = repository.claim_session_operation(
        user,
        session.session_id,
        operation_id="turn-a",
        operation_kind="turn",
        request_hash="audio-a",
    )
    assert replay.is_replay
    assert replay.replay_response == response
    with pytest.raises(OperationConflict, match="different request"):
        repository.claim_session_operation(
            user,
            session.session_id,
            operation_id="turn-a",
            operation_kind="turn",
            request_hash="changed-audio",
        )


def test_failed_session_operation_retains_hash_binding_and_can_be_reclaimed(
    repository: DynamoDBRepository,
) -> None:
    user = UserContext(user_id="alice")
    session = repository.create_session(user, mode="interview", initial_state={})
    claim = repository.claim_session_operation(
        user,
        session.session_id,
        operation_id="stable-turn",
        operation_kind="turn",
        request_hash="stable-hash",
    )
    repository.release_session_operation(
        user,
        session.session_id,
        "stable-turn",
        operation_kind="turn",
        claim_token=claim.claim_token or "",
    )
    with pytest.raises(OperationConflict, match="different request"):
        repository.claim_session_operation(
            user,
            session.session_id,
            operation_id="stable-turn",
            operation_kind="turn",
            request_hash="different-hash",
        )
    reclaimed = repository.claim_session_operation(
        user,
        session.session_id,
        operation_id="stable-turn",
        operation_kind="turn",
        request_hash="stable-hash",
    )
    assert reclaimed.claim_token and reclaimed.claim_token != claim.claim_token


def test_claimed_finalization_uses_checkpoint_and_is_canonical(
    repository: DynamoDBRepository,
) -> None:
    user = UserContext(user_id="alice")
    session = repository.create_session(
        user,
        mode="interview",
        initial_state={"finalization_status": "idle"},
    )
    claim = repository.claim_session_operation(
        user,
        session.session_id,
        operation_id="finalize",
        operation_kind="finalize",
        request_hash="finalize-v1",
    )
    checkpoint = {
        **claim.state,
        "finalization_status": "processing",
        "finalization_payload": {"overall_score": 81},
    }
    repository.checkpoint_session_operation(
        user,
        session.session_id,
        operation_kind="finalize",
        claim_token=claim.claim_token or "",
        expected_state_version=claim.base_state_version,
        state=checkpoint,
    )
    result = repository.finalize_claimed_session(
        user,
        session.session_id,
        operation_id="finalize",
        operation_kind="finalize",
        claim_token=claim.claim_token or "",
        expected_state_version=claim.base_state_version,
        state={"finalization_status": "completed"},
        report={"overall_score": 81},
        progress=[ProgressProjection(
            scope="mode",
            mode="interview",
            values={"completed_sessions": 1, "latest_score": 81},
        )],
    )
    assert result.replayed is False
    assert result.report["report"] == {"overall_score": 81}
    assert repository.get_session_state(user, session.session_id)["status"] == "completed"
    assert repository.get_progress(user, scope="mode", mode="interview")["latest_score"] == 81
    second = repository.finalize_claimed_session(
        user,
        session.session_id,
        operation_id="finalize",
        operation_kind="finalize",
        claim_token="not-the-owner",
        expected_state_version=claim.base_state_version,
        state={},
        report={"overall_score": 1},
    )
    assert second.replayed is True
    assert second.report["report"]["overall_score"] == 81


def test_generic_abandon_is_mode_checked_owner_scoped_and_idempotent(
    repository: DynamoDBRepository,
) -> None:
    alice, bob = UserContext(user_id="alice"), UserContext(user_id="bob")
    session = repository.create_session(alice, mode="interview", initial_state={"step": 1})
    with pytest.raises(SessionConflict, match="does not exist"):
        repository.abandon_session(
            bob,
            session.session_id,
            expected_state_version=1,
            state={},
            expected_mode="interview",
        )
    with pytest.raises(SessionConflict, match="mode does not match"):
        repository.abandon_session(
            alice,
            session.session_id,
            expected_state_version=1,
            state={},
            expected_mode="fundamentals",
        )
    claim = repository.claim_session_operation(
        alice,
        session.session_id,
        operation_id="turn-a",
        operation_kind="turn",
        request_hash="hash-a",
        expected_mode="interview",
    )
    with pytest.raises(OperationConflict, match="still processing"):
        repository.abandon_session(
            alice,
            session.session_id,
            expected_state_version=1,
            state={},
            expected_mode="interview",
        )
    repository.release_session_operation(
        alice,
        session.session_id,
        "turn-a",
        operation_kind="turn",
        claim_token=claim.claim_token or "",
    )
    repository.abandon_session(
        alice,
        session.session_id,
        expected_state_version=1,
        state={"step": 2},
        expected_mode="interview",
    )
    repository.abandon_session(
        alice,
        session.session_id,
        expected_state_version=2,
        state={"ignored_on_replay": True},
        expected_mode="interview",
    )
    stored = repository.get_session_state(alice, session.session_id)
    assert stored["status"] == "abandoned"
    assert stored["version"] == 2
    assert stored["state"] == {"step": 2}
    assert repository.get_report(alice, session.session_id) is None


def test_mulaqat_routes_hide_cross_owner_session_before_capability_check(
    repository: DynamoDBRepository,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.config import settings
    from app.routes import interview as interview_routes

    monkeypatch.setattr(settings, "persistence_backend", "dynamodb")
    app = FastAPI()
    app.state.dynamodb_repository = repository

    @app.middleware("http")
    async def inject_identity(request, call_next):
        user_id = request.headers.get("x-test-user")
        if user_id:
            request.state.current_user = UserContext(user_id=user_id)
        return await call_next(request)

    app.include_router(interview_routes.router)
    interview_routes._active_engines.clear()
    try:
        with TestClient(app) as client:
            setup = {
                "interview_type": "behavioral",
                "role_family": "software",
                "target_role": "Backend Engineer",
                "seniority": "mid",
                "duration": 20,
                "difficulty": 3,
                "job_description": "Build reliable APIs.",
            }
            unauthenticated = client.post("/api/interview/start", json=setup)
            assert unauthenticated.status_code == 401
            started_response = client.post(
                "/api/interview/start",
                json=setup,
                headers={"X-Test-User": "alice"},
            )
            assert started_response.status_code == 200, started_response.text
            started = started_response.json()
            session_id = started["session_id"]
            capability = started["access_token"]

            cross_owner = client.get(
                f"/api/interview/{session_id}/state",
                headers={
                    "X-Test-User": "bob",
                    "X-Session-Capability": capability,
                },
            )
            assert cross_owner.status_code == 404
            wrong_capability = client.get(
                f"/api/interview/{session_id}/state",
                headers={
                    "X-Test-User": "alice",
                    "X-Session-Capability": "wrong-token",
                },
            )
            assert wrong_capability.status_code == 403
            owned = client.get(
                f"/api/interview/{session_id}/state",
                headers={
                    "X-Test-User": "alice",
                    "X-Session-Capability": capability,
                },
            )
            assert owned.status_code == 200
            assert owned.json()["session_id"] == session_id
    finally:
        interview_routes._active_engines.clear()


def test_dynamodb_mulaqat_engine_rehydrates_replays_and_finalizes_once(
    repository: DynamoDBRepository,
) -> None:
    from app.engines.interview import InterviewEngine
    from app.interview_persistence import DynamoDBInterviewPersistence
    from tests._evidence import LONG_SPEECH
    from tests.test_adaptive_interview import AdaptiveFakeLLM

    user = UserContext(user_id="alice")
    llm = AdaptiveFakeLLM()
    persistence = DynamoDBInterviewPersistence(repository, user)
    engine = InterviewEngine(llm=llm, persistence=persistence)
    started = engine.start({
        "interview_type": "behavioral",
        "role_family": "software",
        "target_role": "Backend Engineer",
        "seniority": "mid",
        "duration": 20,
        "difficulty": 3,
        "job_description": "Build reliable APIs.",
    })
    session_id = started["session_id"]
    first = engine.send_message(
        LONG_SPEECH,
        metrics_override={"duration_seconds": 90},
        client_turn_id="observed-1",
    )
    recovered = InterviewEngine.rehydrate_with_persistence(
        DynamoDBInterviewPersistence(repository, user),
        session_id,
        llm=llm,
    )
    assert recovered.send_message(
        LONG_SPEECH,
        metrics_override={"duration_seconds": 90},
        client_turn_id="observed-1",
    ) == first
    assert llm.application_calls == 1
    recovered.send_message(
        LONG_SPEECH,
        metrics_override={"duration_seconds": 90},
        client_turn_id="observed-2",
    )
    report = recovered.end()
    replay = InterviewEngine.rehydrate_with_persistence(
        DynamoDBInterviewPersistence(repository, user),
        session_id,
        llm=llm,
    ).end()

    assert replay == report
    assert report["mode"] == "interview"
    assert llm.scoring_calls == 1
    assert repository.get_session_state(user, session_id)["status"] == "completed"
    assert len(repository.list_session_turns(user, session_id).items) == 2
    assert repository.get_report(user, session_id)["report"] == report
    assert "[interview]" in " ".join(repository.get_profile(user)["weaknesses"])


def test_session_sections_complete_atomically_replay_and_list_chronologically(
    repository: DynamoDBRepository,
) -> None:
    alice, bob = UserContext(user_id="alice"), UserContext(user_id="bob")
    session = repository.create_session(
        alice,
        mode="fundamentals",
        initial_state={"completed_sections": 0},
    )
    with pytest.raises(SessionConflict, match="mode does not match"):
        repository.claim_session_operation(
            alice,
            session.session_id,
            operation_id="section-wrong-mode",
            operation_kind="section",
            request_hash="wrong-mode",
            expected_mode="honsla",
        )

    first = repository.claim_session_operation(
        alice,
        session.session_id,
        operation_id="section-a",
        operation_kind="section",
        request_hash="audio-a",
        expected_mode="fundamentals",
    )
    first_response = {"client_section_id": "section-a", "replayed": False}
    first_section = {"transcript": "First answer", "metrics": {"words": 2}}
    repository.complete_session_section(
        alice,
        session.session_id,
        "section-a",
        request_hash="audio-a",
        operation_kind="section",
        claim_token=first.claim_token or "",
        expected_state_version=first.base_state_version,
        state={"completed_sections": 1},
        section=first_section,
        response=first_response,
    )
    # Retrying the same completion accepts the canonical completed OP replay.
    repository.complete_session_section(
        alice,
        session.session_id,
        "section-a",
        request_hash="audio-a",
        operation_kind="section",
        claim_token=first.claim_token or "",
        expected_state_version=first.base_state_version,
        state={"completed_sections": 1},
        section=first_section,
        response=first_response,
    )
    replay = repository.claim_session_operation(
        alice,
        session.session_id,
        operation_id="section-a",
        operation_kind="section",
        request_hash="audio-a",
        expected_mode="fundamentals",
    )
    assert replay.replay_response == first_response

    second = repository.claim_session_operation(
        alice,
        session.session_id,
        operation_id="section-b",
        operation_kind="section",
        request_hash="audio-b",
        expected_mode="fundamentals",
    )
    repository.complete_session_section(
        alice,
        session.session_id,
        "section-b",
        request_hash="audio-b",
        operation_kind="section",
        claim_token=second.claim_token or "",
        expected_state_version=second.base_state_version,
        state={"completed_sections": 2},
        section={"transcript": "Second answer"},
        response={"client_section_id": "section-b"},
    )

    first_page = repository.list_session_sections(alice, session.session_id, limit=1)
    second_page = repository.list_session_sections(
        alice, session.session_id, limit=1, cursor=first_page.cursor
    )
    assert [first_page.items[0]["operation_id"], second_page.items[0]["operation_id"]] == [
        "section-a", "section-b"
    ]
    assert [first_page.items[0]["sequence"], second_page.items[0]["sequence"]] == [2, 3]
    assert second_page.cursor is None
    assert repository.list_session_sections(bob, session.session_id).items == ()

    failed = repository.claim_session_operation(
        alice,
        session.session_id,
        operation_id="section-c",
        operation_kind="section",
        request_hash="audio-c",
        expected_mode="fundamentals",
    )
    with pytest.raises(StateConflict, match="section was processing"):
        repository.complete_session_section(
            alice,
            session.session_id,
            "section-c",
            request_hash="audio-c",
            operation_kind="section",
            claim_token=failed.claim_token or "",
            expected_state_version=99,
            state={"completed_sections": 99},
            section={"transcript": "Must not persist"},
            response={"client_section_id": "section-c"},
        )
    assert repository.get_session_state(alice, session.session_id)["state"] == {
        "completed_sections": 2
    }
    assert len(repository.list_session_sections(alice, session.session_id).items) == 2
    assert repository.replay_operation(
        alice, session.session_id, "section-c", request_hash="audio-c"
    ) is None


def test_session_section_rejects_payload_over_48_kib(repository: DynamoDBRepository) -> None:
    user = UserContext(user_id="alice")
    session = repository.create_session(user, mode="fundamentals", initial_state={})
    claim = repository.claim_session_operation(
        user,
        session.session_id,
        operation_id="large-section",
        operation_kind="section",
        request_hash="large",
        expected_mode="fundamentals",
    )
    with pytest.raises(ItemTooLarge, match="section item"):
        repository.complete_session_section(
            user,
            session.session_id,
            "large-section",
            request_hash="large",
            operation_kind="section",
            claim_token=claim.claim_token or "",
            expected_state_version=claim.base_state_version,
            state={},
            section={"transcript": "x" * (49 * 1024)},
            response={"accepted": True},
        )
    assert repository.get_session_state(user, session.session_id)["version"] == 1
    assert repository.list_session_sections(user, session.session_id).items == ()


def test_vocabulary_normalizes_upserts_updates_mastery_and_isolates_owners(
    repository: DynamoDBRepository,
    client: RecordingDynamoClient,
) -> None:
    import hashlib

    alice, bob = UserContext(user_id="alice"), UserContext(user_id="bob")
    first = repository.upsert_vocabulary(
        alice,
        word="  Measurable   Outcome ",
        context="Initial context",
        definition="A result supported by evidence",
    )
    duplicate = repository.upsert_vocabulary(
        alice,
        word="MEASURABLE OUTCOME",
        context="Updated context",
        example_usage="The project produced a measurable outcome.",
    )
    assert duplicate["version"] == first["version"] + 1
    assert duplicate["word"] == "Measurable Outcome"
    assert duplicate["normalized_word"] == "measurable outcome"
    assert duplicate["context"] == "Updated context"
    assert duplicate["definition"] == "A result supported by evidence"
    assert repository.get_vocabulary(alice, " measurable outcome ") == duplicate
    assert repository.get_vocabulary(bob, "measurable outcome") is None

    digest = hashlib.sha256(b"measurable outcome").hexdigest()
    assert ("USER#alice", f"VOCAB#{digest}") in client.items
    assert len(f"VOCAB#{digest}") == len("VOCAB#") + 64

    repository.upsert_vocabulary(alice, word="Concise")
    page_one = repository.list_vocabulary(alice, limit=1)
    page_two = repository.list_vocabulary(alice, limit=1, cursor=page_one.cursor)
    assert {page_one.items[0]["normalized_word"], page_two.items[0]["normalized_word"]} == {
        "measurable outcome", "concise"
    }
    assert page_two.cursor is None
    assert repository.list_vocabulary(bob).items == ()

    mastered = repository.update_vocabulary_mastery(
        alice,
        "MEASURABLE   OUTCOME",
        mastery_level=3,
        expected_version=duplicate["version"],
    )
    assert mastered is not None
    assert mastered["mastery_level"] == 3
    with pytest.raises(VocabularyConflict, match="version is not current"):
        repository.update_vocabulary_mastery(
            alice,
            "measurable outcome",
            mastery_level=4,
            expected_version=duplicate["version"],
        )
    bob_record = repository.upsert_vocabulary(bob, word="measurable outcome")
    assert bob_record["mastery_level"] == 1
    assert repository.get_vocabulary(alice, "measurable outcome")["mastery_level"] == 3


def test_vocabulary_rejects_payload_over_8_kib(repository: DynamoDBRepository) -> None:
    user = UserContext(user_id="alice")
    with pytest.raises(ItemTooLarge, match="vocabulary item"):
        repository.upsert_vocabulary(
            user,
            word="oversized",
            context="x" * (9 * 1024),
        )
    assert repository.get_vocabulary(user, "oversized") is None


def test_complete_session_operation_atomically_advances_state_and_replay(
    repository: DynamoDBRepository,
) -> None:
    user = UserContext(user_id="atomic-owner")
    session = repository.create_session(user, mode="honsla_rehearsal", initial_state={"phase": "review"})
    claim = repository.claim_session_operation(
        user, session.session_id, operation_id="phase-enter", operation_kind="honsla.phase.v1",
        request_hash="bound-hash", lease_seconds=60, expected_mode="honsla_rehearsal",
    )
    response = {"rehearsal_phase": "practice_workspace"}
    repository.complete_session_operation(
        user, session.session_id, "phase-enter", request_hash="bound-hash",
        operation_kind="honsla.phase.v1", claim_token=claim.claim_token or "",
        expected_state_version=claim.base_state_version,
        state={"phase": "practice_workspace"}, response=response,
    )
    state = repository.get_session_state(user, session.session_id, consistent=True)
    assert state["version"] == 2
    assert state["state"] == {"phase": "practice_workspace"}
    assert "operation_token" not in state
    replay = repository.claim_session_operation(
        user, session.session_id, operation_id="phase-enter", operation_kind="honsla.phase.v1",
        request_hash="bound-hash", expected_mode="honsla_rehearsal",
    )
    assert replay.replay_response == response
    with pytest.raises(OperationConflict, match="different request"):
        repository.claim_session_operation(
            user, session.session_id, operation_id="phase-enter", operation_kind="honsla.phase.v1",
            request_hash="changed-hash", expected_mode="honsla_rehearsal",
        )


def test_completed_session_list_carries_bounded_report_summary(
    repository: DynamoDBRepository,
) -> None:
    user = UserContext(user_id="alice")
    session = repository.create_session(user, mode="social", initial_state={}, title="Cafe")
    repository.finalize_session(
        user,
        session.session_id,
        expected_state_version=1,
        report={
            "overall_score": 72.44,
            "category_scores": {"warmth": 70, "humor": None},
            "top_actions": ["Ask one follow-up", "", "Share a detail", "Dropped fourth"],
            "strengths": ["Relaxed pacing"],
            "summary": "x" * 40_000,
        },
    )

    completed = repository.list_recent_sessions(user, mode="social", status="completed").items
    assert len(completed) == 1
    projection = completed[0]
    assert projection["overall_score"] == 72.4
    assert projection["category_scores"] == {"warmth": 70, "humor": None}
    assert projection["top_actions"] == ["Ask one follow-up", "Share a detail"]
    assert projection["strengths"] == ["Relaxed pacing"]
    # The oversized narrative field stays in the report item only.
    assert "summary" not in projection


def test_progress_cards_are_listable_per_owner(repository: DynamoDBRepository) -> None:
    alice, bob = UserContext(user_id="alice"), UserContext(user_id="bob")
    session = repository.create_session(alice, mode="social", initial_state={})
    repository.finalize_session(
        alice,
        session.session_id,
        expected_state_version=1,
        report={"overall_score": 61},
        progress=[
            ProgressProjection(scope="overall", values={"completed_sessions": 1}),
            ProgressProjection(scope="mode", mode="social", values={"completed_sessions": 1}),
        ],
    )

    cards = repository.list_progress(alice).items
    assert {card["entity_type"] for card in cards} == {"progress"}
    assert len(cards) == 2
    assert repository.list_progress(bob).items == ()


def test_mistakes_increment_resolve_and_stay_owner_scoped(
    repository: DynamoDBRepository,
) -> None:
    alice, bob = UserContext(user_id="alice"), UserContext(user_id="bob")
    first = repository.record_mistake(
        alice,
        signature="  I  has   gone ",
        values={"original_text": "I has gone", "correction": "I have gone", "category": "grammar"},
    )
    second = repository.record_mistake(
        alice,
        signature="i has gone",
        values={"original_text": "I has gone", "correction": "I have gone", "category": "grammar"},
    )
    assert first["frequency"] == 1
    assert second["frequency"] == 2
    assert second["signature"] == "i has gone"
    assert second["created_at"] == first["created_at"]

    assert len(repository.list_mistakes(alice).items) == 1
    assert repository.list_mistakes(bob).items == ()

    repository.record_mistake(bob, signature="i has gone", values={"original_text": "I has gone"})
    assert repository.list_mistakes(bob).items[0]["frequency"] == 1
    assert repository.list_mistakes(alice).items[0]["frequency"] == 2

    assert repository.resolve_mistake(alice, "I HAS GONE") is True
    assert repository.resolve_mistake(alice, "I HAS GONE") is False
    assert repository.list_mistakes(alice, status="open").items == ()
    resolved = repository.list_mistakes(alice, status="resolved").items
    assert len(resolved) == 1
    assert resolved[0]["frequency"] == 2
    assert repository.list_mistakes(bob, status="resolved").items == ()

    with pytest.raises(ValueError, match="repository-owned"):
        repository.record_mistake(alice, signature="valid", values={"frequency": 99})


def test_memory_records_are_replaced_in_place_per_owner(repository: DynamoDBRepository) -> None:
    alice, bob = UserContext(user_id="alice"), UserContext(user_id="bob")
    created = repository.put_memory(alice, "confidence", {"observation": "Speaks up early"})
    updated = repository.put_memory(alice, "confidence", {"observation": "Holds pauses well"})

    assert updated["created_at"] == created["created_at"]
    assert updated["observation"] == "Holds pauses well"
    assert repository.get_memory(alice, "confidence")["observation"] == "Holds pauses well"
    assert repository.get_memory(bob, "confidence") is None
    assert len(repository.list_memory(alice).items) == 1
    assert repository.list_memory(bob).items == ()


def test_events_are_owner_scoped_append_only_and_carry_retention(
    repository: DynamoDBRepository,
) -> None:
    alice, bob = UserContext(user_id="alice"), UserContext(user_id="bob")
    first = repository.record_event(alice, values={"event_name": "session_started", "mode": "social"})
    repository.record_event(alice, values={"event_name": "session_completed", "mode": "social"})

    assert first["retention_expires_epoch"] == int(
        datetime(2026, 9, 14, 10, 0, tzinfo=UTC).timestamp()
    ) + 90 * 86_400
    owner_events = [
        item for item in repository.export_owner_page(alice).items
        if item["entity_type"] == "telemetry"
    ]
    assert len(owner_events) == 2
    assert [
        item for item in repository.export_owner_page(bob).items
        if item["entity_type"] == "telemetry"
    ] == []
    with pytest.raises(ValueError, match="repository-owned"):
        repository.record_event(alice, values={"event_id": "forged"})
    with pytest.raises(ItemTooLarge, match="telemetry item"):
        repository.record_event(alice, values={"event_name": "x" * 1100})


def test_session_index_is_newest_first_cross_mode_and_tracks_lifecycle(
    client: RecordingDynamoClient,
) -> None:
    alice, bob = UserContext(user_id="alice"), UserContext(user_id="bob")
    ids = iter([f"opaque-{index}" for index in range(100)])
    times = iter([
        datetime(2026, 9, 14, 10, 0, tzinfo=UTC),
        datetime(2026, 9, 14, 11, 0, tzinfo=UTC),
        datetime(2026, 9, 14, 12, 0, tzinfo=UTC),
    ])
    current = {"value": datetime(2026, 9, 14, 10, 0, tzinfo=UTC)}

    def clock() -> datetime:
        return current["value"]

    repository = DynamoDBRepository(
        DynamoDBClientAdapter(client, "test-table"),
        id_factory=lambda: next(ids),
        clock=clock,
    )
    current["value"] = next(times)
    first = repository.create_session(alice, mode="social", initial_state={}, title="Cafe")
    current["value"] = next(times)
    second = repository.create_session(alice, mode="interview", initial_state={}, title="Mock")
    current["value"] = next(times)
    repository.create_session(bob, mode="social", initial_state={}, title="Other owner")

    listed = repository.list_sessions(alice).items
    assert [item["session_id"] for item in listed] == [second.session_id, first.session_id]
    assert [item["mode"] for item in listed] == ["interview", "social"]
    assert all(item["status"] == "active" for item in listed)
    bob_sessions = repository.list_sessions(bob).items
    assert len(bob_sessions) == 1
    assert bob_sessions[0]["title"] == "Other owner"
    assert bob_sessions[0]["session_id"] not in {first.session_id, second.session_id}

    repository.finalize_session(
        alice, first.session_id, expected_state_version=1,
        report={"overall_score": 66, "category_scores": {"warmth": 64}},
    )
    repository.abandon_session(alice, second.session_id, expected_state_version=1)

    by_session = {item["session_id"]: item for item in repository.list_sessions(alice).items}
    assert by_session[first.session_id]["status"] == "completed"
    assert by_session[first.session_id]["overall_score"] == 66
    assert by_session[first.session_id]["category_scores"] == {"warmth": 64}
    assert by_session[second.session_id]["status"] == "abandoned"
    assert "overall_score" not in by_session[second.session_id]

    page = repository.list_sessions(alice, limit=1)
    assert len(page.items) == 1
    assert repository.list_sessions(alice, limit=1, cursor=page.cursor).items[0]["session_id"] == first.session_id


def test_no_write_declares_unused_expression_values(
    repository: DynamoDBRepository,
    client: RecordingDynamoClient,
) -> None:
    """Every declared expression value must appear in its expression.

    Real DynamoDB rejects an unused ExpressionAttributeValues entry with a
    ValidationException, so this guards a class of bug a permissive local
    double would otherwise hide.
    """
    alice = UserContext(user_id="alice")
    session = repository.create_session(alice, mode="fundamentals", initial_state={"step": 1})
    repository.ensure_profile(alice)
    repository.update_profile(alice, expected_version=1, values={"name": "Alice"})
    repository.compare_and_set_state(alice, session.session_id, expected_version=1, state={"step": 2})
    repository.record_mistake(alice, signature="i has gone", values={"original_text": "I has gone"})
    repository.record_mistake(alice, signature="i has gone", values={"original_text": "I has gone"})
    repository.upsert_vocabulary(alice, word="measurable outcome")
    repository.put_memory(alice, "confidence", {"value": "Opens strongly"})
    repository.record_event(alice, values={"event_name": "session_started"})
    claim = repository.claim_session_operation(
        alice, session.session_id, operation_id="op-1",
        operation_kind="section", request_hash="hash-1", expected_mode="fundamentals",
    )
    repository.renew_session_operation(
        alice, session.session_id, "op-1",
        operation_kind="section", claim_token=claim.claim_token or "", lease_seconds=30,
    )
    repository.complete_session_section(
        alice, session.session_id, "op-1", request_hash="hash-1", operation_kind="section",
        claim_token=claim.claim_token or "", expected_state_version=claim.base_state_version,
        state={"step": 3}, section={"transcript": "Answer"}, response={"ok": True},
    )

    def declared_and_used(request: dict[str, Any]) -> tuple[set[str], str]:
        declared = set(request.get("ExpressionAttributeValues") or {})
        expressions = " ".join(
            str(request.get(field) or "")
            for field in ("UpdateExpression", "ConditionExpression", "KeyConditionExpression", "ProjectionExpression")
        )
        return declared, expressions

    checked = 0
    for operation, request in client.calls:
        candidates: list[dict[str, Any]] = []
        if operation in {"put_item", "update_item", "delete_item", "query"}:
            candidates.append(request)
        elif operation == "transact_write_items":
            for action in request["TransactItems"]:
                candidates.append(next(iter(action.values())))
        for candidate in candidates:
            declared, expressions = declared_and_used(candidate)
            if not declared:
                continue
            checked += 1
            unused = {name for name in declared if name not in expressions}
            assert unused == set(), f"{operation} declared unused expression values: {unused}"
    # Guard against the assertion silently passing because nothing was inspected.
    assert checked >= 9
