"""Lambda entry point and per-run orchestration."""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from .actions import ActionRunner
from .aws import DynamoCatalog, DynamoResourceState, ResourceExplorer
from .rules import CatalogEntry, Finding, catalog_entry_from_item, evaluate_resource

LogWriter = Callable[[Mapping[str, object]], None]
_ACTIONABLE_FINDINGS = frozenset({
    "expired",
    "missing_expiry",
    "age_threshold_exceeded",
})


@dataclass(frozen=True)
class Dependencies:
    explorer: ResourceExplorer
    catalog: DynamoCatalog
    state: DynamoResourceState
    log: LogWriter
    notifier: Any | None = None
    action_runner: ActionRunner | None = None
    run_lock: Any | None = None
    regional_factory: Any | None = None
    action_inspector: Any | None = None
    region: str = "ap-south-1"
    endpoint_reader: Any | None = None
    ecs_tag_reader: Callable[[str], Mapping[str, str] | None] | None = None


def run_once(
    dependencies: Dependencies,
    now: datetime | None = None,
    run_id: str | None = None,
) -> dict[str, object]:
    current_time = now or datetime.now(UTC)
    if current_time.tzinfo is None or current_time.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    current_run_id = run_id or str(uuid.uuid4())
    status = "failed"

    dependencies.log({"event": "run started", "run_id": current_run_id})
    lock_acquired = False
    try:
        if dependencies.run_lock is not None:
            lock_acquired = dependencies.run_lock.acquire_run_lock(
                current_run_id,
                current_time,
                lease_seconds=16 * 60,
            )
            if not lock_acquired:
                status = "skipped"
                dependencies.log({
                    "event": "run skipped",
                    "run_id": current_run_id,
                    "reason": "another_run_holds_lock",
                })
                if dependencies.notifier is not None:
                    dependencies.notifier.send({
                        "run_id": current_run_id,
                        "status": "run skipped",
                        "errors": [{
                            "resource_type": "run",
                            "error_code": "ConcurrentRun",
                        }],
                    })
                return {"run_id": current_run_id, "status": "skipped"}

        result = _run_regions(dependencies, current_time, current_run_id) if dependencies.regional_factory else _run(dependencies, current_time, current_run_id)
        status = "succeeded"
        return result
    except Exception as exc:
        error_code = type(exc).__name__
        dependencies.log({
            "event": "run error",
            "run_id": current_run_id,
            "error_type": error_code,
        })
        if dependencies.notifier is not None:
            try:
                report: dict[str, Any] = {
                    "run_id": current_run_id,
                    "status": "run failed",
                    "errors": [{
                        "resource_type": "run",
                        "error_code": error_code,
                    }],
                }
                dependencies.notifier.send(report)
            except Exception as notify_error:  # noqa: BLE001
                dependencies.log({
                    "event": "error notification failed",
                    "run_id": current_run_id,
                    "error_type": type(notify_error).__name__,
                })
        raise
    finally:
        if lock_acquired and dependencies.run_lock is not None:
            try:
                released = dependencies.run_lock.release_run_lock(current_run_id)
                if not released:
                    dependencies.log({
                        "event": "run lock release skipped",
                        "run_id": current_run_id,
                        "reason": "lease_no_longer_owned",
                    })
            except Exception as exc:  # noqa: BLE001
                dependencies.log({
                    "event": "run lock release failed",
                    "run_id": current_run_id,
                    "error_type": type(exc).__name__,
                })
        dependencies.log({
            "event": "run finished",
            "run_id": current_run_id,
            "status": status,
        })


def _run(
    dependencies: Dependencies,
    now: datetime,
    run_id: str,
) -> dict[str, object]:
    items = dependencies.catalog.load_items()
    global_item = next(
        (item for item in items if item.get("config_key") == "GLOBAL"),
        {},
    )
    mode, mode_valid = _configured_mode(global_item.get("mode"))
    configuration_errors: list[dict[str, str]] = []
    if not mode_valid:
        configuration_errors.append({
            "resource_type": "configuration",
            "error_code": "InvalidMode",
        })
        dependencies.log({
            "event": "configuration warning",
            "run_id": run_id,
            "reason": "missing_or_invalid_mode",
            "fallback": "AUDIT_ONLY",
        })

    grace_period_hours = _positive_integer(global_item.get("grace_period_hours"))
    max_actions_per_run = _positive_integer(global_item.get("max_actions_per_run"))
    if grace_period_hours is None or max_actions_per_run is None:
        configuration_errors.append({
            "resource_type": "configuration",
            "error_code": "InvalidActionSafetyLimits",
        })
        dependencies.log({
            "event": "configuration warning",
            "run_id": run_id,
            "reason": "invalid_action_safety_limits",
            "actions_disabled": True,
        })

    protected_arns = global_item.get("protected_resource_arns", [])
    protection_config_valid = (
        isinstance(protected_arns, list)
        and bool(protected_arns)
        and all(isinstance(arn, str) and arn for arn in protected_arns)
    )
    if not protection_config_valid:
        protected_arns = []
        configuration_errors.append({
            "resource_type": "configuration",
            "error_code": "InvalidProtectedResourceList",
        })
        dependencies.log({
            "event": "configuration warning",
            "run_id": run_id,
            "reason": "invalid_protected_resource_list",
            "actions_disabled": True,
        })
    protected = set(protected_arns)

    catalog: dict[str, CatalogEntry] = {}
    for item in items:
        key = item.get("config_key")
        if not isinstance(key, str) or not key.startswith("TYPE#"):
            continue
        try:
            entry = catalog_entry_from_item(item)
        except ValueError:
            dependencies.log({
                "event": "catalog entry disabled",
                "run_id": run_id,
                "reason": "invalid_catalog_entry",
            })
            continue
        catalog[entry.resource_type] = entry

    discovery = dependencies.explorer.discover()
    type_counts: dict[str, int] = {}
    disabled_type_counts: dict[str, int] = {}
    finding_counts: dict[str, int] = {}
    report_findings: list[dict[str, object]] = []
    inventory: list[dict[str, object]] = []
    resource_states: dict[str, dict[str, Any]] = {}
    action_candidates: list[dict[str, Any]] = []
    checked_count = 0
    disabled_count = 0
    protection_config_skip_count = 0

    for resource in discovery.resources:
        if resource.region != dependencies.region or resource.service == "iam":
            continue
        if resource.arn in protected or (
            resource.tags is not None
            and resource.tags.get("project") == "resource-lifecycle-manager"
        ):
            continue
        if resource.resource_type not in {"ec2:instance", "ecs:service", "ec2:natgateway", "ec2:elastic-ip", "elasticloadbalancing:loadbalancer", "ec2:vpc-endpoint"}:
            continue
        if resource.resource_type == "ec2:vpc-endpoint":
            # Gateway endpoints are free; only confirmed interface endpoints qualify.
            if dependencies.endpoint_reader is None or not dependencies.endpoint_reader(resource.arn, resource.region):
                continue
        type_counts[resource.resource_type] = type_counts.get(resource.resource_type, 0) + 1

        entry = catalog.get(resource.resource_type)
        if entry is None or not entry.enabled:
            disabled_count += 1
            disabled_type_counts[resource.resource_type] = (
                disabled_type_counts.get(resource.resource_type, 0) + 1
            )
            entry = CatalogEntry(resource.resource_type, True)
        if not protection_config_valid:
            protection_config_skip_count += 1

        if (
            resource.resource_type == "ecs:service"
            and resource.tags is None
            and dependencies.ecs_tag_reader is not None
        ):
            ecs_tags = dependencies.ecs_tag_reader(resource.arn)
            if ecs_tags is not None and all(
                isinstance(key, str) and isinstance(value, str)
                for key, value in ecs_tags.items()
            ):
                resource = replace(resource, tags=dict(ecs_tags))
            else:
                dependencies.log({
                    "event": "tag lookup unavailable",
                    "run_id": run_id,
                    "resource_type": resource.resource_type,
                    "reason": "invalid_tag_response",
                })

        state = dependencies.state.get(resource.arn) or {}
        first_seen_at = _stored_datetime(state.get("first_seen_at"), now) or now
        findings = (evaluate_resource(resource, entry, first_seen_at, now)
                    if resource.resource_type in {"ec2:instance", "ecs:service"}
                    else [Finding("chargeable_resource")])
        inventory.append({
            "resource_arn": resource.arn, "resource_type": resource.resource_type,
            "service": resource.service, "region": resource.region,
            "expiry": (resource.tags or {}).get("expiry", "missing") if resource.tags is not None else "unknown",
            "age_days": max(0, (now - first_seen_at).days),
            "age_source": "first_seen_estimate", "codes": [f.code for f in findings],
        })
        eligible_action = True
        if dependencies.region == "ap-south-1" and entry.action_handler and dependencies.action_inspector:
            try:
                inspection = dependencies.action_inspector(entry.action_handler, resource.arn)
                eligible_action = inspection.get("stoppable") is True
                inventory[-1]["action_note"] = inspection.get("skip_reason") or "eligible; warning/grace gates still apply"
            except Exception as exc:
                eligible_action = False
                inventory[-1]["action_note"] = f"report-only: eligibility unknown ({type(exc).__name__})"
        previous_findings = state.get("findings", {})
        if not isinstance(previous_findings, Mapping):
            previous_findings = {}
        current_findings: dict[str, dict[str, str]] = {}
        for finding in findings:
            old_finding = previous_findings.get(finding.code)
            if not isinstance(old_finding, Mapping):
                old_finding = {}
            first_detected_at = _stored_datetime(
                old_finding.get("first_detected_at"),
                now,
            )
            first_run_id = old_finding.get("first_run_id")
            if not isinstance(first_run_id, str):
                first_run_id = run_id
            notified_at = old_finding.get("notified_at")
            notified_run_id = old_finding.get("notified_run_id")

            current_finding: dict[str, str] = {
                "first_detected_at": first_detected_at.isoformat(),
                "first_run_id": first_run_id,
            }
            if isinstance(notified_at, str) and isinstance(notified_run_id, str):
                current_finding["notified_at"] = notified_at
                current_finding["notified_run_id"] = notified_run_id
            current_findings[finding.code] = current_finding
            finding_counts[finding.code] = finding_counts.get(finding.code, 0) + 1
            dependencies.log({
                "event": "finding",
                "run_id": run_id,
                "resource_type": resource.resource_type,
                "finding": finding.code,
                "mode": mode,
                "grace_elapsed": _finding_grace_elapsed(
                    current_finding,
                    run_id,
                    now,
                    grace_period_hours,
                ),
            })

        unnotified_codes = [
            code
            for code, item in current_findings.items()
            if "notified_at" not in item
        ]
        if unnotified_codes:
            report_findings.append({
                "resource_arn": resource.arn,
                "resource_type": resource.resource_type,
                "codes": unnotified_codes,
            })

        previous_action = state.get("pending_action", {})
        if not isinstance(previous_action, Mapping):
            previous_action = {}
        eligible_codes = sorted(set(current_findings) & _ACTIONABLE_FINDINGS)
        action_codes = (
            eligible_codes
            if eligible_codes and set(current_findings).issubset(_ACTIONABLE_FINDINGS)
            else []
        )
        action_started_at = _action_grace_start(current_findings, action_codes)
        grace_elapsed = (
            action_started_at is not None
            and grace_period_hours is not None
            and now >= action_started_at + timedelta(hours=grace_period_hours)
            and all(
                current_findings[code].get("first_run_id") != run_id
                and current_findings[code].get("notified_at")
                for code in action_codes
            )
        )
        state_pending = dict(previous_action)
        if not current_findings and state_pending.get("status") not in {"completed"}:
            state_pending = {"status": "cancelled", "attempts": 0}
        elif action_codes and state_pending.get("finding_codes") != action_codes:
            state_pending = {"status": "ready", "attempts": 0}

        resource_state: dict[str, Any] = {
            "first_seen_at": first_seen_at.isoformat(),
            "findings": current_findings,
            "updated_at": now.isoformat(),
        }
        if state_pending:
            resource_state["pending_action"] = state_pending
        resource_states[resource.arn] = resource_state

        if (
            dependencies.region == "ap-south-1"
            and mode == "ENFORCE"
            and mode_valid
            and eligible_action
            and entry.actions_enabled
            and entry.action_handler is not None
            and action_codes
            and grace_elapsed
            and protection_config_valid
            and grace_period_hours is not None
            and max_actions_per_run is not None
            and dependencies.action_runner is not None
            and dependencies.notifier is not None
            and state_pending.get("status") not in {
                "completed",
                "cancelled",
                "not_actionable",
                "precondition_failed",
            }
            and not (
                state_pending.get("status") == "failed"
                and (
                    state_pending.get("retryable") is not True
                    or state_pending.get("attempts", 0) >= 3
                )
            )
        ):
            attempts = state_pending.get("attempts", 0)
            if type(attempts) is not int or not 0 <= attempts <= 3:
                dependencies.log({
                    "event": "action skipped",
                    "run_id": run_id,
                    "resource_type": resource.resource_type,
                    "reason": "invalid_persisted_attempt_count",
                })
                continue
            action_candidates.append({
                "resource_arn": resource.arn,
                "resource_type": resource.resource_type,
                "handler": entry.action_handler,
                "resource": resource,
                "catalog_entry": entry,
                "first_seen_at": first_seen_at,
                "protected_arns": protected,
                "finding_codes": action_codes,
                "attempts": attempts,
                "pending_action": state_pending,
            })

        checked_count += 1

    summary: dict[str, object] = {
        "event": "inventory summary",
        "run_id": run_id,
        "complete": discovery.complete,
        "pages": discovery.pages,
        "discovered_count": sum(type_counts.values()),
        "checked_count": checked_count,
        "disabled_count": disabled_count,
        "disabled_type_counts": disabled_type_counts,
        "protection_config_skip_count": protection_config_skip_count,
        "protection_config_valid": protection_config_valid,
        "findings_count": sum(finding_counts.values()),
        "resource_type_counts": type_counts,
        "mode": mode,
    }
    dependencies.log(summary)

    report: dict[str, Any] = {
        "run_id": run_id,
        "status": "findings" if finding_counts else "completed",
        "region": dependencies.region,
        "inventory": inventory,
        "summary": summary,
        "findings": report_findings,
        "actions": [],
        "errors": configuration_errors,
    }
    if report_findings or configuration_errors:
        if configuration_errors and not report_findings:
            report["status"] = "configuration warning"
        if dependencies.notifier is not None:
            dependencies.notifier.send(report)
            for item in report_findings:
                state = resource_states[item["resource_arn"]]
                finding_state = state["findings"]
                for code in item["codes"]:
                    finding_state[code]["notified_at"] = now.isoformat()
                    finding_state[code]["notified_run_id"] = run_id
        else:
            dependencies.log({
                "event": "notification unavailable",
                "run_id": run_id,
                "reason": "sns_not_configured",
            })

    for resource_arn, state in resource_states.items():
        dependencies.state.put(resource_arn, state)

    action_results: list[dict[str, object]] = []
    action_errors: list[dict[str, object]] = []
    enforcement_ready = (
        mode == "ENFORCE"
        and mode_valid
        and protection_config_valid
        and grace_period_hours is not None
        and max_actions_per_run is not None
        and discovery.complete
        and dependencies.action_runner is not None
        and dependencies.notifier is not None
    )
    if action_candidates and not discovery.complete:
        dependencies.log({
            "event": "actions blocked",
            "run_id": run_id,
            "reason": "incomplete_inventory",
        })
        action_errors.append({
            "resource_type": "run",
            "error_code": "IncompleteInventory",
        })
    elif action_candidates and not enforcement_ready:
        dependencies.log({
            "event": "actions blocked",
            "run_id": run_id,
            "reason": "enforcement_prerequisites_not_met",
        })
    elif action_candidates and len(action_candidates) > (max_actions_per_run or 0):
        dependencies.log({
            "event": "actions blocked",
            "run_id": run_id,
            "reason": "per_run_action_limit_exceeded",
            "eligible_count": len(action_candidates),
            "configured_limit": max_actions_per_run,
        })
        report["status"] = "action limit exceeded"
        action_errors.append({
            "resource_type": "run",
            "error_code": "ActionLimitExceeded",
        })
    elif enforcement_ready:
        for candidate in action_candidates:
            result = _execute_candidate(
                dependencies,
                candidate,
                resource_states[candidate["resource_arn"]],
                now,
                run_id,
            )
            action_results.append(result)
            if result["status"] == "failed":
                action_errors.append({
                    "resource_type": result["resource_type"],
                    "error_code": result.get("error_code", "ActionFailed"),
                })
            dependencies.log({
                "event": "action result",
                "run_id": run_id,
                "resource_type": result["resource_type"],
                "status": result["status"],
                "attempts": result["attempts"],
                "error_code": result.get("error_code"),
            })
            dependencies.state.put(
                candidate["resource_arn"],
                resource_states[candidate["resource_arn"]],
            )

    if action_results or action_errors:
        report["actions"] = action_results
        report["errors"] = action_errors
        if any(
            error.get("error_code") == "ActionLimitExceeded"
            for error in action_errors
        ):
            report["status"] = "action limit exceeded"
        elif any(
            error.get("error_code") == "IncompleteInventory"
            for error in action_errors
        ):
            report["status"] = "actions blocked"
        else:
            report["status"] = "action failures" if action_errors else "action results"
        dependencies.notifier.send(report)

    summary["actions_enabled"] = any(
        result["status"] in {"completed", "pending"}
        for result in action_results
    )
    summary["actions_attempted"] = len(action_results)
    dependencies.log({
        "event": "run summary",
        "run_id": run_id,
        "mode": summary["mode"],
        "complete": summary["complete"],
        "findings_count": summary["findings_count"],
        "actions_attempted": summary["actions_attempted"],
        "actions_enabled": summary["actions_enabled"],
    })
    return summary


def _execute_candidate(
    dependencies: Dependencies,
    candidate: Mapping[str, Any],
    resource_state: dict[str, Any],
    now: datetime,
    run_id: str,
) -> dict[str, object]:
    arn = candidate["resource_arn"]
    resource_type = candidate["resource_type"]
    pending = dict(candidate["pending_action"])
    pending.update({
        "status": "started",
        "finding_codes": candidate["finding_codes"],
        "started_at": now.isoformat(),
    })
    resource_state["pending_action"] = pending

    def persist_attempt(attempt: int) -> None:
        pending["attempts"] = attempt
        pending["status"] = "started"
        resource_state["pending_action"] = pending
        dependencies.state.put(arn, resource_state)

    resource = candidate["resource"]
    catalog_entry = candidate["catalog_entry"]
    first_seen_at = candidate["first_seen_at"]
    protected_arns = candidate["protected_arns"]

    def recheck_current_rules(current_state: Mapping[str, Any]) -> bool:
        tags = current_state.get("tags")
        if not isinstance(tags, Mapping) or not all(
            isinstance(key, str) and isinstance(value, str)
            for key, value in tags.items()
        ):
            return False
        if (
            arn in protected_arns
            or tags.get("project") == "resource-lifecycle-manager"
        ):
            return False
        current_resource = replace(resource, tags=dict(tags))
        current_findings = {
            finding.code
            for finding in evaluate_resource(
                current_resource,
                catalog_entry,
                first_seen_at,
                now,
            )
        }
        return bool(current_findings & _ACTIONABLE_FINDINGS) and (
            current_findings.issubset(_ACTIONABLE_FINDINGS)
        )

    def save_restore(count):
        if "restore_desired_count" not in pending:
            pending["restore_desired_count"] = count
            dependencies.state.put(arn, resource_state)

    assert dependencies.action_runner is not None
    restore_options = {"on_restore": save_restore} if candidate["handler"] == "ecs-scale-to-zero" else {}
    execution = dependencies.action_runner.run(
        candidate["handler"],
        arn,
        candidate["attempts"],
        persist_attempt,
        pre_action_check=recheck_current_rules,
        **restore_options,
    )
    pending["status"] = execution.status
    pending["attempts"] = execution.attempts
    pending["updated_at"] = now.isoformat()
    pending["retryable"] = execution.retryable
    if execution.restore_desired_count is not None and "restore_desired_count" not in pending:
        pending["restore_desired_count"] = execution.restore_desired_count
    if execution.error_code:
        pending["error_code"] = execution.error_code
    resource_state["pending_action"] = pending
    return {
        "resource_arn": arn,
        "resource_type": resource_type,
        "status": execution.status,
        "attempts": execution.attempts,
        "error_code": execution.error_code,
        "restore_desired_count": pending.get("restore_desired_count"),
        "run_id": run_id,
    }


def _action_grace_start(
    finding_states: Mapping[str, Mapping[str, str]],
    action_codes: list[str],
) -> datetime | None:
    timestamps = [
        _stored_datetime(
            finding_states[code].get("notified_at")
            or finding_states[code].get("first_detected_at"),
            None,
        )
        for code in action_codes
    ]
    if not timestamps or any(timestamp is None for timestamp in timestamps):
        return None
    return max(timestamp for timestamp in timestamps if timestamp is not None)


def _finding_grace_elapsed(
    finding: Mapping[str, str],
    run_id: str,
    now: datetime,
    grace_period_hours: int | None,
) -> bool:
    if grace_period_hours is None or finding.get("first_run_id") == run_id:
        return False
    grace_start = _stored_datetime(
        finding.get("notified_at") or finding.get("first_detected_at"),
        None,
    )
    return (
        grace_start is not None
        and bool(finding.get("notified_at"))
        and now >= grace_start + timedelta(hours=grace_period_hours)
    )


def _stored_datetime(value: object, fallback: datetime | None) -> datetime | None:
    if not isinstance(value, str):
        return fallback
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return fallback
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return fallback
    return parsed


def _configured_mode(value: object) -> tuple[str, bool]:
    if isinstance(value, str) and value in {"AUDIT_ONLY", "ENFORCE"}:
        return value, True
    return "AUDIT_ONLY", False


def _positive_integer(value: object) -> int | None:
    if isinstance(value, Decimal):
        if not value.is_finite() or value != value.to_integral_value():
            return None
        value = int(value)
    if type(value) is int and value > 0:
        return value
    return None


def lambda_handler(event: Mapping[str, Any], context: Any) -> dict[str, object]:
    del event, context
    return run_once(_create_dependencies())


def _create_dependencies() -> Dependencies:
    import boto3
    from botocore.config import Config

    from .actions import AWSResourceActions
    from .notifications import SNSNotifier

    region = os.environ.get("AWS_REGION", "ap-south-1")
    if region != "ap-south-1":
        raise ValueError("this deployment supports only ap-south-1")

    view_arn = _required_environment("RESOURCE_EXPLORER_VIEW_ARN")
    catalog_table_name = _required_environment("CATALOG_TABLE_NAME")
    state_table_name = _required_environment("STATE_TABLE_NAME")
    notification_topic_arn = _required_environment("NOTIFICATION_TOPIC_ARN")

    explorer_client = boto3.client("resource-explorer-2", region_name=region)
    dynamodb = boto3.resource("dynamodb", region_name=region)
    state_adapter = DynamoResourceState(dynamodb.Table(state_table_name))
    sns_client = boto3.client("sns", region_name=region)
    action_client_config = Config(retries={"total_max_attempts": 1})
    ec2_client = boto3.client("ec2", region_name=region, config=action_client_config)
    ecs_client = boto3.client("ecs", region_name=region, config=action_client_config)
    resource_actions = AWSResourceActions(ec2_client, ecs_client, boto3.client("application-autoscaling", region_name=region))

    return Dependencies(
        explorer=ResourceExplorer(explorer_client, view_arn),
        catalog=DynamoCatalog(dynamodb.Table(catalog_table_name)),
        state=state_adapter,
        log=_write_json_log,
        notifier=SNSNotifier(sns_client, notification_topic_arn),
        action_runner=ActionRunner(resource_actions),
        run_lock=state_adapter,
        ecs_tag_reader=resource_actions.read_ecs_tags,
        regional_factory=lambda target: ResourceExplorer(
            boto3.client("resource-explorer-2", region_name=target),
            view_arn if target == region else None, region=target,
        ),
        action_inspector=resource_actions.inspect,
        endpoint_reader=lambda arn, target: any(
            item.get("VpcEndpointType") == "Interface" and item.get("State") != "deleted"
            for item in boto3.client("ec2", region_name=target).describe_vpc_endpoints(
                VpcEndpointIds=[arn.rsplit("/", 1)[-1]]).get("VpcEndpoints", [])
        ),
    )


def _required_environment(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise ValueError(f"required environment variable is missing: {name}")
    return value


def _write_json_log(record: Mapping[str, object]) -> None:
    print(json.dumps(record, sort_keys=True, separators=(",", ":")))


class _LoadedCatalog:
    def __init__(self, items):
        self.items = items

    def load_items(self):
        return self.items


def _run_regions(dependencies, now, run_id):
    items = dependencies.catalog.load_items()
    settings = next((item for item in items if item.get("config_key") == "GLOBAL"), {})
    regions = settings.get("regions")
    if (not isinstance(regions, list) or not regions
            or any(not isinstance(r, str) or r not in {"ap-south-1", "ap-southeast-1"} for r in regions)
            or len(set(regions)) != len(regions)):
        raise ValueError("GLOBAL.regions must contain unique Mumbai/Singapore region names")

    results, errors = {}, []
    # Mumbai first, before any potentially failing Singapore calls.
    for region in sorted(regions):
        regional_items = [dict(item) for item in items]
        for item in regional_items:
            if item.get("config_key") == "GLOBAL" and region != "ap-south-1":
                item["mode"] = "AUDIT_ONLY"
        try:
            regional = replace(dependencies,
                explorer=dependencies.regional_factory(region),
                catalog=_LoadedCatalog(regional_items), region=region,
                action_runner=dependencies.action_runner if region == "ap-south-1" else None,
                ecs_tag_reader=dependencies.ecs_tag_reader if region == "ap-south-1" else None,
                action_inspector=dependencies.action_inspector if region == "ap-south-1" else None,
                regional_factory=None)
            results[region] = _run(regional, now, run_id)
            if not results[region]["complete"]:
                errors.append({"resource_type": region, "error_code": "IncompleteInventory"})
        except Exception as exc:
            errors.append({"resource_type": region, "error_code": type(exc).__name__})
            dependencies.log({"event": "regional sweep failed", "region": region, "error_type": type(exc).__name__})
    if dependencies.notifier is not None and errors:
        dependencies.notifier.send({"run_id": run_id, "status": "coverage failure", "errors": errors})
    return {"run_id": run_id, "regions": results, "errors": errors}
