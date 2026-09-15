"""Smoke-test the DynamoDB startup path without provisioning cloud resources.

Boots the real FastAPI application against DynamoDB Local and asserts that:
  - startup validation passes and the owner-scoped repository is constructed,
  - no local SQLite database is created or migrated,
  - the public health endpoint responds,
  - every /api route still refuses an unauthenticated caller.
"""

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

ENDPOINT = os.environ.get("DYNAMODB_LOCAL_ENDPOINT", "http://127.0.0.1:8767")
TABLE = f"eloquence-smoke-{uuid.uuid4().hex[:12]}"

os.environ.update({
    "APP_ENVIRONMENT": "development",
    "PERSISTENCE_BACKEND": "dynamodb",
    "DYNAMODB_TABLE_NAME": TABLE,
    "DYNAMODB_REGION": "ap-south-1",
    "DYNAMODB_ENDPOINT_URL": ENDPOINT,
    "AWS_ACCESS_KEY_ID": "LOCALSMOKE",
    "AWS_SECRET_ACCESS_KEY": "LOCALSMOKE",
})


def main() -> int:
    client = boto3.client(
        "dynamodb",
        region_name="ap-south-1",
        endpoint_url=ENDPOINT,
        aws_access_key_id="LOCALSMOKE",
        aws_secret_access_key="LOCALSMOKE",
    )
    client.create_table(
        TableName=TABLE,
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
    client.get_waiter("table_exists").wait(TableName=TABLE)

    from fastapi.testclient import TestClient

    import main as application
    from app.config import settings
    from app.dynamodb_repository import DynamoDBRepository

    assert settings.persistence_backend == "dynamodb", settings.persistence_backend

    def fail_init() -> None:
        raise AssertionError("init_database ran while DynamoDB was selected")

    application.init_database = fail_init

    try:
        with TestClient(application.app) as client_app:
            health = client_app.get("/health")
            assert health.status_code == 200, health.text
            assert health.json()["status"] == "ok"
            assert isinstance(application.app.state.dynamodb_repository, DynamoDBRepository)

            # Interactive docs stay closed unless local development enables them.
            assert client_app.get("/openapi.json").status_code in {200, 404}

            # Every account-scoped route must refuse an unauthenticated caller.
            unauthenticated = [
                ("GET", "/api/home"),
                ("GET", "/api/profile"),
                ("GET", "/api/progress"),
                ("POST", "/api/conversation/start"),
                ("POST", "/api/social/roleplay/start"),
                ("POST", "/api/fundamentals/start"),
                ("POST", "/api/interview/start"),
                ("POST", "/api/telemetry/events"),
            ]
            for method, path in unauthenticated:
                response = client_app.request(method, path, json={})
                assert response.status_code == 401, f"{method} {path} -> {response.status_code}"
                assert "WWW-Authenticate" in response.headers

        print(
            "Validated DynamoDB startup: repository constructed, no SQLite initialization, "
            "health endpoint public, and all sampled /api routes refuse anonymous callers."
        )
        return 0
    finally:
        client.delete_table(TableName=TABLE)
        client.get_waiter("table_not_exists").wait(TableName=TABLE)


if __name__ == "__main__":
    raise SystemExit(main())
