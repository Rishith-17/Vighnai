"""Configured low-level DynamoDB client adapter; table provisioning is out of scope."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

import boto3

from app.config import Settings, settings


class DynamoDBClientAdapter:
    """Expose only approved point, partition-query, and bounded write operations."""

    def __init__(self, client: Any, table_name: str) -> None:
        if not table_name.strip():
            raise ValueError("DynamoDB table name is required.")
        self.client = client
        self.table_name = table_name

    def get_item(self, **request: Any) -> Mapping[str, Any]:
        return self.client.get_item(TableName=self.table_name, **request)

    def put_item(self, **request: Any) -> Mapping[str, Any]:
        return self.client.put_item(TableName=self.table_name, **request)

    def update_item(self, **request: Any) -> Mapping[str, Any]:
        return self.client.update_item(TableName=self.table_name, **request)

    def delete_item(self, **request: Any) -> Mapping[str, Any]:
        return self.client.delete_item(TableName=self.table_name, **request)

    def query(self, **request: Any) -> Mapping[str, Any]:
        return self.client.query(TableName=self.table_name, **request)

    def transact_write(self, actions: Sequence[Mapping[str, Any]]) -> Mapping[str, Any]:
        return self.client.transact_write_items(TransactItems=list(actions))

    def batch_delete(self, keys: Sequence[Mapping[str, Any]]) -> Mapping[str, Any]:
        requests = [{"DeleteRequest": {"Key": dict(key)}} for key in keys]
        return self.client.batch_write_item(RequestItems={self.table_name: requests})


def create_dynamodb_adapter(config: Settings = settings) -> DynamoDBClientAdapter:
    """Build from existing settings, including a credentials-safe local endpoint."""
    endpoint = config.dynamodb_endpoint_url.strip() or None
    kwargs: dict[str, Any] = {
        "region_name": config.dynamodb_region,
        "endpoint_url": endpoint,
    }
    if endpoint:
        # DynamoDB Local still requires signed-shaped requests, but these values
        # are local placeholders and are never used for production endpoints.
        kwargs["aws_access_key_id"] = config.aws_access_key_id or "local"
        kwargs["aws_secret_access_key"] = config.aws_secret_access_key or "local"
    client = boto3.client("dynamodb", **kwargs)
    return DynamoDBClientAdapter(client, config.dynamodb_table_name)
