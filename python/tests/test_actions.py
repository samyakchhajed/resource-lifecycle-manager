import unittest

from src.resource_lifecycle_manager.actions import (
    ActionRunner,
    AWSResourceActions,
)


class APIError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


class FakeEC2:
    def __init__(self, initial_state="running"):
        self.state = initial_state
        self.stop_calls = []

    def describe_instances(self, **request):
        del request
        return {
            "Reservations": [{
                "Instances": [{"State": {"Name": self.state}, "RootDeviceType": "ebs", "Tags": []}],
            }],
        }

    def stop_instances(self, **request):
        self.stop_calls.append(request)
        self.state = "stopped"


class FakeScaling:
    def describe_scalable_targets(self, **request):
        return {"ScalableTargets": []}


class FakeECS:
    def __init__(self, desired_count=2):
        self.desired_count = desired_count
        self.update_calls = []

    def describe_services(self, **request):
        del request
        return {
            "services": [{
                "status": "ACTIVE",
                "desiredCount": self.desired_count,
                "runningCount": self.desired_count, "pendingCount": 0,
            }],
            "failures": [],
        }

    def list_tags_for_resource(self, **request):
        del request
        return {"tags": []}

    def update_service(self, **request):
        self.update_calls.append(request)
        self.desired_count = request["desiredCount"]


class FakeRetryableActions:
    def __init__(self, failures):
        self.failures = failures
        self.stop_calls = 0

    def inspect(self, handler, resource_arn):
        del handler, resource_arn
        return {"status": "running", "stoppable": True}

    def stop(self, handler, resource_arn, pre_action_check=None):
        del handler, resource_arn, pre_action_check
        self.stop_calls += 1
        if self.failures:
            raise APIError(self.failures.pop(0))
        return {"status": "completed"}


def no_sleep(delay):
    del delay


def ignore_attempt(attempt):
    del attempt


class ActionTests(unittest.TestCase):
    def test_ec2_stop_performs_precheck_action_and_postcheck(self):
        ec2 = FakeEC2()
        actions = AWSResourceActions(ec2, FakeECS())
        runner = ActionRunner(actions, sleep=no_sleep)
        attempts = []

        result = runner.run(
            "ec2-stop",
            "arn:aws:ec2:ap-south-1:123456789012:instance/i-abc123",
            0,
            attempts.append,
        )

        self.assertEqual(result.status, "completed")
        self.assertEqual(result.attempts, 1)
        self.assertEqual(ec2.stop_calls, [{"InstanceIds": ["i-abc123"]}])
        self.assertEqual(attempts, [1])

    def test_ec2_transition_is_pending_and_reconciles_without_second_stop(self):
        ec2 = FakeEC2(initial_state="stopping")
        actions = AWSResourceActions(ec2, FakeECS())
        runner = ActionRunner(actions, sleep=no_sleep)

        first = runner.run(
            "ec2-stop",
            "arn:aws:ec2:ap-south-1:123456789012:instance/i-abc123",
            1,
            ignore_attempt,
        )
        self.assertEqual(first.status, "pending")
        self.assertEqual(ec2.stop_calls, [])

        ec2.state = "stopped"
        second = runner.run(
            "ec2-stop",
            "arn:aws:ec2:ap-south-1:123456789012:instance/i-abc123",
            3,
            ignore_attempt,
        )
        self.assertEqual(second.status, "completed")
        self.assertEqual(ec2.stop_calls, [])

    def test_ecs_scale_to_zero_records_previous_desired_count(self):
        ecs = FakeECS(desired_count=4)
        actions = AWSResourceActions(FakeEC2(), ecs, FakeScaling())
        runner = ActionRunner(actions, sleep=no_sleep)

        result = runner.run(
            "ecs-scale-to-zero",
            "arn:aws:ecs:ap-south-1:123456789012:service/my-cluster/my-service",
            0,
            ignore_attempt,
        )

        self.assertEqual(result.status, "completed")
        self.assertEqual(result.restore_desired_count, 4)
        self.assertEqual(ecs.desired_count, 0)
        self.assertEqual(
            ecs.update_calls,
            [{
                "cluster": "my-cluster",
                "service": "my-service",
                "desiredCount": 0,
            }],
        )

    def test_live_rule_failure_prevents_stop_call(self):
        ec2 = FakeEC2()
        actions = AWSResourceActions(ec2, FakeECS())
        runner = ActionRunner(actions, sleep=no_sleep)

        result = runner.run(
            "ec2-stop",
            "arn:aws:ec2:ap-south-1:123456789012:instance/i-abc123",
            0,
            ignore_attempt,
            pre_action_check=lambda state: "status" not in state,
        )

        self.assertEqual(result.status, "precondition_failed")
        self.assertEqual(ec2.stop_calls, [])

    def test_retryable_errors_get_three_total_attempts(self):
        actions = FakeRetryableActions([
            "ThrottlingException",
            "RequestTimeout",
        ])
        runner = ActionRunner(actions, sleep=no_sleep)
        attempts = []

        result = runner.run(
            "ec2-stop",
            "arn:aws:ec2:ap-south-1:123456789012:instance/i-abc123",
            0,
            attempts.append,
        )

        self.assertEqual(result.status, "completed")
        self.assertEqual(result.attempts, 3)
        self.assertEqual(actions.stop_calls, 3)
        self.assertEqual(attempts, [1, 2, 3])

    def test_retry_limit_returns_failure_after_three_attempts(self):
        actions = FakeRetryableActions([
            "ThrottlingException",
            "RequestTimeout",
            "InternalError",
        ])
        runner = ActionRunner(actions, sleep=no_sleep)

        result = runner.run(
            "ec2-stop",
            "arn:aws:ec2:ap-south-1:123456789012:instance/i-abc123",
            0,
            ignore_attempt,
        )

        self.assertEqual(result.status, "failed")
        self.assertTrue(result.retryable)
        self.assertEqual(result.attempts, 3)
        self.assertEqual(actions.stop_calls, 3)

    def test_non_retryable_error_is_not_retried(self):
        actions = FakeRetryableActions(["AccessDenied"])
        runner = ActionRunner(actions, sleep=no_sleep)

        result = runner.run(
            "ec2-stop",
            "arn:aws:ec2:ap-south-1:123456789012:instance/i-abc123",
            0,
            ignore_attempt,
        )

        self.assertEqual(result.status, "failed")
        self.assertEqual(result.attempts, 1)
        self.assertEqual(result.error_code, "AccessDenied")
        self.assertEqual(actions.stop_calls, 1)

    def test_invalid_resource_arn_is_rejected_before_action(self):
        ec2 = FakeEC2()
        actions = AWSResourceActions(ec2, FakeECS())
        runner = ActionRunner(actions, sleep=no_sleep)

        result = runner.run(
            "ec2-stop",
            "arn:aws:ec2:ap-south-1:123456789012:volume/vol-abc123",
            0,
            ignore_attempt,
        )

        self.assertEqual(result.status, "failed")
        self.assertEqual(ec2.stop_calls, [])


if __name__ == "__main__":
    unittest.main()
