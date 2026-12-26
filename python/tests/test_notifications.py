import unittest

from src.resource_lifecycle_manager.notifications import SNSNotifier, _render_report


class FakeSNS:
    def __init__(self):
        self.published = []

    def publish(self, **request):
        self.published.append(request)


class NotificationTests(unittest.TestCase):
    def test_sns_report_contains_finding_without_full_resource_locator(self):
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
        self.assertNotIn("arn:", sns.published[0]["Message"])

    def test_inventory_counts_do_not_list_healthy_resource_identifiers(self):
        body = _render_report({"region": "ap-south-1", "summary": {
            "mode": "AUDIT_ONLY", "complete": True, "discovered_count": 2},
            "inventory": [
                {"service": "s3", "resource_arn": "arn:aws:s3:::private-bucket", "codes": []},
                {"service": "s3", "resource_arn": "arn:aws:s3:::other-bucket", "codes": []},
            ]})
        self.assertIn("Mumbai", body)
        self.assertIn("AUDIT ONLY", body)
        self.assertIn("Actions attempted: 0", body)
        self.assertIn("- s3: 2", body)
        self.assertNotIn("private-bucket", body)
        self.assertNotIn("other-bucket", body)

    def test_attention_shows_short_id_once_with_readable_issue_and_age(self):
        arn = "arn:aws:ec2:ap-south-1:123456789012:instance/i-example"
        item = {"resource_arn": arn, "resource_type": "ec2:instance", "service": "ec2",
                "codes": ["missing_expiry"], "expiry": "missing", "age_days": 4}
        body = _render_report({"inventory": [item], "findings": [item]})
        self.assertEqual(body.count("i-example"), 1)
        self.assertIn("expiry missing", body)
        self.assertIn("seen for 4 days (estimated)", body)
        self.assertNotIn("123456789012", body)
        self.assertNotIn("arn:", body)

    def test_unknown_tags_are_summarized_and_not_claimed_checked(self):
        body = _render_report({"inventory": [{"service": "ecs", "resource_arn": "private",
                                                "codes": ["tag_visibility_unknown"]}]})
        self.assertIn("Expiry not evaluated: tags unavailable for all 1 reported resource", body)
        self.assertNotIn("private", body)

    def test_redacts_accounts_and_arns_in_all_free_text(self):
        secret = "arn:aws:s3:ap-south-1:123456789012:bucket/private"
        body = _render_report({"status": secret, "region": secret,
            "errors": [{"resource_type": secret, "error_code": "user 123456789012"}],
            "actions": [{"resource_arn": secret, "status": secret}],
            "costs": {"date": "2026-12-22", "sections": [{"region": secret, "total": "1",
                "services": [{"service": secret, "amount": "1"}]}]}})
        self.assertNotIn("arn:", body)
        self.assertNotIn("123456789012", body)
        sns = FakeSNS()
        SNSNotifier(sns, "topic").send({"status": secret, "region": secret})
        self.assertNotIn("arn:", sns.published[0]["Subject"])
        self.assertNotIn("123456789012", sns.published[0]["Subject"])

    def test_incomplete_inventory_and_action_failures_are_visible(self):
        body = _render_report({"summary": {"mode": "ENFORCE", "complete": False},
            "actions": [{"resource_arn": "arn:aws:ecs:ap-south-1:123456789012:service/c/s",
                "status": "not_actionable", "error_code": "autoscaling_configured_or_unknown"}],
            "errors": [{"resource_type": "ap-southeast-1", "error_code": "AccessDenied"}]})
        self.assertIn("INCOMPLETE - actions blocked", body)
        self.assertIn("not actionable", body)
        self.assertIn("autoscaling_configured_or_unknown", body)
        self.assertIn("Singapore: AccessDenied", body)


if __name__ == "__main__":
    unittest.main()
