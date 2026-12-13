"""Trivy trust, completeness, freshness and gate integration regressions."""
import copy
import fcntl
import time
import hashlib
import io
import tarfile
from datetime import datetime, timedelta, timezone
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from trivy_fixture import clean_report, IMAGE_ID

ROOT = Path(__file__).resolve().parents[2]


def module(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / f'.github/scripts/security-{name}.py')
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    return loaded


reports, db, gate, summary = (module(n) for n in ('report', 'trivy-db', 'gate', 'summary'))


class TrivyTests(unittest.TestCase):
    def test_clean_and_findings(self):
        report = clean_report()
        self.assertEqual(reports.validate('trivy', report, IMAGE_ID), 0)
        report['Results'][0]['Vulnerabilities'] = [dict(VulnerabilityID='SYNTHETIC-1', PkgName='synthetic',
                                                       InstalledVersion='1', Severity='HIGH')] * 2
        self.assertEqual(reports.validate('trivy', report, IMAGE_ID), 2)

    def test_incomplete_unsupported_or_wrong_image_is_not_clean(self):
        base = clean_report()
        cases = []
        for key, value in (('Results', []), ('Results', None), ('SchemaVersion', True),
                           ('SchemaVersion', 1), ('ArtifactType', 'filesystem')):
            cases.append({**base, key: value})
        for os_info in (None, {}, {'Family': 'unknown', 'Name': '1'},
                        {'Family': 'debian', 'Name': '13', 'EOSL': True}):
            report = copy.deepcopy(base)
            report['Metadata']['OS'] = os_info
            cases.append(report)
        for key, value in (('Class', 'lang-pkgs'), ('Type', 'alpine'), ('Packages', []),
                           ('Vulnerabilities', None), ('Vulnerabilities', [{}]), ('Target', '')):
            report = copy.deepcopy(base)
            report['Results'][0][key] = value
            cases.append(report)
        report = copy.deepcopy(base)
        report['Metadata']['ImageID'] = 'sha256:' + 'c' * 64
        cases.append(report)
        for report in cases:
            with self.subTest(report=report), self.assertRaises((ValueError, TypeError)):
                reports.validate('trivy', report, IMAGE_ID)
        with self.assertRaises(ValueError):
            reports.validate('trivy', base, None)

    def test_publisher_to_gate_monitor_and_failure(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            identity = dict(run_id='123', run_attempt='2', commit_sha='a' * 40)
            jobs = {s: {'result': 'success'} for s in (*gate.SCANNERS, 'security-summary')}
            for scanner in gate.SCANNERS:
                (root / scanner).mkdir()
                minimal = dict(schema_version=2, **identity, scanner=scanner, finding_count=0, scanner_exit_code=0)
                (root / scanner / f'{scanner}.json').write_text(json.dumps(minimal))
            work = root / 'work'
            (work / 'raw').mkdir(parents=True)
            (work / 'publish').mkdir()
            payload = clean_report()
            payload['Results'][0]['Vulnerabilities'] = [dict(VulnerabilityID='PRIVATE_MARKER', PkgName='PRIVATE_MARKER',
                                                            InstalledVersion='1', Severity='HIGH')]
            (work / 'raw/report.json').write_text(json.dumps(payload))
            (work / 'raw/image-id').write_text(IMAGE_ID)
            (work / 'raw/exit-code').write_text('0')
            with patch.dict(os.environ, GITHUB_RUN_ID='123', GITHUB_RUN_ATTEMPT='2', GITHUB_SHA='a' * 40):
                reports.publish('trivy', work)
            text = (work / 'publish/trivy.json').read_text()
            self.assertNotIn('PRIVATE_MARKER', text)
            (root / 'trivy/trivy.json').write_text(text)
            policy = json.loads((ROOT / '.github/security-policy.json').read_text())
            report, valid = summary.aggregate(root, jobs, {s: 'success' for s in gate.SCANNERS}, **identity)
            self.assertTrue(valid)
            self.assertEqual(gate.evaluate(policy, report, jobs, identity)['decision'], 'warning')
            jobs['trivy']['result'] = 'failure'  # e.g. cleanup or DB freshness failure
            report['scanners']['trivy']['job_result'] = 'failure'
            self.assertEqual(gate.evaluate(policy, report, jobs, identity)['decision'], 'fail')
            jobs['trivy']['result'] = 'success'
            (root / 'trivy/trivy.json').unlink()
            report, valid = summary.aggregate(root, jobs, {s: 'success' for s in gate.SCANNERS}, **identity)
            self.assertFalse(valid)
            with self.assertRaises((ValueError, TypeError)):
                gate.evaluate(policy, report, jobs, identity)

    def test_db_freshness(self):
        now = datetime.now(timezone.utc)
        base = dict(Version=2, UpdatedAt=(now-timedelta(hours=1)).isoformat(),
                    NextUpdate=(now+timedelta(hours=1)).isoformat(), DownloadedAt=now.isoformat())
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'metadata.json'
            path.write_text(json.dumps(base))
            db.validate(path, now)
            for changes in ({'Version': True}, {'NextUpdate': (now-timedelta(seconds=1)).isoformat()},
                            {'UpdatedAt': (now+timedelta(hours=2)).isoformat()},
                            {'DownloadedAt': 'invalid'}, {'DownloadedAt': '2026-01-01T00:00:00'}):
                path.write_text(json.dumps({**base, **changes}))
                with self.subTest(changes=changes), self.assertRaises(ValueError):
                    db.validate(path, now)


class ImageIdentityTests(unittest.TestCase):
    def test_archive_identity_uses_config_bytes_and_exact_tag(self):
        image = module('trivy-image')
        content = b'{"os":"linux","architecture":"amd64"}'
        with tempfile.TemporaryDirectory() as temp:
            archive = Path(temp) / 'image.tar'
            with tarfile.open(archive, 'w') as stream:
                for name, value in [('manifest.json', json.dumps([{'Config': 'config.json',
                                                                  'RepoTags': ['synthetic:1']}]).encode()),
                                    ('config.json', content)]:
                    member = tarfile.TarInfo(name)
                    member.size = len(value)
                    stream.addfile(member, io.BytesIO(value))
            self.assertEqual(image.config_identity(archive, 'synthetic:1'),
                             'sha256:' + hashlib.sha256(content).hexdigest())
            with self.assertRaises(ValueError):
                image.config_identity(archive, 'other:1')



class TrivyShellTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        self.log = self.root / 'commands'
        self.report = self.root / 'temp/security-trivy-test'
        (self.report / 'raw').mkdir(parents=True)
        (self.report / 'publish').mkdir()
        self.runner_temp = self.root / 'temp'
        self.runner_temp.mkdir(exist_ok=True)
        self.cache = self.root / 'cache'
        self.cache.mkdir(mode=0o700)
        (self.cache / 'db').mkdir()
        now = datetime.now(timezone.utc)
        (self.cache / 'db/metadata.json').write_text(json.dumps(dict(Version=2,
            UpdatedAt=(now-timedelta(hours=1)).isoformat(), NextUpdate=(now+timedelta(hours=1)).isoformat(),
            DownloadedAt=now.isoformat())))
        docker = self.bin / 'docker'
        docker.write_text("""#!/usr/bin/env python3
import io, json, os, sys, tarfile
with open(os.environ['COMMAND_LOG'], 'a') as f: f.write(json.dumps(sys.argv[1:])+'\\n')
args = sys.argv[1:]
if args[0] == os.environ.get('FAIL_DOCKER_COMMAND'): sys.exit(7)
if args[:2] == ['image', 'inspect'] and '--format' in args: print('sha256:'+'b'*64)
if args[0] == 'save':
    with tarfile.open(args[args.index('--output')+1], 'w') as stream:
        for name, content in [('manifest.json', json.dumps([{'Config':'config.json', 'RepoTags':[args[-1]]}]).encode()),
                              ('config.json', b'{"os":"linux","architecture":"amd64"}')]:
            member=tarfile.TarInfo(name); member.size=len(content); stream.addfile(member, io.BytesIO(content))
""")
        docker.chmod(0o755)
        self.env = {**os.environ, 'PATH': str(self.bin)+':'+os.environ['PATH'], 'COMMAND_LOG': str(self.log),
                    'GITHUB_RUN_ID': '123', 'GITHUB_RUN_ATTEMPT': '2', 'REPORT_DIR': str(self.report),
                    'RUNNER_TEMP': str(self.runner_temp), 'GITHUB_WORKSPACE': str(ROOT),
                    'RUNNER_NAME': 'test', 'TRIVY_CACHE_DIR': str(self.cache)}

    def run_script(self, action='scan'):
        return subprocess.run(['bash', '.github/scripts/security-trivy.sh', action], cwd=ROOT,
                              env=self.env, capture_output=True, text=True)

    def commands(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def test_isolation_and_cleanup_preserves_db(self):
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
        calls = self.commands()
        scan = next(c for c in calls if c[0] == 'run')
        self.assertIn('--read-only', scan)
        self.assertIn('no-new-privileges', scan)
        self.assertIn('memory', scan)
        self.assertIn('os', scan)
        self.assertNotIn('--skip-db-update', scan)
        mounts = [scan[i+1] for i, v in enumerate(scan) if v == '--mount']
        self.assertEqual(len(mounts), 3)
        self.assertFalse(any('docker.sock' in m or str(ROOT) in m for m in mounts))
        self.assertTrue(any('image.tar' in m and m.endswith(',readonly') for m in mounts))
        self.assertEqual(self.run_script('cleanup').returncode, 0)
        self.assertFalse(self.report.exists())
        self.assertTrue((self.cache / 'db/metadata.json').exists())

    def test_shared_db_lock_serializes_access(self):
        with (self.cache / '.lock').open('w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            process = subprocess.Popen(['bash', '.github/scripts/security-trivy.sh', 'scan'],
                                       cwd=ROOT, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            try:
                time.sleep(0.2)
                self.assertIsNone(process.poll())
                self.assertFalse(self.log.exists())
                fcntl.flock(lock, fcntl.LOCK_UN)
                stdout, stderr = process.communicate(timeout=10)
                self.assertEqual(process.returncode, 0, stdout+stderr)
            finally:
                if process.poll() is None:
                    process.kill()
                    process.communicate()

    def test_build_failure_stops_before_scan_and_preserves_code(self):
        self.env['FAIL_DOCKER_COMMAND'] = 'build'
        self.assertEqual(self.run_script().returncode, 7)
        self.assertEqual([c[0] for c in self.commands()], ['build'])
        self.assertEqual((self.report / 'raw/exit-code').read_text(), '7\n')

    def test_scan_failure_is_not_overwritten_by_db_check(self):
        self.env['FAIL_DOCKER_COMMAND'] = 'run'
        self.assertEqual(self.run_script().returncode, 7)
        self.assertEqual((self.report / 'raw/exit-code').read_text(), '7\n')

    def test_expired_db_blocks_successful_scan(self):
        (self.cache / 'db/metadata.json').write_text('{}')
        self.assertEqual(self.run_script().returncode, 1)

    def test_cache_in_workspace_or_temp_is_rejected(self):
        self.env['TRIVY_CACHE_DIR'] = str(self.runner_temp / 'cache')
        self.assertEqual(self.run_script().returncode, 1)
        self.assertFalse(self.log.exists())

    def test_cleanup_failure_still_removes_ephemeral_files(self):
        self.env['FAIL_DOCKER_COMMAND'] = 'rm'
        self.assertEqual(self.run_script('cleanup').returncode, 1)
        self.assertFalse(self.report.exists())
        self.assertTrue(self.cache.exists())


if __name__ == '__main__':
    unittest.main()
