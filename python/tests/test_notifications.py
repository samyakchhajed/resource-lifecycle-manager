import unittest

from src.resource_lifecycle_manager.notifications import SNSNotifier


class FakeSNS:
    def __init__(self):
        self.published = []

    def publish(self, **request):
        self.published.append(request)


class NotificationTests(unittest.TestCase):
    def test_sns_report_contains_deterministic_finding_and_resource_locator(self):
        sns = FakeSNS()
        notifier = SNSNotifier(sns, "arn:aws:sns:ap-south-1:123456789012:topic")

        notifier.send({
            "run_id": "run-1",
            "status": "findings",
            "findings": [{
                "resource_arn": "arn:example:resource",
                "resource_type": "ec2:instance",
                "codes": ["expired"],
            }],
        })

        self.assertEqual(len(sns.published), 1)
        self.assertIn("expired", sns.published[0]["Message"])
        self.assertIn("arn:example:resource", sns.published[0]["Message"])


if __name__ == "__main__":
    unittest.main()
