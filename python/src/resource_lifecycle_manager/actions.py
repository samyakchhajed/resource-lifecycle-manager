"""Bounded, code-defined reversible AWS stop handlers."""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

_RETRYABLE_CODES = frozenset({
    "InternalError",
    "InternalFailure",
    "PriorRequestNotComplete",
    "RequestLimitExceeded",
    "RequestTimeout",
    "RequestTimeoutException",
    "ServiceUnavailable",
    "Throttling",
    "ThrottlingException",
    "TooManyRequestsException",
})
_RETRYABLE_EXCEPTION_NAMES = frozenset({
    "ConnectTimeoutError",
    "EndpointConnectionError",
    "ReadTimeoutError",
})
_INSTANCE_ID_PATTERN = re.compile(r"^i-[0-9a-f]+$")


@dataclass(frozen=True)
class ActionExecution:
    status: str
    attempts: int
    restore_desired_count: int | None = None
    error_code: str | None = None
    retryable: bool = False


class AWSResourceActions:
    """Pre-check, stop, and post-check only the explicitly supported types."""

    def __init__(self, ec2_client: Any, ecs_client: Any, autoscaling_client: Any = None) -> None:
        self._ec2 = ec2_client
        self._ecs = ecs_client
        self._autoscaling = autoscaling_client

    def read_ecs_tags(self, resource_arn: str) -> dict[str, str] | None:
        _ecs_service_parts(resource_arn)
        response = self._ecs.list_tags_for_resource(resourceArn=resource_arn)
        return _service_tags(response.get("tags"))

    def inspect(self, handler: str, resource_arn: str) -> dict[str, Any]:
        if handler == "ec2-stop":
            instance_id = _ec2_instance_id(resource_arn)
            response = self._ec2.describe_instances(InstanceIds=[instance_id])
            reservations = response.get("Reservations", [])
            instances = [
                instance
                for reservation in reservations
                for instance in reservation.get("Instances", [])
            ]
            if len(instances) != 1:
                raise ValueError("EC2 pre-action check did not find exactly one instance")
            state = instances[0].get("State", {}).get("Name")
            if not isinstance(state, str):
                raise ValueError("EC2 pre-action check returned no instance state")
            instance = instances[0]
            stoppable = instance.get("RootDeviceType") == "ebs"
            reason = "instance_store_or_unknown_root_device"
            if instance.get("InstanceLifecycle") == "spot":
                request_id = instance.get("SpotInstanceRequestId")
                requests = self._ec2.describe_spot_instance_requests(
                    SpotInstanceRequestIds=[request_id]
                ).get("SpotInstanceRequests", []) if request_id else []
                # Fleet/group members and cancelled requests cannot be stopped manually.
                request = requests[0] if len(requests) == 1 else {}
                tags = _service_tags(instance.get("Tags")) or {}
                fleet_member = any(key in tags for key in (
                    "aws:ec2:fleet-id", "aws:ec2spot:fleet-request-id"))
                stoppable = (stoppable and request.get("Type") == "persistent"
                             and request.get("State") == "active"
                             and not request.get("LaunchGroup")
                             and not request.get("AvailabilityZoneGroup") and not fleet_member)
                reason = "non_stoppable_spot"
            return {
                "stoppable": stoppable, "skip_reason": None if stoppable else reason,
                "status": state,
                "tags": _service_tags(instances[0].get("Tags")),
            }

        if handler == "ecs-scale-to-zero":
            cluster, service_name = _ecs_service_parts(resource_arn)
            response = self._ecs.describe_services(
                cluster=cluster,
                services=[service_name],
            )
            services = response.get("services", [])
            failures = response.get("failures", [])
            if failures or len(services) != 1:
                raise ValueError("ECS pre-action check did not find exactly one service")
            service = services[0]
            desired_count = service.get("desiredCount")
            status = service.get("status")
            if type(desired_count) is not int or not isinstance(status, str):
                raise ValueError("ECS pre-action check returned invalid service state")
            scaling = True  # Unknown scaling configuration must fail closed.
            if self._autoscaling is not None:
                scaling = bool(self._autoscaling.describe_scalable_targets(
                    ServiceNamespace="ecs", ResourceIds=[f"service/{cluster}/{service_name}"],
                    ScalableDimension="ecs:service:DesiredCount",
                ).get("ScalableTargets", []))
            return {
                "stoppable": not scaling,
                "skip_reason": "autoscaling_configured_or_unknown" if scaling else None,
                "running_count": service.get("runningCount"),
                "pending_count": service.get("pendingCount"),
                "status": status.lower(),
                "desired_count": desired_count,
                "restore_desired_count": desired_count,
                "tags": self.read_ecs_tags(resource_arn),
            }

        raise ValueError("action handler is not code-defined")

    def stop(
        self,
        handler: str,
        resource_arn: str,
        pre_action_check: Callable[[Mapping[str, Any]], bool] | None = None,
    ) -> dict[str, Any]:
        before = self.inspect(handler, resource_arn)
        if pre_action_check is not None and not pre_action_check(before):
            return {"status": "precondition_failed"}
        if before.get("stoppable") is not True:
            return {"status": "not_actionable"}
        if handler == "ec2-stop":
            if before["status"] == "stopped":
                return {"status": "completed"}
            if before["status"] != "running":
                return {"status": "not_actionable"}
            self._ec2.stop_instances(InstanceIds=[_ec2_instance_id(resource_arn)])
            after = self.inspect(handler, resource_arn)
            if after["status"] == "stopped":
                return {"status": "completed"}
            if after["status"] in {"stopping", "pending"}:
                return {"status": "pending"}
            return {"status": "verification_failed"}

        if handler == "ecs-scale-to-zero":
            desired_count = before["desired_count"]
            if before["status"] != "active":
                return {"status": "not_actionable"}
            if desired_count == 0:
                return {
                    "status": "completed" if _already_stopped(handler, before) else "pending",
                    "restore_desired_count": 0,
                }

            cluster, service_name = _ecs_service_parts(resource_arn)
            self._ecs.update_service(
                cluster=cluster,
                service=service_name,
                desiredCount=0,
            )
            after = self.inspect(handler, resource_arn)
            outcome = "completed" if _already_stopped(handler, after) else "pending"
            return {
                "status": outcome,
                "restore_desired_count": desired_count,
            }

        raise ValueError("action handler is not code-defined")


class ActionRunner:
    def __init__(
        self,
        actions: AWSResourceActions,
        sleep: Callable[[float], None] = time.sleep,
        max_attempts: int = 3,
    ) -> None:
        if max_attempts != 3:
            raise ValueError("the approved action policy is three total attempts")
        self._actions = actions
        self._sleep = sleep
        self._max_attempts = max_attempts

    def run(
        self,
        handler: str,
        resource_arn: str,
        attempts_already_made: int,
        on_attempt: Callable[[int], None],
        pre_action_check: Callable[[Mapping[str, Any]], bool] | None = None,
        on_restore: Callable[[int], None] | None = None,
    ) -> ActionExecution:
        if type(attempts_already_made) is not int or not 0 <= attempts_already_made <= 3:
            raise ValueError("stored action attempt count is invalid")

        attempt = attempts_already_made
        while True:
            try:
                before = self._actions.inspect(handler, resource_arn)
            except Exception as exc:
                error_code = _error_code(exc)
                if not _is_retryable(exc, error_code):
                    return ActionExecution(
                        "failed",
                        attempt,
                        error_code=error_code,
                    )
                if attempt >= self._max_attempts:
                    return ActionExecution(
                        "failed",
                        attempt,
                        error_code=error_code,
                        retryable=True,
                    )
                attempt += 1
                on_attempt(attempt)
                self._sleep(min(2 ** (attempt - 1), 2))
                continue

            if _already_stopped(handler, before):
                return ActionExecution("completed", attempt, _restore_count(before))
            if _is_transitioning(handler, before):
                return ActionExecution("pending", attempt, _restore_count(before))
            if not _can_stop(handler, before):
                return ActionExecution("not_actionable", attempt, error_code=before.get("skip_reason"))
            if attempt >= self._max_attempts:
                return ActionExecution(
                    "failed",
                    attempt,
                    error_code="RetryLimitExceeded",
                )

            if handler == "ecs-scale-to-zero" and on_restore is not None:
                on_restore(before["desired_count"])
            attempt += 1
            on_attempt(attempt)
            try:
                result = self._actions.stop(
                    handler,
                    resource_arn,
                    pre_action_check=pre_action_check,
                )
                status = result.get("status")
                if status in {
                    "completed",
                    "pending",
                    "not_actionable",
                    "precondition_failed",
                }:
                    return ActionExecution(
                        status,
                        attempt,
                        _restore_count(result),
                    )
                if status != "verification_failed":
                    return ActionExecution(
                        "failed",
                        attempt,
                        error_code="InvalidActionResult",
                    )
                error_code = "PostActionVerificationFailed"
            except Exception as exc:
                error_code = _error_code(exc)
                if not _is_retryable(exc, error_code):
                    return ActionExecution(
                        "failed",
                        attempt,
                        error_code=error_code,
                    )
            if attempt >= self._max_attempts:
                return ActionExecution(
                    "failed",
                    attempt,
                    error_code=error_code,
                    retryable=True,
                )
            self._sleep(min(2 ** (attempt - 1), 2))


def _ec2_instance_id(resource_arn: str) -> str:
    arn_parts = resource_arn.split(":", 5)
    if (
        len(arn_parts) != 6
        or arn_parts[2] != "ec2"
        or arn_parts[3] != "ap-south-1"
        or not arn_parts[5].startswith("instance/")
    ):
        raise ValueError("EC2 resource ARN is not a Mumbai instance")
    instance_id = arn_parts[5].removeprefix("instance/")
    if not _INSTANCE_ID_PATTERN.fullmatch(instance_id):
        raise ValueError("EC2 resource ARN does not identify a supported instance")
    return instance_id


def _ecs_service_parts(resource_arn: str) -> tuple[str, str]:
    arn_parts = resource_arn.split(":", 5)
    if (
        len(arn_parts) != 6
        or arn_parts[2] != "ecs"
        or arn_parts[3] != "ap-south-1"
        or not arn_parts[5].startswith("service/")
    ):
        raise ValueError("ECS resource ARN is not a Mumbai service")
    parts = arn_parts[5].removeprefix("service/").split("/")
    if len(parts) != 2 or not all(parts):
        raise ValueError("ECS service ARN must include cluster and service names")
    return parts[0], parts[1]


def _already_stopped(handler: str, state: Mapping[str, Any]) -> bool:
    if handler == "ec2-stop":
        return state.get("status") == "stopped"
    return handler == "ecs-scale-to-zero" and (
        state.get("status") == "active" and state.get("desired_count") == 0
        and state.get("running_count") == 0 and state.get("pending_count") == 0
    )


def _can_stop(handler: str, state: Mapping[str, Any]) -> bool:
    if handler == "ec2-stop":
        return state.get("status") == "running" and state.get("stoppable") is True
    return handler == "ecs-scale-to-zero" and (
        state.get("status") == "active"
        and state.get("stoppable") is True
        and type(state.get("desired_count")) is int
        and state["desired_count"] > 0
    )


def _is_transitioning(handler: str, state: Mapping[str, Any]) -> bool:
    if handler == "ec2-stop":
        return state.get("status") in {"pending", "stopping"}
    return handler == "ecs-scale-to-zero" and (
        state.get("status") == "active" and state.get("desired_count") == 0
    )


def _restore_count(state: Mapping[str, Any]) -> int | None:
    value = state.get("restore_desired_count")
    return value if type(value) is int else None


def _service_tags(value: object) -> dict[str, str] | None:
    if not isinstance(value, list):
        return None
    tags: dict[str, str] = {}
    for tag in value:
        if not isinstance(tag, Mapping):
            return None
        key = tag.get("Key", tag.get("key"))
        tag_value = tag.get("Value", tag.get("value"))
        if not isinstance(key, str) or not isinstance(tag_value, str):
            return None
        tags[key] = tag_value
    return tags


def _error_code(error: Exception) -> str:
    response = getattr(error, "response", None)
    if isinstance(response, Mapping):
        error_details = response.get("Error")
        if isinstance(error_details, Mapping):
            code = error_details.get("Code")
            if isinstance(code, str):
                return code
    return type(error).__name__


def _is_retryable(error: Exception, code: str) -> bool:
    if code in _RETRYABLE_CODES or type(error).__name__ in _RETRYABLE_EXCEPTION_NAMES:
        return True
    return code.startswith("5") and len(code) == 3
