"""DAST completeness, target identity, privacy and fail-closed regressions."""
import copy
import importlib.util
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch
from zap_fixture import clean_zap, completion

ROOT = Path(__file__).resolve().parents[2]


def module(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / f'.github/scripts/security-{name}.py')
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    return loaded


reports, orchestrator = module('report'), module('zap')
spec = importlib.util.spec_from_file_location('worker', ROOT / '.github/zap/worker.py')
worker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(worker)


class ZapTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / 'raw').mkdir()
        (self.root / 'publish').mkdir()
        self.identity = dict(run_id='123', run_attempt='2', commit_sha='a' * 40)
        self.env = dict(GITHUB_RUN_ID='123', GITHUB_RUN_ATTEMPT='2', GITHUB_SHA='a' * 40)
        self.evidence = completion(**self.identity)

    def publish(self, evidence=None, report=None, code=0, private=False):
        (self.root / 'raw/report.json').write_text(json.dumps(clean_zap() if report is None else report))
        (self.root / 'raw/completion.json').write_text(json.dumps(self.evidence if evidence is None else evidence))
        (self.root / 'raw/exit-code').write_text(str(code))
        with patch.dict(os.environ, self.env):
            reports.publish('zap', self.root, private=private)

    def test_clean_requires_completion_and_never_publishes_private_details(self):
        self.publish(private=True)
        self.assertEqual(sorted(p.name for p in (self.root / 'publish').iterdir()), ['zap-findings.html', 'zap-findings.json', 'zap-findings.md', 'zap.json'])
        data = json.loads((self.root / 'publish/zap.json').read_text())
        self.assertEqual(data['finding_count'], 0)
        self.assertNotIn('api:8080', json.dumps(data))

    def test_incomplete_stale_or_failed_execution_is_rejected(self):
        for key, value in [('run_id', '124'), ('run_attempt', '1'), ('commit_sha', 'b' * 40),
                           ('target', 'http://example.com'), ('cleanup_completed', False),
                           ('seed_completed', False), ('operations', 0), ('passive_remaining', 1),
                           ('active_scans', []), ('active_scans', [{'progress': '99'}])]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.publish({**self.evidence, key: value})
        for key, value in [('started', ''), ('finished', ''), ('error', ['error']), ('warn', ['timeout'])]:
            evidence = copy.deepcopy(self.evidence)
            evidence['plan'][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.publish(evidence)
        with self.assertRaises(ValueError):
            self.publish(code=1)
        for key, value in [('stats.ascan.time', 600000), ('stats.ascan.time', 0), ('openapi.urls.added', 0), ('stats.ascan.urls', 0),
                           ('stats.ascan.stopped', 1), ('stats.auto.job.report.run', 0),
                           ('stats.auto.job.passiveScan-wait.run', 1)]:
            evidence = copy.deepcopy(self.evidence)
            evidence['statistics'][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.publish(evidence)

    def test_wrong_or_missing_target_report_is_not_clean(self):
        for report in ({}, {'@version': '2.17.1', 'site': []}, {'@version': '2.17.1', 'site': [{
                '@name': 'http://other:8080', '@host': 'other', '@port': '8080', '@ssl': 'false', 'alerts': []}]}):
            with self.subTest(report=report), self.assertRaises(ValueError):
                reports.validate('zap', report)
        old = clean_zap()
        old['@version'] = '2.17.0'
        with self.assertRaises(ValueError):
            reports.validate('zap', old)

    def test_count_groups_not_payload_instances(self):
        report = clean_zap()
        alert = {'pluginid': '10020', 'alertRef': '10020-1', 'instances': [
                 {'uri': 'http://api:8080/api/stores/test/products', 'attack': 'PRIVATE'}] * 4}
        report['site'][0]['alerts'] = [alert, copy.deepcopy(alert)]
        self.assertEqual(reports.validate('zap', report), 1)
        alert['instances'][0]['uri'] = 'http://api:8080@other/api/test'
        with self.assertRaises(ValueError):
            reports.validate('zap', report)

    def test_cleanup_daemon_failure_is_not_absence(self):
        with patch.object(orchestrator, 'command', side_effect=RuntimeError('daemon unavailable')):
            with self.assertRaises(RuntimeError):
                orchestrator.cleanup(self.root, 'dast-test')

    def test_cleanup_checks_all_resource_types(self):
        with patch.object(orchestrator, 'command', return_value='') as docker:
            orchestrator.cleanup(self.root, 'dast-test')
        self.assertEqual(docker.call_count, 3)
        for call in docker.call_args_list:
            self.assertIn('label=com.docker.compose.project=dast-test', call.args[0])

    def test_context_does_not_accept_paths_outside_runner_temp(self):
        with patch.dict(os.environ, {'RUNNER_TEMP': '/tmp', 'REPORT_DIR': '/etc'}):
            with self.assertRaises(ValueError):
                orchestrator.context()

    def test_openapi_rejects_external_references_servers_and_missing_operations(self):
        document = {'openapi': '3.0.1', 'paths': {}}
        for method, path, operation_id in worker.CONTRACT['operations']:
            document['paths'].setdefault(path, {})[method.lower()] = {'operationId': operation_id}
        self.assertEqual(worker.validate_openapi(document), worker.EXPECTED)
        for extra in ({'$ref': 'http://outside/schema'}, {'servers': [{'url': 'https://outside'}]},
                      {'paths': {}}, {'paths': {'/admin': {'get': {'operationId': 'admin'}}}}):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                worker.validate_openapi({**document, **extra})

    def test_merged_config_cannot_restore_ports_frontend_or_socket(self):
        config = {'services': {name: {'networks': nets} for name, nets in {
                  'api': ['application', 'scan'], 'postgres': ['application'],
                  'migrate': ['application'], 'zap': ['scan']}.items()},
                  'networks': {name: {'internal': True, 'driver_opts': {
                      'com.docker.network.bridge.gateway_mode_ipv4': 'isolated'}}
                      for name in ('application', 'scan')},
                  'volumes': {'postgres-data': {'name': 'dast-test_postgres-data'}}}
        config['services']['postgres']['volumes'] = [{'type': 'volume', 'source': 'postgres-data'}]
        config['services']['zap']['volumes'] = [{'type': 'bind', 'source': '/tmp/work', 'target': '/zap/wrk'}]
        for service in ('api', 'migrate'):
            config['services'][service]['image'] = 'duskland-local:dast-test'
        config['services']['zap']['image'] = orchestrator.ZAP_IMAGE
        orchestrator.validate_config(config, 'dast-test', '/tmp/work')
        for service, key, value in [('api', 'image', 'other:latest'), ('zap', 'image', 'zap:latest'),
                                    ('api', 'ports', [8080]), ('api', 'networks', ['frontend']),
                                    ('zap', 'network_mode', 'host'), ('zap', 'privileged', True),
                                    ('zap', 'volumes', [{'type': 'bind', 'source': '/repo', 'target': '/zap/wrk'}]),
                                    ('zap', 'volumes', [{'type': 'bind', 'source': '/var/run/docker.sock',
                                                        'target': '/var/run/docker.sock'}])]:
            bad = copy.deepcopy(config)
            bad['services'][service][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                orchestrator.validate_config(bad, 'dast-test', '/tmp/work')

    def test_missing_completion_or_report_cannot_publish(self):
        with patch.dict(os.environ, self.env), self.assertRaises(FileNotFoundError):
            reports.publish('zap', self.root)
        (self.root / 'raw/report.json').write_text(json.dumps(clean_zap()))
        (self.root / 'raw/exit-code').write_text('0')
        with patch.dict(os.environ, self.env), self.assertRaises(FileNotFoundError):
            reports.publish('zap', self.root)
        self.assertEqual(list((self.root / 'publish').iterdir()), [])

    def test_completed_plan_over_ten_minutes_is_accepted_but_plan_deadline_is_not(self):
        self.publish()  # Fixture: plan 700 s, actual active scan 590 s.
        self.assertEqual(json.loads((self.root / 'publish/zap.json').read_text())['scanner_exit_code'], 0)
        for duration in (900, 901, 0, float('nan')):
            with self.subTest(duration=duration), self.assertRaises(ValueError):
                self.publish({**self.evidence, 'plan_elapsed_seconds': duration})

    def test_worker_finished_after_plan_deadline_is_stopped_and_rejected(self):
        progress = {'finished': 'now', 'warn': [], 'error': []}
        with patch.object(worker, 'ROOT', self.root), patch.object(worker, 'control', return_value=progress) as api, \
             patch.object(worker.time, 'monotonic', return_value=901):
            with self.assertRaises(TimeoutError):
                worker.wait_plan('7', 0)
        self.assertEqual(api.call_args.args, ('automation', 'action', 'stopPlan'))
        self.assertEqual(api.call_args.kwargs, {'planId': '7'})

    def test_active_scan_duration_and_state_are_independent_from_plan_time(self):
        worker.validate_active_completion(self.evidence['active_scans'], self.evidence['statistics'])
        for key, value in [('stats.ascan.time', 600000), ('stats.ascan.stopped', 1)]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                worker.validate_active_completion(self.evidence['active_scans'], {**self.evidence['statistics'], key: value})
        with self.assertRaises(ValueError):
            worker.validate_active_completion([{'progress': '100', 'state': 'STOPPED'}], self.evidence['statistics'])

    def test_endpoint_replacement_with_same_count_is_rejected(self):
        document = {'openapi': '3.0.1', 'paths': {}}
        for method, path, operation_id in worker.CONTRACT['operations']:
            document['paths'].setdefault(path, {})[method.lower()] = {'operationId': operation_id}
        old = '/api/stores/{storeId}/products/scroll'
        document['paths']['/api/stores/{storeId}/products/other'] = document['paths'].pop(old)
        with self.assertRaises(ValueError):
            worker.validate_openapi(document)

    def test_cleanup_down_failure_still_attempts_image_and_every_check(self):
        runtime = {'DUSKLAND_IMAGE_TAG_FULL': 'duskland-local:dast-test'}
        (self.root / 'raw/runtime.json').write_text(json.dumps(runtime))
        def docker(args, **kwargs):
            return 'image-id' if args[1:3] == ['image', 'ls'] else ''
        with patch.object(orchestrator, 'compose', side_effect=RuntimeError('down failed')), \
             patch.object(orchestrator, 'command', side_effect=docker) as calls:
            with self.assertRaises(RuntimeError):
                orchestrator.cleanup(self.root, 'dast-test')
        self.assertTrue(any(c.args[0][1:3] == ['image', 'rm'] for c in calls.call_args_list))
        self.assertEqual([c.args[0][1] for c in calls.call_args_list[-3:]], ['container', 'network', 'volume'])
        self.assertTrue((self.root / 'raw/runtime.json').exists())
        self.assertEqual(json.loads((self.root / 'raw/cleanup-status.json').read_text())['failures'], ['compose_down_failed'])

    def test_cleanup_lookup_failure_does_not_skip_other_checks(self):
        with patch.object(orchestrator, 'command', side_effect=[RuntimeError('daemon'), '', '']) as calls:
            with self.assertRaises(RuntimeError):
                orchestrator.cleanup(self.root, 'dast-test')
        self.assertEqual(calls.call_count, 3)

    def test_cold_storage_preflight_fails_before_download_and_retains_measurement(self):
        replies = ['unix:///var/run/docker.sock', '', json.dumps({'DockerRootDir': '/docker', 'ServerVersion': '29.0.0'})]
        with patch.dict(os.environ, {'DOCKER_HOST': ''}), patch.object(orchestrator, 'command', side_effect=replies), \
             patch.object(orchestrator.shutil, 'disk_usage', return_value=SimpleNamespace(free=3 * 1024**3)):
            with self.assertRaises(ValueError):
                orchestrator.preflight(self.root)
        measured = json.loads((self.root / 'raw/preflight.json').read_text())
        self.assertFalse(measured['image_cached'])
        self.assertEqual(measured['required_docker_free_bytes'], 8 * 1024**3)

    def test_warm_preflight_does_not_claim_cold_validation(self):
        row = json.dumps({'Digest': orchestrator.ZAP_IMAGE.split('@')[1]})
        replies = ['unix:///var/run/docker.sock', row, json.dumps({'DockerRootDir': '/docker', 'ServerVersion': '29.0.0'})]
        with patch.dict(os.environ, {'DOCKER_HOST': ''}), patch.object(orchestrator, 'command', side_effect=replies), \
             patch.object(orchestrator.shutil, 'disk_usage', return_value=SimpleNamespace(free=3 * 1024**3)):
            self.assertTrue(orchestrator.preflight(self.root)['image_cached'])

    def test_seed_scroll_does_not_count_as_product_detail(self):
        path = '/api/stores/aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa/products/scroll/'
        response = MagicMock(status=200, url=worker.TARGET + path)
        response.headers = {'Content-Type': 'application/json'}
        response.read.return_value = b'{}'
        response.__enter__.return_value = response
        with patch.object(worker, 'OBSERVED', set()), patch.object(worker.proxy, 'open', return_value=response):
            worker.request('GET', path)
            self.assertEqual(worker.OBSERVED, {('GET', '/api/stores/{storeId}/products/scroll')})

    def test_remote_daemon_cannot_use_local_disk_measurement(self):
        with patch.dict(os.environ, {'DOCKER_HOST': 'ssh://remote'}), \
             patch.object(orchestrator, 'command') as docker:
            with self.assertRaises(ValueError):
                orchestrator.preflight(self.root)
        docker.assert_not_called()

    def test_corrupt_runtime_still_checks_every_resource_and_preserves_state(self):
        (self.root / 'raw/runtime.json').write_text('[]')
        with patch.object(orchestrator, 'command', return_value='') as docker:
            with self.assertRaises(RuntimeError):
                orchestrator.cleanup(self.root, 'dast-test')
        self.assertEqual(docker.call_count, 3)
        self.assertTrue((self.root / 'raw/runtime.json').exists())


if __name__ == '__main__':
    unittest.main()
