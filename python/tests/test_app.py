import unittest
from datetime import UTC, datetime, timedelta

from src.resource_lifecycle_manager.actions import ActionExecution
from src.resource_lifecycle_manager.app import Dependencies, run_once
from src.resource_lifecycle_manager.aws import DiscoveryResult
from src.resource_lifecycle_manager.rules import Resource

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
ARN = "arn:aws:ec2:ap-south-1:123456789012:instance/i-example"


class FakeExplorer:
    def discover(self):
        return DiscoveryResult((
            Resource(ARN, "ec2:instance", "ap-south-1", "ec2", {}),
            Resource("arn:aws:iam::123456789012:role/example", "iam:role", "", "iam", {}),
            Resource("arn:aws:s3:::example", "s3:bucket", "ap-south-1", "s3", {}),
        ), complete=True, pages=1)


class FakeCatalog:
    def load_items(self):
        return [
            {
                "config_key": "GLOBAL",
                "mode": "ENFORCE",
                "grace_period_hours": 24,
                "max_actions_per_run": 3,
                "protected_resource_arns": ["arn:protected:manager"],
            },
            {"config_key": "TYPE#ec2:instance", "enabled": True},
        ]


class EnforcingCatalog(FakeCatalog):
    def load_items(self):
        items = super().load_items()
        items[1].update({
            "action_handler": "ec2-stop",
            "actions_enabled": True,
        })
        return items


class InvalidProtectionCatalog(FakeCatalog):
    def load_items(self):
        items = super().load_items()
        items[0]["protected_resource_arns"] = [123]
        return items


class FakeState:
    def __init__(self):
        self.items = {}

    def get(self, resource_arn):
        return self.items.get(resource_arn)

    def put(self, resource_arn, state):
        item = self.items.setdefault(resource_arn, {})
        item.update(state)


class FakeNotifier:
    def __init__(self, fail=False):
        self.reports = []
        self.fail = fail

    def send(self, report):
        if self.fail:
            raise RuntimeError("notification failed")
        self.reports.append(dict(report))


class FakeActionRunner:
    def __init__(self):
        self.calls = []

    def run(
        self,
        handler,
        resource_arn,
        attempts_already_made,
        on_attempt,
        pre_action_check=None,
    ):
        self.calls.append((handler, resource_arn))
        if pre_action_check is not None and not pre_action_check({"tags": {}}):
            return ActionExecution("precondition_failed", attempts_already_made)
        on_attempt(attempts_already_made + 1)
        return ActionExecution("completed", attempts_already_made + 1)


def discard_log(record):
    del record


class ApplicationTests(unittest.TestCase):
    def test_ignores_unsupported_types_and_never_logs_resource_arns(self) -> None:
        records = []
        dependencies = Dependencies(
            explorer=FakeExplorer(),
            catalog=FakeCatalog(),
            state=FakeState(),
            log=records.append,
        )

        result = run_once(dependencies, now=NOW, run_id="run-one")

        self.assertEqual(result["checked_count"], 1)
        self.assertEqual(result["disabled_count"], 0)
        self.assertEqual(result["disabled_type_counts"], {})
        self.assertEqual(result["findings_count"], 1)
        self.assertFalse(result["actions_enabled"])
        self.assertEqual(result["mode"], "ENFORCE")
        self.assertTrue(all(ARN not in str(record) for record in records))
        self.assertEqual(records[-1]["event"], "run finished")

    def test_first_detection_does_not_count_as_grace_elapsed(self) -> None:
        state = FakeState()
        records = []
        dependencies = Dependencies(
            FakeExplorer(),
            FakeCatalog(),
            state,
            records.append,
            notifier=FakeNotifier(),
        )

        run_once(dependencies, now=NOW, run_id="run-one")
        first_finding = next(record for record in records if record["event"] == "finding")
        self.assertFalse(first_finding["grace_elapsed"])

        records.clear()
        run_once(dependencies, now=NOW + timedelta(hours=25), run_id="run-two")
        second_finding = next(record for record in records if record["event"] == "finding")
        self.assertTrue(second_finding["grace_elapsed"])

    def test_invalid_protection_configuration_still_reports_without_actions(self) -> None:
        state = FakeState()
        dependencies = Dependencies(
            FakeExplorer(),
            InvalidProtectionCatalog(),
            state,
            discard_log,
        )

        result = run_once(dependencies, now=NOW, run_id="run-one")

        self.assertFalse(result["protection_config_valid"])
        self.assertEqual(result["protection_config_skip_count"], 1)
        self.assertEqual(len(state.items), 1)
        self.assertFalse(result["actions_enabled"])

    def test_action_waits_for_warning_and_full_grace_period(self) -> None:
        state = FakeState()
        notifier = FakeNotifier()
        action_runner = FakeActionRunner()
        dependencies = Dependencies(
            FakeExplorer(),
            EnforcingCatalog(),
            state,
            discard_log,
            notifier=notifier,
            action_runner=action_runner,
        )

        first = run_once(dependencies, now=NOW, run_id="first")
        self.assertEqual(first["actions_attempted"], 0)
        self.assertEqual(len(notifier.reports), 1)
        self.assertEqual(action_runner.calls, [])

        second = run_once(
            dependencies,
            now=NOW + timedelta(hours=25),
            run_id="second",
        )
        self.assertEqual(second["actions_attempted"], 1)
        self.assertEqual(len(action_runner.calls), 1)
        self.assertEqual(state.items[ARN]["pending_action"]["status"], "completed")
        self.assertEqual(notifier.reports[-1]["status"], "action results")

    def test_reads_ecs_service_tags_when_resource_explorer_omits_them(self) -> None:
        ecs_arn = "arn:aws:ecs:ap-south-1:123456789012:service/test-cluster/test-service"
        records = []
        tag_reads = []

        class ECSExplorer:
            def discover(self):
                return DiscoveryResult((
                    Resource(ecs_arn, "ecs:service", "ap-south-1", "ecs", None),
                ), complete=True, pages=1)

        class ECSCatalog(FakeCatalog):
            def load_items(self):
                items = [{
                    "config_key": "GLOBAL",
                    "mode": "ENFORCE",
                    "grace_period_hours": 24,
                    "max_actions_per_run": 3,
                    "protected_resource_arns": ["arn:protected:manager"],
                }]
                items.append({
                    "config_key": "TYPE#ecs:service",
                    "enabled": True,
                    "action_handler": "ecs-scale-to-zero",
                    "actions_enabled": True,
                })
                return items

        def read_ecs_tags(resource_arn):
            tag_reads.append(resource_arn)
            return {"expiry": "2026-12-01"}

        dependencies = Dependencies(
            explorer=ECSExplorer(),
            catalog=ECSCatalog(),
            state=FakeState(),
            log=records.append,
            notifier=FakeNotifier(),
            ecs_tag_reader=read_ecs_tags,
        )

        result = run_once(dependencies, now=NOW, run_id="ecs-tag-fallback")

        findings = [record for record in records if record["event"] == "finding"]
        self.assertEqual(tag_reads, [ecs_arn])
        self.assertEqual([finding["finding"] for finding in findings], ["expired"])
        self.assertEqual(result["findings_count"], 1)
        self.assertEqual(result["actions_attempted"], 0)

    def test_notification_failure_prevents_enforcement(self) -> None:
        action_runner = FakeActionRunner()
        dependencies = Dependencies(
            FakeExplorer(),
            EnforcingCatalog(),
            FakeState(),
            discard_log,
            notifier=FakeNotifier(fail=True),
            action_runner=action_runner,
        )

        with self.assertRaisesRegex(RuntimeError, "notification failed"):
            run_once(dependencies, now=NOW, run_id="first")
        self.assertEqual(action_runner.calls, [])

    def test_live_protection_tag_prevents_stop_after_grace(self) -> None:
        class ProtectedAtActionTimeRunner(FakeActionRunner):
            def run(
                self,
                handler,
                resource_arn,
                attempts_already_made,
                on_attempt,
                pre_action_check=None,
            ):
                self.calls.append((handler, resource_arn))
                manager_tags = {
                    "project": "resource-lifecycle-manager",
                    "expiry": "2026-12-01",
                }
                if pre_action_check is not None and not pre_action_check({
                    "tags": manager_tags,
                }):
                    return ActionExecution("precondition_failed", attempts_already_made)
                on_attempt(attempts_already_made + 1)
                return ActionExecution("completed", attempts_already_made + 1)

        runner = ProtectedAtActionTimeRunner()
        dependencies = Dependencies(
            FakeExplorer(),
            EnforcingCatalog(),
            FakeState(),
            discard_log,
            notifier=FakeNotifier(),
            action_runner=runner,
        )
        run_once(dependencies, now=NOW, run_id="first")
        result = run_once(
            dependencies,
            now=NOW + timedelta(hours=25),
            run_id="second",
        )

        self.assertEqual(len(runner.calls), 1)
        self.assertFalse(result["actions_enabled"])

    def test_run_failure_is_reported_without_leaking_failure_details(self) -> None:
        class BrokenExplorer:
            def discover(self):
                raise RuntimeError("failure details must not leak")

        notifier = FakeNotifier()
        dependencies = Dependencies(
            BrokenExplorer(),
            FakeCatalog(),
            FakeState(),
            discard_log,
            notifier=notifier,
        )

        with self.assertRaisesRegex(RuntimeError, "failure details"):
            run_once(dependencies, now=NOW, run_id="failed-run")

        self.assertEqual(notifier.reports[0]["errors"][0]["error_code"], "RuntimeError")
        self.assertNotIn(
            "failure details",
            str(notifier.reports[0]),
        )

    def test_action_limit_overflow_performs_no_stops(self) -> None:
        class TwoResourceExplorer(FakeExplorer):
            def discover(self):
                result = super().discover()
                return DiscoveryResult(
                    result.resources + (
                        Resource(
                            ARN.replace("i-example", "i-second"),
                            "ec2:instance",
                            "ap-south-1",
                            "ec2",
                            {},
                        ),
                    ),
                    complete=True,
                    pages=1,
                )

        class OneActionLimitCatalog(EnforcingCatalog):
            def load_items(self):
                items = super().load_items()
                items[0]["max_actions_per_run"] = 1
                return items

        state = FakeState()
        notifier = FakeNotifier()
        action_runner = FakeActionRunner()
        dependencies = Dependencies(
            TwoResourceExplorer(),
            OneActionLimitCatalog(),
            state,
            discard_log,
            notifier=notifier,
            action_runner=action_runner,
        )
        run_once(dependencies, now=NOW, run_id="first")
        run_once(
            dependencies,
            now=NOW + timedelta(hours=25),
            run_id="second",
        )
        self.assertEqual(action_runner.calls, [])
        self.assertEqual(notifier.reports[-1]["status"], "action limit exceeded")

    def test_incomplete_inventory_blocks_actions_after_grace(self) -> None:
        class IncompleteExplorer(FakeExplorer):
            def discover(self):
                result = super().discover()
                return DiscoveryResult(result.resources, complete=False, pages=1)

        state = FakeState()
        notifier = FakeNotifier()
        action_runner = FakeActionRunner()
        dependencies = Dependencies(
            IncompleteExplorer(),
            EnforcingCatalog(),
            state,
            discard_log,
            notifier=notifier,
            action_runner=action_runner,
        )
        run_once(dependencies, now=NOW, run_id="first")
        run_once(
            dependencies,
            now=NOW + timedelta(hours=25),
            run_id="second",
        )

        self.assertEqual(action_runner.calls, [])
        self.assertEqual(notifier.reports[-1]["status"], "actions blocked")


if __name__ == "__main__":
    unittest.main()
