import unittest
from dataclasses import replace
from datetime import timedelta
from unittest.mock import Mock

from src.resource_lifecycle_manager.app import Dependencies, run_once
from src.resource_lifecycle_manager.aws import ResourceExplorer, DiscoveryResult
from src.resource_lifecycle_manager.actions import AWSResourceActions, ActionRunner
from src.resource_lifecycle_manager.rules import Resource
from src.resource_lifecycle_manager.notifications import SNSNotifier
from test_app import NOW, FakeExplorer, FakeState, FakeNotifier, EnforcingCatalog, FakeActionRunner
from test_actions import FakeEC2, FakeECS, FakeScaling


class RegionalCatalog(EnforcingCatalog):
    def load_items(self):
        items = super().load_items()
        items[0]['regions'] = ['ap-south-1', 'ap-southeast-1']
        return items


class ExpansionTests(unittest.TestCase):
    def dependencies(self, factory):
        return Dependencies(FakeExplorer(), RegionalCatalog(), FakeState(), lambda _: None,
                            notifier=FakeNotifier(), action_runner=FakeActionRunner(), regional_factory=factory)

    def test_free_networking_is_ignored_and_nat_is_deduplicated(self):
        resources = tuple(Resource('arn:aws:ec2:ap-south-1:123:' + kind + '/sample',
            'ec2:' + kind, 'ap-south-1', 'ec2', {})
            for kind in ['subnet', 'vpc', 'natgateway'])
        explorer = Mock()
        explorer.discover.return_value = DiscoveryResult(resources, True, 1)
        deps = self.dependencies(lambda _: explorer)
        first = run_once(deps, NOW, 'first')
        self.assertEqual(first['regions']['ap-south-1']['checked_count'], 1)
        self.assertEqual(deps.notifier.reports[0]['findings'][0]['codes'], ['chargeable_resource'])
        count = len(deps.notifier.reports)
        run_once(deps, NOW + timedelta(days=1), 'second')
        self.assertEqual(len(deps.notifier.reports), count)

    def test_gateway_endpoints_are_excluded(self):
        explorer = Mock()
        explorer.discover.return_value = DiscoveryResult((Resource(
            'arn:aws:ec2:ap-south-1:123:vpc-endpoint/vpce-test',
            'ec2:vpc-endpoint', 'ap-south-1', 'ec2', {}),), True, 1)
        deps = replace(self.dependencies(lambda _: explorer), endpoint_reader=lambda *_: False)
        result = run_once(deps, NOW, 'gateway')
        self.assertEqual(result['regions']['ap-south-1']['checked_count'], 0)
        result = run_once(replace(deps, endpoint_reader=lambda *_: True), NOW, 'interface')
        self.assertEqual(result['regions']['ap-south-1']['checked_count'], 1)

    def test_singapore_failure_does_not_block_mumbai_enforcement(self):
        def factory(region):
            if region == 'ap-southeast-1':
                raise RuntimeError('missing index')
            return FakeExplorer()
        deps = self.dependencies(factory)
        run_once(deps, NOW, 'first')
        result = run_once(deps, NOW + timedelta(hours=25), 'second')
        self.assertEqual(len(deps.action_runner.calls), 1)
        self.assertEqual(result['errors'][0]['resource_type'], 'ap-southeast-1')

    def test_singapore_never_enforces_and_other_regions_are_rejected(self):
        singapore = Mock()
        singapore.discover.return_value = DiscoveryResult((Resource(
            'arn:aws:ec2:ap-southeast-1:123:instance/i-abc', 'ec2:instance',
            'ap-southeast-1', 'ec2', {}),), True, 1)
        deps = self.dependencies(lambda region: singapore if region == 'ap-southeast-1' else FakeExplorer())
        run_once(deps, NOW, 'first')
        run_once(deps, NOW + timedelta(hours=25), 'second')
        self.assertEqual(len(deps.action_runner.calls), 1)
        self.assertTrue(all('ap-south-1' in arn for _, arn in deps.action_runner.calls))
        items = RegionalCatalog().load_items()
        items[0]['regions'].append('us-west-2')
        bad = Mock()
        bad.load_items.return_value = items
        with self.assertRaises(ValueError):
            run_once(replace(deps, catalog=bad), NOW, 'bad')

    def test_incomplete_mumbai_blocks_actions(self):
        explorer = Mock()
        explorer.discover.return_value = replace(FakeExplorer().discover(), complete=False)
        deps = self.dependencies(lambda _: explorer)
        run_once(deps, NOW, 'first')
        run_once(deps, NOW + timedelta(hours=25), 'second')
        self.assertFalse(deps.action_runner.calls)

    def test_repeat_run_sends_no_duplicate_finding_email(self):
        deps = self.dependencies(lambda _: FakeExplorer())
        run_once(deps, NOW, 'first')
        deps.notifier.reports.clear()
        run_once(deps, NOW, 'second')
        self.assertFalse(any(r.get('inventory') for r in deps.notifier.reports))

    def test_autoscaling_lookup_failure_cannot_mutate(self):
        scaling = Mock()
        scaling.describe_scalable_targets.side_effect = RuntimeError('unavailable')
        ecs = FakeECS()
        runner = ActionRunner(AWSResourceActions(FakeEC2(), ecs, scaling))
        result = runner.run('ecs-scale-to-zero', 'arn:aws:ecs:ap-south-1:123:service/c/s', 0, lambda _: None)
        self.assertEqual(result.status, 'failed')
        self.assertFalse(ecs.update_calls)

    def test_unknown_ec2_root_device_is_not_stopped(self):
        ec2 = FakeEC2()
        ec2.describe_instances = Mock(return_value={'Reservations': [{'Instances': [
            {'State': {'Name': 'running'}, 'Tags': []}]}]})
        runner = ActionRunner(AWSResourceActions(ec2, FakeECS()))
        result = runner.run('ec2-stop', 'arn:aws:ec2:ap-south-1:123:instance/i-abc', 0, lambda _: None)
        self.assertEqual(result.status, 'not_actionable')
        self.assertFalse(ec2.stop_calls)

    def test_list_resources_paginates_with_regional_filter(self):
        client = Mock()
        client.list_resources.side_effect = [dict(Resources=[], NextToken='next'), dict(Resources=[])]
        result = ResourceExplorer(client, None, 'ap-southeast-1').discover()
        self.assertTrue(result.complete)
        self.assertEqual(result.pages, 2)
        request = client.list_resources.call_args_list[0].kwargs
        self.assertNotIn('ViewArn', request)
        self.assertEqual(request['Filters']['FilterString'], 'region:ap-southeast-1')
        self.assertLess(request['MaxResults'], 1000)

    def test_ecs_draining_stays_pending_then_reconciles(self):
        ecs = FakeECS(3)
        original = ecs.describe_services
        def describe(**kwargs):
            response = original(**kwargs)
            response['services'][0]['runningCount'] = 3
            return response
        ecs.describe_services = describe
        runner = ActionRunner(AWSResourceActions(FakeEC2(), ecs, FakeScaling()))
        arn = 'arn:aws:ecs:ap-south-1:123:service/cluster/service'
        saved = []
        first = runner.run('ecs-scale-to-zero', arn, 0, lambda _: None, on_restore=saved.append)
        self.assertEqual(first.status, 'pending')
        self.assertEqual(saved, [3])
        second = runner.run('ecs-scale-to-zero', arn, 1, lambda _: None)
        self.assertEqual(second.status, 'pending')
        self.assertEqual(len(ecs.update_calls), 1)
        ecs.describe_services = original
        self.assertEqual(runner.run('ecs-scale-to-zero', arn, 1, lambda _: None).status, 'completed')

    def test_autoscaled_service_is_never_mutated(self):
        scaling = Mock()
        scaling.describe_scalable_targets.return_value = {'ScalableTargets': [{}]}
        ecs = FakeECS()
        runner = ActionRunner(AWSResourceActions(FakeEC2(), ecs, scaling))
        result = runner.run('ecs-scale-to-zero', 'arn:aws:ecs:ap-south-1:123:service/c/s', 0, lambda _: None)
        self.assertEqual(result.status, 'not_actionable')
        self.assertFalse(ecs.update_calls)

    def test_one_time_spot_is_report_only_persistent_spot_stops(self):
        ec2 = FakeEC2()
        original = ec2.describe_instances
        def describe(**kwargs):
            result = original(**kwargs)
            result['Reservations'][0]['Instances'][0].update(InstanceLifecycle='spot', SpotInstanceRequestId='sir-123')
            return result
        ec2.describe_instances = describe
        ec2.describe_spot_instance_requests = Mock(return_value={'SpotInstanceRequests': [{'Type': 'one-time'}]})
        runner = ActionRunner(AWSResourceActions(ec2, FakeECS()))
        arn = 'arn:aws:ec2:ap-south-1:123:instance/i-abc'
        self.assertEqual(runner.run('ec2-stop', arn, 0, lambda _: None).status, 'not_actionable')
        self.assertFalse(ec2.stop_calls)
        ec2.describe_spot_instance_requests.return_value = {'SpotInstanceRequests': [{'Type': 'persistent', 'State': 'active'}]}
        self.assertEqual(runner.run('ec2-stop', arn, 0, lambda _: None).status, 'completed')

    def test_notification_chunks_preserve_unicode(self):
        client = Mock()
        report = {'status': 'review', 'errors': [{'resource_type': 'run',
                  'error_code': 'a' * 239950 + '\U0001f680' * 100}]}
        SNSNotifier(client, 'topic').send(report)
        messages = [c.kwargs['Message'] for c in client.publish.call_args_list]
        self.assertGreater(len(messages), 1)
        self.assertTrue(all(len(m.encode('utf-8')) <= 240000 for m in messages))
        self.assertEqual(''.join(messages).count('\U0001f680'), 100)
