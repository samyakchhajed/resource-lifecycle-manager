"""SNS email notifications with deterministic, code-built content."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping
from typing import Any

MAX_MESSAGE_LENGTH = 240_000


class SNSNotifier:
    def __init__(self, client: Any, topic_arn: str) -> None:
        if not topic_arn:
            raise ValueError("SNS topic ARN is required")
        self._client = client
        self._topic_arn = topic_arn

    def send(self, report: Mapping[str, Any]) -> None:
        subject = _public(f"RLM | {_region(report.get('region', 'Report'))} | {report.get('status', 'report')}")
        body = _render_report(report)
        encoded = body.encode("utf-8")
        while encoded:
            chunk = encoded[:MAX_MESSAGE_LENGTH].decode("utf-8", errors="ignore")
            self._client.publish(TopicArn=self._topic_arn, Subject=subject[:100], Message=chunk)
            encoded = encoded[len(chunk.encode("utf-8")):]



REGIONS = {"ap-south-1": "Mumbai", "ap-southeast-1": "Singapore",
           "global/unassigned": "Global services"}
ISSUES = {
    "chargeable_resource": "chargeable resource exists; actual cost not queried",
    "missing_expiry": "expiry missing", "expired": "expired",
    "invalid_expiry": "invalid expiry", "invalid_keep_exception": "invalid keep exception",
    "age_threshold_exceeded": "age limit reached",
}


def _public(value: object) -> str:
    """Keep account numbers and ARN prefixes out of every email text field."""
    text = str(value).replace("\r", " ").replace("\n", " ")
    text = re.sub(r"arn:[^\s;,]+", "[resource]", text)
    return re.sub(r"(?<!\d)\d{12}(?!\d)", "[account]", text)


def _label(resource: Mapping[str, Any]) -> str:
    arn = str(resource.get("resource_arn", ""))
    parts = arn.split(":", 5)
    if arn.startswith("arn:"):
        value = parts[5] if len(parts) == 6 else "resource"
    else:
        value = arn or "resource"
    # ECS names, EC2 IDs, log-group names, and other short resource identifiers.
    value = value.rsplit("/", 1)[-1].rsplit(":", 1)[-1] or "resource"
    return _public(value[:80])


def _region(value: object) -> str:
    return REGIONS.get(str(value), _public(value))


def _render_report(report: Mapping[str, Any]) -> str:
    summary = report.get("summary") or {}
    inventory = report.get("inventory") or []
    findings = report.get("findings") or []
    actions = report.get("actions") or []
    errors = report.get("errors") or []
    lines = ["RESOURCE LIFECYCLE MANAGER"]
    if report.get("region"):
        lines.append(_region(report["region"]))
    if summary:
        mode = "AUDIT ONLY - no resource actions" if summary.get("mode") == "AUDIT_ONLY" else "ENFORCEMENT"
        lines.extend([mode,
            "Inventory: " + ("complete" if summary.get("complete") else "INCOMPLETE - actions blocked"),
            f"Resources discovered: {summary.get('discovered_count', 0)}"])
        if summary.get("mode") == "AUDIT_ONLY":
            lines.append("Actions attempted: 0")
        elif actions:
            lines.append(f"Actions attempted: {len(actions)}")
        else:
            lines.append("This is the inventory/warning report; action results follow if attempted.")
    else:
        lines.append(_public(report.get("status", "report")).replace("_", " "))
    lines.append("")
    unknown = sum("tag_visibility_unknown" in item.get("codes", []) for item in inventory)

    # A resource appears once, even if it has several findings or a new warning.
    review = {item.get("resource_arn", ""): item for item in inventory if any(
        code in ISSUES for code in item.get("codes", []))}
    for item in findings:
        if any(code in ISSUES for code in item.get("codes", [])):
            review.setdefault(item.get("resource_arn", ""), item)
    if review:
        lines.append(f"NEEDS ATTENTION: {len(review)} " + ("resource" if len(review) == 1 else "resources"))
        for item in review.values():
            issues = ", ".join(ISSUES[code] for code in item.get("codes", []) if code in ISSUES)
            kind = _public(item.get("resource_type", "resource"))
            lines.append(f"- {_label(item)} ({kind}): {issues}")
            if "age_days" in item:
                lines.append(f"  Expiry: {_public(item.get('expiry', 'unknown'))}; seen for {item['age_days']} days (estimated)")
            note = item.get("action_note", "")
            if note and note != "eligible; warning/grace gates still apply":
                readable = {"non_stoppable_spot": "Spot instance cannot be stopped",
                    "instance_store_or_unknown_root_device": "instance cannot be safely stopped",
                    "autoscaling_configured_or_unknown": "autoscaling configured or unknown"}.get(note, note)
                lines.append(f"  Report only: {_public(readable)}")
        lines.append("")
    elif inventory:
        if unknown == len(inventory):
            noun = "resource" if unknown == 1 else "resources"
            lines.extend([f"Expiry not evaluated: tags unavailable for all {unknown} reported {noun}.", ""])
        elif unknown:
            lines.extend(["No confirmed issues among resources with visible tags; some resources could not be checked.", ""])
        else:
            lines.extend(["No expiry or age issues found among reported resources.", ""])

    if inventory:
        counts = Counter(str(item.get("service", "unknown")) for item in inventory)
        lines.append("INVENTORY COUNTS")
        lines.extend(f"- {_public(service)}: {count}" for service, count in sorted(counts.items()))
        if unknown and (review or unknown != len(inventory)):
            noun = "resource" if unknown == 1 else "resources"
            lines.append(f"Expiry could not be checked for {unknown} {noun} because tags were unavailable.")
        lines.append("")

    if actions:
        lines.append("ACTION RESULTS")
        for item in actions:
            line = f"- {_label(item)}: {_public(item.get('status', 'unknown')).replace('_', ' ')}"
            if item.get("error_code"):
                line += f" ({_public(item['error_code'])})"
            if item.get("restore_desired_count") is not None:
                line += f"; original desired count: {item['restore_desired_count']}"
            lines.append(line)
        lines.append("")

    if errors:
        lines.append("CHECKS THAT FAILED")
        for item in errors:
            lines.append(f"- {_region(item.get('resource_type', 'run'))}: {_public(item.get('error_code', 'unknown'))}")
        lines.append("Review these failures before enabling enforcement.")
    return "\n".join(lines).strip()
