"""Thin AWS adapters. Rule decisions remain in :mod:`rules`."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from .rules import Resource

MUMBAI_REGION = "ap-south-1"
MAX_SEARCH_RESULTS = 1000


@dataclass(frozen=True)
class DiscoveryResult:
    resources: tuple[Resource, ...]
    complete: bool
    pages: int


class ResourceExplorer:
    def __init__(self, client: Any, view_arn: str) -> None:
        self._client = client
        self._view_arn = view_arn

    def discover(self, max_results: int = MAX_SEARCH_RESULTS) -> DiscoveryResult:
        if max_results < 1 or max_results > MAX_SEARCH_RESULTS:
            raise ValueError(f"max_results must be between 1 and {MAX_SEARCH_RESULTS}")

        resources: list[Resource] = []
        next_token: str | None = None
        seen_tokens: set[str] = set()
        pages = 0
        complete = True

        while True:
            remaining = max_results - len(resources)
            request: dict[str, object] = {
                "ViewArn": self._view_arn,
                "QueryString": f"region:{MUMBAI_REGION}",
                "MaxResults": remaining,
            }
            if next_token is not None:
                request["NextToken"] = next_token

            response = self._client.search(**request)
            pages += 1
            count = response.get("Count")
            if isinstance(count, Mapping) and count.get("Complete") is False:
                complete = False
            page_resources = response.get("Resources", [])
            if not isinstance(page_resources, list):
                raise ValueError("Resource Explorer returned an invalid Resources value")  # noqa: TRY004

            for item in page_resources:
                if len(resources) >= max_results:
                    complete = False
                    break
                resources.append(_resource_from_item(item))

            next_token = response.get("NextToken")
            if not next_token:
                break
            if len(resources) >= max_results:
                complete = False
                break
            if not isinstance(next_token, str) or next_token in seen_tokens:
                raise ValueError("Resource Explorer returned an invalid pagination token")
            seen_tokens.add(next_token)

        return DiscoveryResult(tuple(resources), complete, pages)


class DynamoCatalog:
    def __init__(self, table: Any) -> None:
        self._table = table

    def load_items(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        request: dict[str, object] = {}
        while True:
            response = self._table.scan(ConsistentRead=True, **request)
            items.extend(response.get("Items", []))
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                return items
            request["ExclusiveStartKey"] = last_key


class DynamoResourceState:
    def __init__(self, table: Any) -> None:
        self._table = table

    def acquire_run_lock(
        self,
        run_id: str,
        now: datetime,
        lease_seconds: int,
    ) -> bool:
        if not run_id or now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("run lock requires an ID and a timezone-aware timestamp")
        if type(lease_seconds) is not int or lease_seconds < 1:
            raise ValueError("run lock lease must be a positive number of seconds")
        expires_at = int(now.timestamp()) + lease_seconds
        try:
            self._table.update_item(
                Key={"resource_arn": "__rlm_run_lock__"},
                UpdateExpression="SET #run_id = :run_id, #expires = :expires",
                ConditionExpression="attribute_not_exists(#expires) OR #expires <= :now",
                ExpressionAttributeNames={
                    "#run_id": "run_id",
                    "#expires": "lease_expires_at",
                },
                ExpressionAttributeValues={
                    ":run_id": run_id,
                    ":expires": expires_at,
                    ":now": int(now.timestamp()),
                },
            )
        except Exception as exc:
            if _dynamodb_error_code(exc) == "ConditionalCheckFailedException":
                return False
            raise
        return True

    def release_run_lock(self, run_id: str) -> bool:
        try:
            self._table.update_item(
                Key={"resource_arn": "__rlm_run_lock__"},
                UpdateExpression="REMOVE #run_id, #expires",
                ConditionExpression="#run_id = :run_id",
                ExpressionAttributeNames={
                    "#run_id": "run_id",
                    "#expires": "lease_expires_at",
                },
                ExpressionAttributeValues={":run_id": run_id},
            )
        except Exception as exc:
            if _dynamodb_error_code(exc) == "ConditionalCheckFailedException":
                return False
            raise
        return True

    def get(self, resource_arn: str) -> dict[str, Any] | None:
        response = self._table.get_item(
            Key={"resource_arn": resource_arn},
            ConsistentRead=True,
        )
        item = response.get("Item")
        return dict(item) if isinstance(item, Mapping) else None

    def put(self, resource_arn: str, state: Mapping[str, Any]) -> None:
        first_seen_at = state.get("first_seen_at")
        findings = state.get("findings")
        updated_at = state.get("updated_at")
        if not all(isinstance(value, str) for value in (first_seen_at, updated_at)):
            raise ValueError("state requires string first_seen_at and updated_at values")
        if not isinstance(findings, Mapping):
            raise ValueError("state findings must be a mapping")  # noqa: TRY004
        expression = (
            "SET #first_seen = if_not_exists(#first_seen, :first_seen), "
            "#findings = :findings, #updated_at = :updated_at"
        )
        names = {
            "#first_seen": "first_seen_at",
            "#findings": "findings",
            "#updated_at": "updated_at",
        }
        values: dict[str, Any] = {
            ":first_seen": first_seen_at,
            ":findings": dict(findings),
            ":updated_at": updated_at,
        }
        pending_action = state.get("pending_action")
        if pending_action is not None:
            if not isinstance(pending_action, Mapping):
                raise ValueError("pending_action must be a mapping")
            expression += ", #pending_action = :pending_action"
            names["#pending_action"] = "pending_action"
            values[":pending_action"] = dict(pending_action)

        self._table.update_item(
            Key={"resource_arn": resource_arn},
            UpdateExpression=expression,
            ExpressionAttributeNames=names,
            ExpressionAttributeValues=values,
        )


def _dynamodb_error_code(error: Exception) -> str | None:
    response = getattr(error, "response", None)
    if not isinstance(response, Mapping):
        return None
    details = response.get("Error")
    if not isinstance(details, Mapping):
        return None
    code = details.get("Code")
    return code if isinstance(code, str) else None


def _resource_from_item(item: object) -> Resource:
    if not isinstance(item, Mapping):
        raise ValueError("Resource Explorer returned a malformed resource")  # noqa: TRY004

    arn = _field(item, "Arn", "arn")
    resource_type = _field(item, "ResourceType", "resourceType", "resource_type")
    region = _field(item, "Region", "region")
    service = _field(item, "Service", "service")
    if not all(isinstance(value, str) and value for value in (arn, resource_type, region, service)):
        raise ValueError("Resource Explorer result is missing required metadata")

    properties = _field(item, "Properties", "properties")
    tags = _tags_from_properties(properties)
    last_reported = _field(item, "LastReportedAt", "lastReportedAt", "last_reported_at")
    return Resource(
        arn=arn,
        resource_type=resource_type.lower(),
        region=region,
        service=service.lower(),
        tags=tags,
        last_reported_at=last_reported if isinstance(last_reported, str) else None,
    )


def _field(item: Mapping[str, Any], *names: str) -> Any:
    for name in names:
        if name in item:
            return item[name]
    return None


def _tags_from_properties(properties: object) -> dict[str, str] | None:
    if not isinstance(properties, list):
        return None

    for prop in properties:
        if not isinstance(prop, Mapping):
            continue
        name = _field(prop, "Name", "name")
        if not isinstance(name, str) or name.lower() != "tags":
            continue

        data = _field(prop, "Data", "data")
        if isinstance(data, str):
            try:
                data = json.loads(data)
            except json.JSONDecodeError:
                return None

        if isinstance(data, Mapping):
            if all(isinstance(key, str) and isinstance(value, str) for key, value in data.items()):
                return dict(data)
            return None

        if isinstance(data, list):
            tags: dict[str, str] = {}
            for entry in data:
                if not isinstance(entry, Mapping):
                    return None
                key = _field(entry, "Key", "key")
                value = _field(entry, "Value", "value")
                if not isinstance(key, str) or not isinstance(value, str):
                    return None
                tags[key] = value
            return tags
        return None

    return None
