import unittest
from datetime import UTC, datetime, timedelta

from src.resource_lifecycle_manager.aws import (
    DynamoCatalog,
    DynamoResourceState,
    ResourceExplorer,
    _resource_from_item,
)


class FakeResourceExplorerClient:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.requests = []

    def list_resources(self, **request):
        self.requests.append(request)
        return next(self.responses)


class FakeDynamoTable:
    def __init__(self, scan_responses=None):
        self.scan_responses = iter(scan_responses or [])
        self.scan_requests = []
        self.get_requests = []
        self.items = {}

    def scan(self, **request):
        self.scan_requests.append(request)
        return next(self.scan_responses)

    def get_item(self, **request):
        self.get_requests.append(request)
        return {"Item": self.items.get(request["Key"]["resource_arn"])}

    def update_item(self, **request):
        resource_arn = request["Key"]["resource_arn"]
        values = request["ExpressionAttributeValues"]
        item = self.items.setdefault(resource_arn, {"resource_arn": resource_arn})
        item.setdefault("first_seen_at", values[":first_seen"])
        item["findings"] = values[":findings"]
        item["updated_at"] = values[":updated_at"]
        pending_key = request["ExpressionAttributeNames"].get("#pending_action")
        if pending_key is not None:
            item[pending_key] = values[":pending_action"]


class ConditionalCheckFailed(Exception):
    response = {"Error": {"Code": "ConditionalCheckFailedException"}}  # noqa: RUF012


class FakeRunLockTable:
    def __init__(self):
        self.item = {}

    def update_item(self, **request):
        names = request["ExpressionAttributeNames"]
        values = request["ExpressionAttributeValues"]
        if request["UpdateExpression"].startswith("SET"):
            expires_key = names["#expires"]
            if self.item.get(expires_key, 0) > values[":now"]:
                raise ConditionalCheckFailed()
            self.item[names["#run_id"]] = values[":run_id"]
            self.item[expires_key] = values[":expires"]
            return

        if self.item.get(names["#run_id"]) != values[":run_id"]:
            raise ConditionalCheckFailed()
        self.item.pop(names["#run_id"], None)
        self.item.pop(names["#expires"], None)


class ResourceExplorerTests(unittest.TestCase):
    def test_inventory_paginates_and_normalizes_tag_properties(self) -> None:
        client = FakeResourceExplorerClient([
            {
                "Resources": [{
                    "Arn": "arn:aws:ec2:ap-south-1:123456789012:instance/i-example",
                    "ResourceType": "EC2:Instance",
                    "Region": "ap-south-1",
                    "Service": "EC2",
                    "Properties": [{
                        "Name": "tags",
                        "Data": [{"Key": "expiry", "Value": "2026-12-10"}],
                    }],
                }],
                "NextToken": "next",
            },
            {"Resources": [],},
        ])

        result = ResourceExplorer(client, "view-arn").discover()

        self.assertTrue(result.complete)
        self.assertEqual(result.pages, 2)
        self.assertEqual(result.resources[0].resource_type, "ec2:instance")
        self.assertEqual(result.resources[0].tags, {"expiry": "2026-12-10"})
        self.assertEqual(client.requests[0]["Filters"]["FilterString"], "region:ap-south-1")
        self.assertEqual(client.requests[1]["NextToken"], "next")

    def test_absent_tag_property_means_visibility_is_unknown(self) -> None:
        resource = _resource_from_item({
            "Arn": "arn:aws:ec2:ap-south-1:123456789012:instance/i-example",
            "ResourceType": "ec2:instance",
            "Region": "ap-south-1",
            "Service": "ec2",
        })
        self.assertIsNone(resource.tags)

    def test_result_cap_marks_inventory_incomplete_when_more_pages_exist(self) -> None:
        client = FakeResourceExplorerClient([{
            "Count": {"Complete": False},
            "Resources": [{
                "Arn": f"arn:aws:ec2:ap-south-1:123456789012:instance/i-{index}",
                "ResourceType": "ec2:instance",
                "Region": "ap-south-1",
                "Service": "ec2",
            } for index in range(2)],
            "NextToken": "more",
        }])

        result = ResourceExplorer(client, "view-arn").discover(max_results=1)

        self.assertFalse(result.complete)
        self.assertEqual(len(result.resources), 1)

    def test_explicit_incomplete_count_is_preserved(self) -> None:
        client = FakeResourceExplorerClient([{
            "Count": {"Complete": False},
            "Resources": [],
        }])
        result = ResourceExplorer(client, "view-arn").discover()
        self.assertFalse(result.complete)

    def test_catalog_scan_follows_dynamodb_pagination(self) -> None:
        table = FakeDynamoTable([
            {"Items": [{"config_key": "GLOBAL"}], "LastEvaluatedKey": {"config_key": "next"}},
            {"Items": [{"config_key": "TYPE#ec2:instance"}]},
        ])
        items = DynamoCatalog(table).load_items()
        self.assertEqual(len(items), 2)
        self.assertTrue(table.scan_requests[0]["ConsistentRead"])
        self.assertEqual(
            table.scan_requests[1]["ExclusiveStartKey"],
            {"config_key": "next"},
        )

    def test_state_adapter_round_trips_resource_state(self) -> None:
        table = FakeDynamoTable()
        state = DynamoResourceState(table)
        value = {
            "first_seen_at": "2026-12-10T12:00:00+00:00",
            "findings": {},
            "updated_at": "2026-12-10T12:00:00+00:00",
        }
        state.put("resource-arn", value)
        table.items["resource-arn"]["pending_action"] = {"attempts": 1}
        state.put("resource-arn", {
            "first_seen_at": "2026-12-11T12:00:00+00:00",
            "findings": {"expired": {"first_run_id": "run"}},
            "updated_at": "2026-12-11T12:00:00+00:00",
        })
        stored = state.get("resource-arn")
        self.assertEqual(stored, {
            "resource_arn": "resource-arn",
            "first_seen_at": value["first_seen_at"],
            "findings": {"expired": {"first_run_id": "run"}},
            "updated_at": "2026-12-11T12:00:00+00:00",
            "pending_action": {"attempts": 1},
        })
        self.assertTrue(table.get_requests[-1]["ConsistentRead"])

    def test_run_lock_is_exclusive_and_released_by_owning_run(self) -> None:
        state = DynamoResourceState(FakeRunLockTable())
        now = datetime(2026, 12, 10, tzinfo=UTC)

        self.assertTrue(state.acquire_run_lock("run-one", now, 60))
        self.assertFalse(state.acquire_run_lock("run-two", now, 60))
        self.assertFalse(state.release_run_lock("run-two"))
        later = now + timedelta(seconds=61)
        self.assertTrue(state.acquire_run_lock("run-two", later, 60))
        self.assertFalse(state.release_run_lock("run-one"))
        self.assertTrue(state.release_run_lock("run-two"))


if __name__ == "__main__":
    unittest.main()
