"""Execute the documented DynamoDB model against an isolated local endpoint."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import boto3
from botocore.exceptions import ClientError, EndpointConnectionError

ROOT = Path(__file__).resolve().parents[1]
MODEL_PATH = ROOT / "dynamodb_data_model.json"
RESULT_PATH = ROOT / "dynamodb_model_validation.json"
ENDPOINT_URL = os.getenv("DYNAMODB_VALIDATION_ENDPOINT", "http://127.0.0.1:8765")
REGION = "ap-south-1"


def _client():
    return boto3.client(
        "dynamodb",
        endpoint_url=ENDPOINT_URL,
        region_name=REGION,
        aws_access_key_id="LOCALVALIDATION",
        aws_secret_access_key="LOCALVALIDATION",
    )


def _wait_until_reachable(client) -> None:
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        try:
            client.list_tables(Limit=1)
            return
        except EndpointConnectionError:
            time.sleep(0.5)
    raise RuntimeError(f"DynamoDB Local did not become reachable at {ENDPOINT_URL}")


def _create_tables(client, model: dict[str, Any]) -> None:
    existing = set(client.list_tables()["TableNames"])
    for definition in model["tables"]:
        table_name = definition["TableName"]
        if table_name in existing:
            client.delete_table(TableName=table_name)
            client.get_waiter("table_not_exists").wait(TableName=table_name)
        client.create_table(**definition)
        client.get_waiter("table_exists").wait(TableName=table_name)


def _load_items(client, model: dict[str, Any]) -> int:
    written = 0
    for table_name, requests in model["items"].items():
        for start in range(0, len(requests), 25):
            pending = {table_name: requests[start : start + 25]}
            for _attempt in range(8):
                response = client.batch_write_item(RequestItems=pending)
                pending = response.get("UnprocessedItems", {})
                if not pending:
                    break
                time.sleep(0.1)
            if pending:
                raise RuntimeError(f"Unprocessed seed items remain for {table_name}")
            written += len(requests[start : start + 25])
    return written


def _run_access_patterns(model: dict[str, Any]) -> list[dict[str, Any]]:
    aws = shutil.which("aws")
    if not aws:
        raise RuntimeError("AWS CLI is required to execute modeled access patterns")
    environment = {
        **os.environ,
        "AWS_ACCESS_KEY_ID": "LOCALVALIDATION",
        "AWS_SECRET_ACCESS_KEY": "LOCALVALIDATION",
        "AWS_DEFAULT_REGION": REGION,
        "AWS_EC2_METADATA_DISABLED": "true",
    }
    results: list[dict[str, Any]] = []
    get_patterns = {"AP2", "AP5a", "AP5b", "AP9", "AP11", "AP14a"}
    minimum_counts = {"AP6": 1, "AP12a": 2, "AP12b": 2, "AP16a": 3}

    for access_pattern in model["access_patterns"]:
        pattern = access_pattern["pattern"]
        operation = access_pattern["dynamodb_operation"]
        if operation == "Scan" or " dynamodb scan " in access_pattern["implementation"]:
            raise AssertionError(f"{pattern} attempts a forbidden table scan")
        arguments = shlex.split(access_pattern["implementation"], posix=True)
        arguments[0] = aws
        arguments.extend([
            "--endpoint-url", ENDPOINT_URL,
            "--region", REGION,
            "--no-cli-pager",
            "--output", "json",
        ])
        completed = subprocess.run(
            arguments,
            cwd=ROOT,
            env=environment,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if completed.returncode != 0:
            raise RuntimeError(
                f"{pattern} ({operation}) failed: {completed.stderr.strip()}"
            )
        payload = json.loads(completed.stdout) if completed.stdout.strip() else {}
        if pattern in get_patterns and "Item" not in payload:
            raise AssertionError(f"{pattern} did not return its modeled item")
        if pattern in minimum_counts:
            if pattern == "AP12a":
                observed = sum(len(items) for items in payload.get("Responses", {}).values())
            else:
                observed = int(payload.get("Count", 0))
            if observed < minimum_counts[pattern]:
                raise AssertionError(
                    f"{pattern} returned {observed}; expected at least {minimum_counts[pattern]}"
                )
        results.append({
            "pattern": pattern,
            "operation": operation,
            "status": "passed",
        })
    return results


def _assert_isolation_and_final_state(client) -> dict[str, Any]:
    owner_a = "USER#11111111-1111-4111-8111-111111111111"
    owner_b = "USER#22222222-2222-4222-8222-222222222222"
    session_a = "01K5A000000000000000000001"

    leaked = client.get_item(
        TableName="EloquenceData",
        Key={
            "pk": {"S": owner_b},
            "sk": {"S": f"SESSION#{session_a}#META"},
        },
        ConsistentRead=True,
    )
    if "Item" in leaked:
        raise AssertionError("Cross-user exact-session lookup returned another owner's item")

    finalized = client.get_item(
        TableName="EloquenceData",
        Key={
            "pk": {"S": owner_a},
            "sk": {"S": "SESSION#01K5A000000000000000000002#REPORT"},
        },
        ConsistentRead=True,
    )
    if finalized.get("Item", {}).get("overall_score") != {"N": "80"}:
        raise AssertionError("Finalization transaction did not persist its canonical report")

    deleted_owner = client.query(
        TableName="EloquenceData",
        KeyConditionExpression="#pk = :pk",
        ExpressionAttributeNames={"#pk": "pk"},
        ExpressionAttributeValues={
            ":pk": {"S": "USER#33333333-3333-4333-8333-333333333333"}
        },
        ConsistentRead=True,
    )
    if deleted_owner["Count"] != 0:
        raise AssertionError("Owner deletion batch left modeled records behind")

    description = client.describe_table(TableName="EloquenceData")["Table"]
    if description.get("GlobalSecondaryIndexes") or description.get("LocalSecondaryIndexes"):
        raise AssertionError("The launch model must not create secondary indexes")

    return {
        "cross_user_exact_lookup": "not_found",
        "canonical_finalization_report": "present",
        "owner_batch_deletion_remaining_items": 0,
        "secondary_indexes": 0,
    }


def main() -> int:
    model = json.loads(MODEL_PATH.read_text(encoding="utf-8"))
    required = {"tables", "items", "access_patterns"}
    if set(model) != required:
        raise ValueError(f"Model root must contain exactly {sorted(required)}")
    client = _client()
    _wait_until_reachable(client)
    _create_tables(client, model)
    seeded = _load_items(client, model)
    pattern_results = _run_access_patterns(model)
    assertions = _assert_isolation_and_final_state(client)
    result = {
        "status": "passed",
        "endpoint": ENDPOINT_URL,
        "table_count": len(model["tables"]),
        "seed_item_count": seeded,
        "access_pattern_count": len(pattern_results),
        "access_patterns": pattern_results,
        "assertions": assertions,
    }
    RESULT_PATH.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(
        f"Validated {len(pattern_results)} access patterns with {seeded} seed items; "
        "tenant isolation and finalization assertions passed."
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"DynamoDB model validation failed: {exc}", file=sys.stderr)
        raise
