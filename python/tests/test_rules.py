import unittest
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from src.resource_lifecycle_manager.rules import (
    CatalogEntry,
    Resource,
    catalog_entry_from_item,
    evaluate_resource,
    parse_mumbai_expiry,
)

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
RESOURCE = Resource(
    arn="arn:aws:ec2:ap-south-1:123456789012:instance/i-example",
    resource_type="ec2:instance",
    region="ap-south-1",
    service="ec2",
    tags={},
)
ENABLED = CatalogEntry("ec2:instance", enabled=True)


class ExpiryRuleTests(unittest.TestCase):
    def test_date_only_expiry_is_valid_through_mumbai_date(self) -> None:
        expiry = parse_mumbai_expiry("2026-12-10")
        self.assertEqual(expiry.isoformat(), "2026-12-11T00:00:00+05:30")

    def test_rejects_date_time_without_mumbai_offset(self) -> None:
        with self.assertRaises(ValueError):
            parse_mumbai_expiry("2026-12-10T18:00:00Z")

    def test_unknown_tag_visibility_is_not_reported_as_missing_expiry(self) -> None:
        resource = Resource(
            RESOURCE.arn,
            RESOURCE.resource_type,
            RESOURCE.region,
            RESOURCE.service,
            tags=None,
        )
        findings = evaluate_resource(resource, ENABLED, NOW, NOW)
        self.assertEqual([finding.code for finding in findings], ["tag_visibility_unknown"])

    def test_confirmed_empty_tags_report_missing_expiry(self) -> None:
        findings = evaluate_resource(RESOURCE, ENABLED, NOW, NOW)
        self.assertEqual([finding.code for finding in findings], ["missing_expiry"])

    def test_expired_tag_and_age_threshold_are_independent(self) -> None:
        resource = Resource(
            RESOURCE.arn,
            RESOURCE.resource_type,
            RESOURCE.region,
            RESOURCE.service,
            tags={"expiry": "2026-12-01"},
        )
        first_seen = NOW - timedelta(days=8)
        catalog = CatalogEntry("ec2:instance", True, age_threshold_days=7)
        findings = evaluate_resource(resource, catalog, first_seen, NOW)
        self.assertEqual(
            {finding.code for finding in findings},
            {"expired", "age_threshold_exceeded"},
        )

    def test_active_finite_keep_suppresses_expiry_but_not_age(self) -> None:
        resource = Resource(
            RESOURCE.arn,
            RESOURCE.resource_type,
            RESOURCE.region,
            RESOURCE.service,
            tags={
                "expiry": "2026-12-01",
                "keep": "true",
                "keep-reason": "temporary investigation",
                "keep-until": "2026-12-20",
            },
        )
        catalog = CatalogEntry("ec2:instance", True, age_threshold_days=7)
        findings = evaluate_resource(resource, catalog, NOW - timedelta(days=8), NOW)
        self.assertEqual(
            {finding.code for finding in findings},
            {"keep_exception_active", "age_threshold_exceeded"},
        )

    def test_invalid_catalog_item_cannot_enable_unknown_handler(self) -> None:
        with self.assertRaises(ValueError):
            catalog_entry_from_item({
                "config_key": "TYPE#ec2:instance",
                "enabled": True,
                "action_handler": "load-arbitrary-code",
            })

    def test_catalog_accepts_dynamodb_decimal_age_threshold(self) -> None:
        catalog = catalog_entry_from_item({
            "config_key": "TYPE#ec2:instance",
            "enabled": True,
            "age_threshold_days": Decimal(30),
        })
        self.assertEqual(catalog.age_threshold_days, 30)

    def test_catalog_accepts_canonical_resource_types_with_paths(self) -> None:
        catalog = catalog_entry_from_item({
            "config_key": "TYPE#elasticloadbalancing:loadbalancer/app",
            "enabled": True,
        })
        self.assertEqual(
            catalog.resource_type,
            "elasticloadbalancing:loadbalancer/app",
        )

    def test_action_handler_must_match_enabled_resource_type(self) -> None:
        with self.assertRaises(ValueError):
            catalog_entry_from_item({
                "config_key": "TYPE#rds:db",
                "enabled": True,
                "action_handler": "ec2-stop",
                "actions_enabled": True,
            })


if __name__ == "__main__":
    unittest.main()
