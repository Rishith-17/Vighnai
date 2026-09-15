"""Validate owner-scoped Mulaqat transactions against DynamoDB Local."""

from __future__ import annotations

import os
import sys
import uuid
from pathlib import Path

import boto3

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "src-python"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.auth import UserContext  # noqa: E402
from app.dynamodb_client import DynamoDBClientAdapter  # noqa: E402
from app.dynamodb_repository import (  # noqa: E402
    DynamoDBRepository,
    OperationConflict,
    ProgressProjection,
    SessionConflict,
)


def _validate_owner_surfaces(
    repository: DynamoDBRepository, alice: UserContext, bob: UserContext
) -> None:
    """Prove the cross-mode surfaces stay inside one owner partition."""
    # Cross-mode session index: newest first, and never another owner's rows.
    scored = repository.create_session(
        alice, mode="social", title="Cafe chat", initial_state={"step": 1}
    )
    repository.finalize_session(
        alice,
        scored.session_id,
        expected_state_version=1,
        report={
            "overall_score": 71.25,
            "category_scores": {"warmth": 80, "humor": None},
            "top_actions": ["Ask one follow-up"],
            "strengths": ["Relaxed pacing"],
            "summary": "x" * 40_000,
        },
        progress=[ProgressProjection(
            scope="mode", mode="social", values={"completed_sessions": 1, "latest_score": 71.25},
        )],
    )
    indexed = {item["session_id"]: item for item in repository.list_sessions(alice, limit=50).items}
    assert scored.session_id in indexed
    assert indexed[scored.session_id]["status"] == "completed"
    # The bounded score summary rides along; the oversized narrative does not.
    assert indexed[scored.session_id]["overall_score"] == 71.2
    assert indexed[scored.session_id]["category_scores"] == {"warmth": 80, "humor": None}
    assert "summary" not in indexed[scored.session_id]
    assert repository.list_sessions(bob, limit=50).items == ()

    progress_cards = repository.list_progress(alice).items
    assert any(card.get("mode") == "social" for card in progress_cards)
    assert repository.list_progress(bob).items == ()

    # Coaching feedback is a separate artifact from the strict report.
    repository.put_session_feedback(
        alice, scored.session_id, feedback={"overall_score": 6.5, "filler_words": ["um"]}
    )
    assert repository.get_session_feedback(alice, scored.session_id, consistent=True)["feedback"]["overall_score"] == 6.5
    assert repository.get_session_feedback(bob, scored.session_id, consistent=True) is None

    # Owner-scoped documents: another owner's exact ID must simply miss.
    artifact = repository.put_artifact(
        alice,
        doc_type="resume_interview",
        filename="resume.txt",
        parsed_content={"full_text": "Jane Doe, Backend Engineer"},
    )
    artifact_id = str(artifact["artifact_id"])
    assert repository.get_artifact(alice, artifact_id, consistent=True)["filename"] == "resume.txt"
    assert repository.get_artifact(bob, artifact_id, consistent=True) is None

    # Vocabulary identity is normalized and owner-scoped.
    first = repository.upsert_vocabulary(
        alice, word="  Measurable   Outcome ", definition="a quantified result"
    )
    second = repository.upsert_vocabulary(alice, word="MEASURABLE OUTCOME", context="Updated")
    assert second["version"] == first["version"] + 1
    assert second["normalized_word"] == "measurable outcome"
    assert second["definition"] == "a quantified result"
    assert repository.get_vocabulary(bob, "measurable outcome", consistent=True) is None
    mastered = repository.update_vocabulary_mastery(
        alice, "measurable outcome", mastery_level=3, expected_version=second["version"]
    )
    assert mastered["mastery_level"] == 3

    # Recurring mistakes increment atomically and resolve transactionally.
    repository.record_mistake(
        alice, signature="i has gone",
        values={"original_text": "I has gone", "correction": "I have gone", "category": "grammar"},
    )
    incremented = repository.record_mistake(
        alice, signature="  I  HAS   gone ",
        values={"original_text": "I has gone", "correction": "I have gone", "category": "grammar"},
    )
    assert incremented["frequency"] == 2
    assert repository.list_mistakes(bob).items == ()
    assert repository.resolve_mistake(alice, "I has gone") is True
    assert repository.resolve_mistake(alice, "I has gone") is False
    assert repository.list_mistakes(alice, status="open").items == ()
    assert repository.list_mistakes(alice, status="resolved").items[0]["frequency"] == 2

    # Long-term memory is replaced in place, preserving its creation time.
    created = repository.put_memory(alice, "confidence", {"value": "Opens strongly"})
    updated = repository.put_memory(alice, "confidence", {"value": "Holds pauses well"})
    assert updated["created_at"] == created["created_at"]
    assert repository.get_memory(bob, "confidence", consistent=True) is None

    # Telemetry is append-only and carries a retention stamp for TTL wiring.
    event = repository.record_event(
        alice, values={"event_name": "session_started", "mode": "social"}
    )
    assert event["retention_expires_epoch"] > 0
    bob_events = [
        item for item in repository.export_owner_page(bob).items
        if item["entity_type"] == "telemetry"
    ]
    assert bob_events == []


def _validate_sections_and_state_operations(
    repository: DynamoDBRepository, alice: UserContext, bob: UserContext
) -> None:
    """Prove section evidence and non-turn state operations commit atomically."""
    session = repository.create_session(
        alice, mode="fundamentals", title="Speaking", initial_state={"completed_sections": 0}
    )
    try:
        repository.claim_session_operation(
            alice,
            session.session_id,
            operation_id="wrong-mode",
            operation_kind="section",
            request_hash="hash",
            expected_mode="social",
        )
    except SessionConflict:
        pass
    else:
        raise AssertionError("A section claim accepted the wrong session mode.")

    claim = repository.claim_session_operation(
        alice,
        session.session_id,
        operation_id="section-a",
        operation_kind="section",
        request_hash="audio-a",
        expected_mode="fundamentals",
    )
    response = {"client_section_id": "section-a", "replayed": False}
    repository.complete_session_section(
        alice,
        session.session_id,
        "section-a",
        request_hash="audio-a",
        operation_kind="section",
        claim_token=claim.claim_token or "",
        expected_state_version=claim.base_state_version,
        state={"completed_sections": 1},
        section={"transcript": "A clear answer", "local_metrics": {"word_count": 3}},
        response=response,
    )
    sections = repository.list_session_sections(alice, session.session_id).items
    assert len(sections) == 1
    assert sections[0]["section"]["transcript"] == "A clear answer"
    assert repository.list_session_sections(bob, session.session_id).items == ()
    replay = repository.claim_session_operation(
        alice,
        session.session_id,
        operation_id="section-a",
        operation_kind="section",
        request_hash="audio-a",
        expected_mode="fundamentals",
    )
    assert replay.is_replay and replay.replay_response == response

    # A non-audio phase transition advances state and its replay together.
    phase_claim = repository.claim_session_operation(
        alice,
        session.session_id,
        operation_id="phase-enter",
        operation_kind="phase",
        request_hash="phase-hash",
        expected_mode="fundamentals",
    )
    phase_response = {"rehearsal_phase": "practice_workspace"}
    repository.complete_session_operation(
        alice,
        session.session_id,
        "phase-enter",
        request_hash="phase-hash",
        operation_kind="phase",
        claim_token=phase_claim.claim_token or "",
        expected_state_version=phase_claim.base_state_version,
        state={"completed_sections": 1, "phase": "practice_workspace"},
        response=phase_response,
    )
    state = repository.get_session_state(alice, session.session_id, consistent=True)
    assert state["state"]["phase"] == "practice_workspace"
    assert state["version"] == phase_claim.base_state_version + 1

    # Generic abandonment is mode-checked and idempotent.
    try:
        repository.abandon_session(
            alice, session.session_id, expected_state_version=state["version"], expected_mode="social"
        )
    except SessionConflict:
        pass
    else:
        raise AssertionError("Abandon accepted the wrong session mode.")
    repository.abandon_session(
        alice, session.session_id, expected_state_version=state["version"], expected_mode="fundamentals"
    )
    repository.abandon_session(
        alice, session.session_id, expected_state_version=state["version"] + 1, expected_mode="fundamentals"
    )
    assert repository.get_session_state(alice, session.session_id)["status"] == "abandoned"
    assert repository.get_report(alice, session.session_id) is None


def main() -> None:
    endpoint = os.environ.get("DYNAMODB_LOCAL_ENDPOINT", "http://127.0.0.1:8766")
    table_name = f"eloquence-runtime-validation-{uuid.uuid4().hex[:12]}"
    client = boto3.client(
        "dynamodb",
        region_name="ap-south-1",
        endpoint_url=endpoint,
        aws_access_key_id="LOCALVALIDATION",
        aws_secret_access_key="LOCALVALIDATION",
    )
    client.create_table(
        TableName=table_name,
        AttributeDefinitions=[
            {"AttributeName": "pk", "AttributeType": "S"},
            {"AttributeName": "sk", "AttributeType": "S"},
        ],
        KeySchema=[
            {"AttributeName": "pk", "KeyType": "HASH"},
            {"AttributeName": "sk", "KeyType": "RANGE"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )
    client.get_waiter("table_exists").wait(TableName=table_name)
    repository = DynamoDBRepository(DynamoDBClientAdapter(client, table_name))
    alice = UserContext(user_id="alice")
    bob = UserContext(user_id="bob")

    try:
        repository.ensure_profile(alice, {"weaknesses": []})
        session = repository.create_session(
            alice,
            mode="interview",
            title="Runtime validation",
            initial_state={"turn_count": 0, "finalization_status": "idle"},
        )
        assert repository.get_session_state(bob, session.session_id, consistent=True) is None

        claim = repository.claim_session_operation(
            alice,
            session.session_id,
            operation_id="turn-one",
            operation_kind="turn",
            request_hash="audio-one",
            lease_seconds=30,
        )
        repository.renew_session_operation(
            alice,
            session.session_id,
            "turn-one",
            operation_kind="turn",
            claim_token=claim.claim_token or "",
            lease_seconds=30,
        )
        repository.complete_session_turn(
            alice,
            session.session_id,
            "turn-one",
            request_hash="audio-one",
            operation_kind="turn",
            claim_token=claim.claim_token or "",
            expected_state_version=claim.base_state_version,
            state={"turn_count": 1, "finalization_status": "idle"},
            turn_entries=[
                {"role": "user", "text": "Answer"},
                {"role": "assistant", "text": "Question?"},
            ],
            response={"response_text": "Question?", "turn_count": 1},
        )
        replay = repository.claim_session_operation(
            alice,
            session.session_id,
            operation_id="turn-one",
            operation_kind="turn",
            request_hash="audio-one",
        )
        assert replay.is_replay and replay.replay_response["turn_count"] == 1
        try:
            repository.claim_session_operation(
                alice,
                session.session_id,
                operation_id="turn-one",
                operation_kind="turn",
                request_hash="different-audio",
            )
        except OperationConflict:
            pass
        else:
            raise AssertionError("A completed retry key accepted a different request hash.")

        failed = repository.claim_session_operation(
            alice,
            session.session_id,
            operation_id="turn-failed",
            operation_kind="turn",
            request_hash="stable-hash",
        )
        repository.release_session_operation(
            alice,
            session.session_id,
            "turn-failed",
            operation_kind="turn",
            claim_token=failed.claim_token or "",
        )
        reclaimed = repository.claim_session_operation(
            alice,
            session.session_id,
            operation_id="turn-failed",
            operation_kind="turn",
            request_hash="stable-hash",
        )
        repository.release_session_operation(
            alice,
            session.session_id,
            "turn-failed",
            operation_kind="turn",
            claim_token=reclaimed.claim_token or "",
        )

        final_claim = repository.claim_session_operation(
            alice,
            session.session_id,
            operation_id="finalize",
            operation_kind="finalize",
            request_hash="finalize-hash",
        )
        repository.checkpoint_session_operation(
            alice,
            session.session_id,
            operation_kind="finalize",
            claim_token=final_claim.claim_token or "",
            expected_state_version=final_claim.base_state_version,
            state={
                "turn_count": 1,
                "finalization_status": "processing",
                "finalization_payload": {"overall_score": 82},
            },
        )
        finalized = repository.finalize_claimed_session(
            alice,
            session.session_id,
            operation_id="finalize",
            operation_kind="finalize",
            claim_token=final_claim.claim_token or "",
            expected_state_version=final_claim.base_state_version,
            state={"turn_count": 1, "finalization_status": "completed"},
            report={"overall_score": 82, "top_actions": ["Use measurable evidence"]},
            progress=[ProgressProjection(
                scope="mode",
                mode="interview",
                values={"completed_sessions": 1, "latest_score": 82},
            )],
            profile_values={"weaknesses": ["[interview] Use measurable evidence"]},
        )
        assert finalized.report["report"]["overall_score"] == 82
        assert repository.get_session_state(alice, session.session_id)["status"] == "completed"
        assert len(repository.list_session_turns(alice, session.session_id).items) == 1
        assert repository.get_profile(alice)["weaknesses"]

        abandoned = repository.create_session(
            alice,
            mode="interview",
            initial_state={"turn_count": 0},
        )
        repository.abandon_interview_session(
            alice,
            abandoned.session_id,
            expected_state_version=1,
            state={"turn_count": 0},
        )
        repository.abandon_interview_session(
            alice,
            abandoned.session_id,
            expected_state_version=2,
            state={"turn_count": 0},
        )
        try:
            repository.abandon_interview_session(
                bob,
                abandoned.session_id,
                expected_state_version=1,
                state={},
            )
        except SessionConflict:
            pass
        else:
            raise AssertionError("Cross-owner abandon did not fail closed.")

        _validate_owner_surfaces(repository, alice, bob)
        _validate_sections_and_state_operations(repository, alice, bob)

        print(
            "Validated owner isolation, serialized turn leases, atomic turn replay, "
            "checkpointed finalization, progress/profile effects, idempotent abandon, "
            "the cross-mode session index, sections, feedback, artifacts, vocabulary, "
            "mistakes, memory, and retention-stamped events."
        )
    finally:
        client.delete_table(TableName=table_name)
        client.get_waiter("table_not_exists").wait(TableName=table_name)


if __name__ == "__main__":
    main()
