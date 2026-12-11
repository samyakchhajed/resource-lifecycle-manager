"""Deterministic, AWS-independent resource rule evaluation."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, timezone
from decimal import Decimal

MUMBAI_TIMEZONE = timezone(timedelta(hours=5, minutes=30))
_DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_RESOURCE_TYPE_PATTERN = re.compile(r"^[a-z0-9-]+:[a-z0-9:/_-]+$")
_KNOWN_HANDLERS = frozenset({"ec2-stop", "ecs-scale-to-zero"})


@dataclass(frozen=True)
class Resource:
    arn: str
    resource_type: str
    region: str
    service: str
    tags: Mapping[str, str] | None
    last_reported_at: str | None = None


@dataclass(frozen=True)
class CatalogEntry:
    resource_type: str
    enabled: bool
    age_threshold_days: int | None = None
    action_handler: str | None = None
    actions_enabled: bool = False


@dataclass(frozen=True)
class Finding:
    code: str


def parse_mumbai_expiry(value: str) -> datetime:
    """Parse an expiry date or a date-time explicitly expressed in Mumbai time."""
    if _DATE_PATTERN.fullmatch(value):
        expiry_date = date.fromisoformat(value) + timedelta(days=1)
        return datetime.combine(expiry_date, time.min, tzinfo=MUMBAI_TIMEZONE)

    try:
        expiry = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("expiry must be YYYY-MM-DD or an ISO 8601 date-time") from exc

    if expiry.tzinfo is None or expiry.utcoffset() != MUMBAI_TIMEZONE.utcoffset(None):
        raise ValueError("date-time expiry must include the Mumbai +05:30 offset")
    return expiry


def catalog_entry_from_item(item: Mapping[str, object]) -> CatalogEntry:
    """Validate a DynamoDB catalog item; invalid items are disabled by the caller."""
    key = item.get("config_key")
    if not isinstance(key, str) or not key.startswith("TYPE#"):
        raise ValueError("catalog item key must use TYPE#<service>:<resource>")

    resource_type = key.removeprefix("TYPE#")
    if not _RESOURCE_TYPE_PATTERN.fullmatch(resource_type):
        raise ValueError("catalog item has an invalid resource type")

    enabled = item.get("enabled")
    if type(enabled) is not bool:
        raise ValueError("catalog enabled must be a boolean")

    age_threshold = item.get("age_threshold_days")
    if age_threshold is not None:
        if isinstance(age_threshold, Decimal):
            if (
                not age_threshold.is_finite()
                or age_threshold != age_threshold.to_integral_value()
            ):
                raise ValueError("age_threshold_days must be a positive integer")
            age_threshold = int(age_threshold)
        if type(age_threshold) is not int or age_threshold < 1:
            raise ValueError("age_threshold_days must be a positive integer")

    handler = item.get("action_handler")
    if handler is not None and (
        not isinstance(handler, str) or handler not in _KNOWN_HANDLERS
    ):
        raise ValueError("action_handler is not a code-defined handler")

    actions_enabled = item.get("actions_enabled", False)
    if type(actions_enabled) is not bool:
        raise ValueError("actions_enabled must be a boolean")
    if actions_enabled and (not enabled or handler is None):
        raise ValueError("actions require an enabled type and a known handler")
    if actions_enabled and (
        (handler == "ec2-stop" and resource_type != "ec2:instance")
        or (handler == "ecs-scale-to-zero" and resource_type != "ecs:service")
    ):
        raise ValueError("action handler does not match the catalog resource type")

    return CatalogEntry(
        resource_type=resource_type,
        enabled=enabled,
        age_threshold_days=age_threshold,
        action_handler=handler,
        actions_enabled=actions_enabled,
    )


def evaluate_resource(
    resource: Resource,
    catalog: CatalogEntry,
    first_seen_at: datetime,
    now: datetime,
) -> tuple[Finding, ...]:
    """Evaluate tag expiry, finite keep exceptions, and configured age."""
    if not catalog.enabled:
        return ()

    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    if first_seen_at.tzinfo is None or first_seen_at.utcoffset() is None:
        raise ValueError("first_seen_at must be timezone-aware")

    findings: list[Finding] = []
    tags = resource.tags
    suppress_expiry = False

    if tags is None:
        findings.append(Finding("tag_visibility_unknown"))
    else:
        keep_value = tags.get("keep", "").strip().lower()
        if keep_value == "true":
            keep_reason = tags.get("keep-reason", "").strip()
            keep_until = tags.get("keep-until", "").strip()
            try:
                if not keep_reason:
                    raise ValueError("keep-reason is required")
                if not keep_until:
                    raise ValueError("keep-until is required")
                if parse_mumbai_expiry(keep_until) > now.astimezone(MUMBAI_TIMEZONE):
                    suppress_expiry = True
                    findings.append(Finding("keep_exception_active"))
            except ValueError:
                findings.append(Finding("invalid_keep_exception"))

        if not suppress_expiry:
            expiry_value = tags.get("expiry")
            if expiry_value is None:
                findings.append(Finding("missing_expiry"))
            else:
                try:
                    expiry = parse_mumbai_expiry(expiry_value.strip())
                except ValueError:
                    findings.append(Finding("invalid_expiry"))
                else:
                    if now.astimezone(MUMBAI_TIMEZONE) >= expiry:
                        findings.append(Finding("expired"))

    if catalog.age_threshold_days is not None:
        age = now.astimezone(UTC) - first_seen_at.astimezone(UTC)
        if age >= timedelta(days=catalog.age_threshold_days):
            findings.append(Finding("age_threshold_exceeded"))

    return tuple(findings)
