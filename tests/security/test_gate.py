"""Policy decisions and end-to-end report -> aggregation -> gate contracts."""
import copy
import importlib.util
import json
import os
import shutil
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from trivy_fixture import clean_report, IMAGE_ID
from zap_fixture import clean_zap, completion

ROOT = Path(__file__).resolve().parents[2]


def module(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / f'.github/scripts/security-{name}.py')
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    return loaded


gate, summary, reports = (module(n) for n in ('gate', 'summary', 'report'))


class GateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.script = self.root / '.github/scripts/security-gate.py'
        self.script.parent.mkdir(parents=True)
        shutil.copyfile(ROOT / '.github/scripts/security-gate.py', self.script)
        shutil.copyfile(ROOT / '.github/security-policy.json', self.script.parents[1] / 'security-policy.json')
        self.identity = dict(run_id='123', run_attempt='2', commit_sha='a' * 40)
        self.policy = json.loads((ROOT / '.github/security-policy.json').read_text())
        self.jobs = {s: {'result': 'success'} for s in (*gate.SCANNERS, 'security-summary')}
        self.report = dict(schema_version=2, **self.identity, coverage='complete', known_findings_total=0,
                           scanners={s: dict(status='completed', job_result='success',
                                             finding_count=0, scanner_exit_code=0) for s in gate.SCANNERS})

    def evaluate(self):
        return gate.evaluate(self.policy, self.report, self.jobs, self.identity)

    def change(self, scanner, count, code, status):
        self.report['scanners'][scanner].update(finding_count=count, scanner_exit_code=code, status=status)
        self.report['known_findings_total'] = sum(e['finding_count'] for e in self.report['scanners'].values())
        self.report['coverage'] = ('complete' if all(e['status'] == 'completed' for e in self.report['scanners'].values())
                                   else 'incomplete')

    def test_decisions(self):
        self.assertEqual(self.evaluate()['decision'], 'pass')
        self.change('sast', 2, 0, 'completed')
        self.change('sca', 4, 0, 'completed')
        result = self.evaluate()
        self.assertEqual(result['decision'], 'warning')
        self.assertEqual(result['scanners']['sca']['reason'], 'monitored_findings')
        self.change('secrets', 1, 2, 'completed')
        self.assertEqual(self.evaluate()['decision'], 'fail')
        self.assertEqual(self.evaluate()['scanners']['secrets']['reason'], 'blocking_findings')

    def test_partial_sast_warning_and_disallowed_partial_failure(self):
        self.change('sast', 0, 3, 'partial')
        self.assertEqual(self.evaluate()['decision'], 'warning')
        self.policy['scanners']['sast']['allow_partial'] = False
        self.assertEqual(self.evaluate()['decision'], 'fail')

    def test_every_scanner_execution_failure_blocks_even_monitor(self):
        for scanner in gate.SCANNERS:
            with self.subTest(scanner=scanner):
                self.change(scanner, 0, 1, 'execution_failed')
                self.assertEqual(self.evaluate()['decision'], 'fail')
                self.change(scanner, 0, 0, 'completed')

    def test_upstream_failure_cancelled_skipped_blocks(self):
        for job in self.jobs:
            for state in ('failure', 'cancelled', 'skipped'):
                with self.subTest(job=job, state=state):
                    self.jobs[job]['result'] = state
                    if job in gate.SCANNERS:
                        self.report['scanners'][job]['job_result'] = state
                    self.assertEqual(self.evaluate()['decision'], 'fail')
            self.jobs[job]['result'] = 'success'
            if job in gate.SCANNERS:
                self.report['scanners'][job]['job_result'] = 'success'

    def test_invalid_policy(self):
        original = copy.deepcopy(self.policy)
        cases = [{}, {**original, 'schema_version': True}, {**original, 'extra': 1}]
        for scanner in gate.SCANNERS:
            for rule in ({'mode': 'unknown', 'allow_partial': False},
                         {'mode': 'monitor', 'allow_partial': 'false'}, {'mode': 'block'}):
                policy = copy.deepcopy(original)
                policy['scanners'][scanner] = rule
                cases.append(policy)
        missing = copy.deepcopy(original)
        del missing['scanners']['sca']
        cases.append(missing)
        for policy in cases:
            with self.subTest(policy=policy):
                self.policy = policy
                with self.assertRaises((ValueError, KeyError, TypeError)):
                    self.evaluate()

    def test_identity_schema_counts_status_and_jobs_must_agree(self):
        original = copy.deepcopy(self.report)
        cases = []
        for key, value in (('run_id', '124'), ('run_attempt', '1'), ('commit_sha', 'b' * 40),
                           ('schema_version', 1), ('schema_version', True), ('coverage', 'incomplete'),
                           ('known_findings_total', 1)):
            cases.append({**original, key: value})
        for key, value in (('status', 'partial'), ('scanner_exit_code', True), ('finding_count', -1),
                           ('finding_count', True), ('job_result', 'failure')):
            changed = copy.deepcopy(original)
            changed['scanners']['sast'][key] = value
            cases.append(changed)
        missing = copy.deepcopy(original)
        del missing['scanners']['sca']
        cases.append(missing)
        for report in cases:
            with self.subTest(report=report):
                self.report = report
                with self.assertRaises((ValueError, KeyError, TypeError)):
                    self.evaluate()

    def cli(self, report=None, download='success', report_content=None):
        inputs = self.root / 'inputs'
        inputs.mkdir(exist_ok=True)
        if report_content != 'missing':
            (inputs / 'security-report.json').write_text(
                report_content if report_content is not None else json.dumps(self.report if report is None else report))
        (inputs / 'security-report.md').write_text('ignored')
        env = {**os.environ, 'GATE_DIR': str(self.root), 'DOWNLOAD_REPORT': download,
               'NEEDS_JSON': json.dumps(self.jobs), 'GITHUB_RUN_ID': '123', 'GITHUB_RUN_ATTEMPT': '2',
               'GITHUB_SHA': 'a' * 40, 'GITHUB_OUTPUT': str(self.root / 'output'),
               'GITHUB_STEP_SUMMARY': str(self.root / 'step-summary')}
        return subprocess.run(['python3', str(self.script)],
                              env=env, text=True, capture_output=True)

    def test_cli_pass_and_artifact(self):
        result = self.cli()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads((self.root / 'publish/security-gate.json').read_text())['decision'], 'pass')
        self.assertEqual((self.root / 'output').read_text(), 'ready=true\n')

    def test_cli_warning_exits_zero(self):
        self.change('sast', 1, 3, 'partial')
        self.assertEqual(self.cli().returncode, 0)

    def test_cli_blocking_findings_publish_before_failure(self):
        self.change('secrets', 1, 2, 'completed')
        self.assertEqual(self.cli().returncode, 1)
        self.assertEqual((self.root / 'output').read_text(), 'ready=true\n')
        self.assertIn('blocking_findings', (self.root / 'publish/security-gate.md').read_text())

    def test_cli_download_failure_publishes_safe_failure(self):
        marker = 'FICTIONAL_SECRET_<script>_::error::'
        result = self.cli(report={'untrusted': marker}, download='failure')
        self.assertEqual(result.returncode, 1)
        published = ''.join(p.read_text() for p in (self.root / 'publish').iterdir())
        self.assertNotIn(marker, published + result.stdout + result.stderr)
        self.assertEqual((self.root / 'output').read_text(), 'ready=true\n')

    def test_missing_corrupt_policy_or_report_fail_closed(self):
        for policy in (self.root / 'missing.json', self.root / 'bad.json'):
            if policy.name == 'bad.json':
                policy.write_text('{')
            with self.assertRaises((OSError, ValueError)):
                gate.load(policy)
        (self.root / 'duplicate.json').write_text('{"mode":1,"mode":2}')
        with self.assertRaises(ValueError):
            gate.load(self.root / 'duplicate.json')

    def test_cli_missing_policy_publishes_failure(self):
        (self.script.parents[1] / 'security-policy.json').unlink()
        self.assertEqual(self.cli().returncode, 1)
        result = json.loads((self.root / 'publish/security-gate.json').read_text())
        self.assertEqual(result['reason'], 'invalid_policy')

    def test_cli_corrupt_policy_publishes_failure(self):
        (self.script.parents[1] / 'security-policy.json').write_text('{')
        self.assertEqual(self.cli().returncode, 1)
        self.assertTrue((self.root / 'publish/security-gate.json').exists())

    def test_cli_missing_report_publishes_failure(self):
        self.assertEqual(self.cli(report_content='missing').returncode, 1)
        self.assertEqual((self.root / 'output').read_text(), 'ready=true\n')

    def test_cli_malformed_report_withholds_contents(self):
        marker = 'FICTIONAL_SECRET_<script>_::error::'
        result = self.cli(report_content=marker)
        self.assertEqual(result.returncode, 1)
        published = ''.join(p.read_text() for p in (self.root / 'publish').iterdir())
        self.assertNotIn(marker, published + result.stdout + result.stderr)

    def test_cli_no_gate_artifact_on_output_failure_is_nonzero(self):
        (self.root / 'publish').write_text('cannot create output directory')
        result = self.cli()
        self.assertEqual(result.returncode, 1)
        self.assertFalse((self.root / 'output').exists())

    def test_cli_upstream_summary_failure_blocks_clean_report(self):
        self.jobs['security-summary']['result'] = 'failure'
        self.assertEqual(self.cli().returncode, 1)
        result = json.loads((self.root / 'publish/security-gate.json').read_text())
        self.assertEqual(result['reason'], 'upstream_job_failed')

    def test_end_to_end_preserves_gitleaks_code_and_identity(self):
        env = {'GITHUB_RUN_ID': '123', 'GITHUB_RUN_ATTEMPT': '2', 'GITHUB_SHA': 'a' * 40}
        with patch.dict(os.environ, env):
            for scanner in gate.SCANNERS:
                directory = self.root / scanner
                (directory / 'raw').mkdir(parents=True)
                (directory / 'publish').mkdir()
                payload, code = ({'version': '1', 'results': [], 'errors': []}, 0)
                if scanner == 'secrets':
                    payload, code = ([{'RuleID': 'fictional', 'File': 'fictional', 'StartLine': 1}], 2)
                elif scanner == 'sca':
                    payload = {'version': 1, 'projects': [{'path': 'fictional.csproj'}]}
                elif scanner == 'trivy':
                    payload = clean_report()
                    (directory / 'raw/image-id').write_text(IMAGE_ID)
                elif scanner == 'zap':
                    payload = clean_zap()
                    (directory / 'raw/completion.json').write_text(json.dumps(completion(**self.identity)))
                (directory / 'raw/report.json').write_text(json.dumps(payload))
                (directory / 'raw/exit-code').write_text(str(code))
                reports.publish(scanner, directory)
                target = self.root / 'aggregated-inputs' / scanner
                target.mkdir(parents=True)
                (directory / f'publish/{scanner}.json').rename(target / f'{scanner}.json')
        self.report, valid = summary.aggregate(self.root / 'aggregated-inputs', self.jobs,
                                               {s: 'success' for s in gate.SCANNERS}, **self.identity)
        self.assertTrue(valid)
        self.assertEqual(self.report['scanners']['secrets']['scanner_exit_code'], 2)
        self.assertEqual(self.evaluate()['decision'], 'fail')

    def test_summary_rejects_stale_scanner_identity(self):
        inputs = self.root / 'sast'
        inputs.mkdir()
        (inputs / 'sast.json').write_text(json.dumps(dict(schema_version=2, **{**self.identity, 'run_attempt': '1'},
                                                        scanner='sast', finding_count=0, scanner_exit_code=0)))
        report, valid = summary.aggregate(self.root, self.jobs, {s: 'success' for s in gate.SCANNERS}, **self.identity)
        self.assertFalse(valid)
        self.assertEqual(report['scanners']['sast']['status'], 'invalid')


if __name__ == '__main__':
    unittest.main()
