"""SNS email notifications with deterministic, code-built content."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

MAX_MESSAGE_LENGTH = 240_000


class SNSNotifier:
    def __init__(self, client: Any, topic_arn: str) -> None:
        if not topic_arn:
            raise ValueError("SNS topic ARN is required")
        self._client = client
        self._topic_arn = topic_arn

    def send(self, report: Mapping[str, Any]) -> None:
        subject = f"Resource Lifecycle Manager: {report.get('status', 'report')}"
        body = _render_report(report)[:MAX_MESSAGE_LENGTH]
        self._client.publish(
            TopicArn=self._topic_arn,
            Subject=subject[:100],
            Message=body,
        )


def _render_report(report: Mapping[str, Any]) -> str:
    lines = [
        "Resource Lifecycle Manager report",
        f"Run: {report.get('run_id', 'unknown')}",
        f"Status: {report.get('status', 'report')}",
        "Region: ap-south-1",
        "",
    ]

    summary = report.get("summary")
    if isinstance(summary, Mapping):
        lines.extend([
            f"Discovered: {summary.get('discovered_count', 0)}",
            f"Detailed checks: {summary.get('checked_count', 0)}",
            f"Findings: {summary.get('findings_count', 0)}",
            f"Inventory complete: {summary.get('complete', False)}",
            "",
        ])

    findings = report.get("findings", [])
    if isinstance(findings, Sequence) and findings:
        lines.append("Resources requiring review:")
        for finding in findings:
            if not isinstance(finding, Mapping):
                continue
            lines.append(
                f"- {finding.get('resource_type', 'unknown')}: "
                f"{', '.join(finding.get('codes', []))}; "
                f"resource: {finding.get('resource_arn', 'unavailable')}"
            )
        lines.append("")

    actions = report.get("actions", [])
    if isinstance(actions, Sequence) and actions:
        lines.append("Action results:")
        for action in actions:
            if not isinstance(action, Mapping):
                continue
            restore_count = action.get("restore_desired_count")
            restore_note = (
                f"; previous desired count: {restore_count}"
                if type(restore_count) is int
                else ""
            )
            lines.append(
                f"- {action.get('resource_type', 'unknown')}: "
                f"{action.get('status', 'unknown')}; "
                f"resource: {action.get('resource_arn', 'unavailable')}"
                f"{restore_note}"
            )
        lines.append("")

    errors = report.get("errors", [])
    if isinstance(errors, Sequence) and errors:
        lines.append("Errors requiring review:")
        for error in errors:
            if isinstance(error, Mapping):
                lines.append(
                    f"- {error.get('resource_type', 'run')}: "
                    f"{error.get('error_code', 'UnknownError')}"
                )

    return "\n".join(lines)
