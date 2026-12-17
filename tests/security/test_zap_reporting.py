"""Privacy, access, capacity and retention regressions for SEC-08.1."""
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zap_fixture import clean_zap

ROOT = Path(__file__).resolve().parents[2]
def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / f'.github/scripts/security-{name}.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
archive, reports = load('zap-archive'), load('report')
IDENTITY = {'run_id': '123', 'run_attempt': '1', 'commit_sha': 'a' * 40}

class ReportingTests(unittest.TestCase):
    def test_public_allowlist(self):
        report = clean_zap()
        report['site'][0]['alerts'] = [dict(pluginid='10020', alertRef='SECRET',
            riskcode='2', confidence='3', name='SECRET', evidence='SECRET',
            instances=[{'uri': 'http://api:8080/api/SECRET', 'response': 'SECRET'}])]
        safe = reports.zap_details(report)
        self.assertNotIn('SECRET', json.dumps(safe))
        self.assertEqual(safe['alerts'], [dict(rule_id='10020', risk=2, confidence=3, instance_count=1)])
        report['site'][0]['alerts'][0]['riskcode'] = 'SECRET'
        with self.assertRaises(ValueError):
            reports.zap_details(report)

    def test_unknown_rule_withheld(self):
        report = clean_zap()
        report['site'][0]['alerts'] = [dict(pluginid='999999', alertRef='SECRET',
            riskcode='0', confidence='1', instances=[{'uri': 'http://api:8080/api/x'}])]
        safe = reports.zap_details(report)
        self.assertEqual(safe['withheld_groups'], 1)
        self.assertEqual(safe['alerts'], [])

    def test_private_permissions_html_and_expiry(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            raw = base / 'raw'; (raw / 'zap').mkdir(parents=True)
            (raw / 'zap/report.json').write_text('{"payload":"<script>SECRET</script>"}')
            (raw / 'runtime.json').write_text('CREDENTIAL')
            root = base / 'archive'
            archive.archive(raw, IDENTITY, root)
            entry = next(p for p in root.iterdir() if p.is_dir())
            self.assertEqual(entry.stat().st_mode & 0o777, 0o700)
            self.assertEqual(set(p.name for p in entry.iterdir()), {'report.json', 'report.html', 'identity.json'})
            self.assertTrue(all(p.stat().st_mode & 0o777 == 0o600 for p in entry.iterdir()))
            self.assertNotIn('<script>', (entry / 'report.html').read_text())
            os.utime(entry, (0, 0))
            archive.archive(raw, {**IDENTITY, 'run_attempt': '2'}, root)
            self.assertFalse(entry.exists())

    def test_capacity_and_symlink_fail_closed(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary); raw = base / 'raw'
            (raw / 'zap').mkdir(parents=True)
            (raw / 'zap/report.json').write_text('{}')
            root = base / 'archive'
            with patch.object(archive, 'MAX_BYTES', 1):
                with self.assertRaises(ValueError):
                    archive.archive(raw, IDENTITY, root)
            link = base / 'link'; link.symlink_to(root)
            with self.assertRaises(ValueError):
                archive.archive(raw, IDENTITY, link)
            with patch.dict(os.environ, {'RUNNER_TEMP': str(base)}):
                with self.assertRaises(ValueError):
                    archive.archive(raw, IDENTITY, root)

    def test_orchestrator_model_failure_still_cleans(self):
        orchestrator = load('zap')
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            (directory / 'raw').mkdir()
            with patch.object(orchestrator, 'context', return_value=(directory, 'dast-test')), \
                 patch.dict(os.environ, {'GITHUB_RUN_ID': '123', 'GITHUB_RUN_ATTEMPT': '1', 'GITHUB_SHA': 'a' * 40}), \
                 patch.object(orchestrator, 'command', return_value='29.1.3'), \
                 patch.object(orchestrator, 'compose', side_effect=RuntimeError('SECRET')), \
                 patch.object(orchestrator, 'cleanup') as cleanup:
                self.assertEqual(orchestrator.scan(), 1)
                cleanup.assert_called_once_with(directory, 'dast-test')
                self.assertEqual((directory / 'raw/exit-code').read_text(), '1')

    def test_archive_failure_still_attempts_resource_cleanup(self):
        orchestrator = load('zap')
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            (directory / 'raw').mkdir()
            def failed_compose(*args, **kwargs):
                (directory / 'raw/zap/report.json').write_text('INVALID')
                raise RuntimeError('SECRET')
            with patch.object(orchestrator, 'context', return_value=(directory, 'dast-test')), \
                 patch.dict(os.environ, {'GITHUB_RUN_ID': '123', 'GITHUB_RUN_ATTEMPT': '1',
                     'GITHUB_SHA': 'a' * 40, 'DAST_PRIVATE_REPORT_ROOT': str(directory / 'archive')}), \
                 patch.object(orchestrator, 'command', return_value='29.1.3'), \
                 patch.object(orchestrator, 'compose', side_effect=failed_compose), \
                 patch.object(orchestrator, 'cleanup') as cleanup:
                self.assertEqual(orchestrator.scan(), 1)
                cleanup.assert_called_once_with(directory, 'dast-test')
                self.assertEqual((directory / 'raw/exit-code').read_text(), '1')
