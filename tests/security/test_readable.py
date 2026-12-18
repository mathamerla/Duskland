import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from zap_fixture import clean_zap

spec = importlib.util.spec_from_file_location('readable', Path(__file__).resolve().parents[2] / '.github/scripts/security-readable.py')
readable = importlib.util.module_from_spec(spec)
spec.loader.exec_module(readable)

class ReadableTests(unittest.TestCase):
    def render(self, scanner, report, status='completed'):
        with tempfile.TemporaryDirectory() as tmp:
            readable.publish(scanner, report, Path(tmp), {'run_id':'1', 'run_attempt':'1', 'commit_sha':'a'*40}, status)
            return {p.suffix:p.read_text() for p in Path(tmp).iterdir()}

    def test_all_zap_rules_instances_html_and_secrets(self):
        report = clean_zap()
        report['site'][0]['alerts'] = [dict(pluginid='99999', name='<script>alert(1)</script>',
            riskcode='2', confidence='3', desc='Authorization: Bearer FAKE_CREDENTIAL',
            solution='Configure response headers', reference='https://example.com/docs', instances=[
            dict(uri='http://api:8080/api/products?password=URL_SECRET', method='GET', param='password', evidence='EVIDENCE_SECRET'),
            dict(uri='http://api:8080/api/products', method='POST', param='name', evidence='token=OTHER_SECRET')])]
        outputs = self.render('zap', report)
        for content in outputs.values():
            for secret in ('URL_SECRET', 'EVIDENCE_SECRET', 'OTHER_SECRET', 'FAKE_CREDENTIAL'):
                self.assertNotIn(secret, content)
        self.assertNotIn('<script>', outputs['.html'])
        data = json.loads(outputs['.json'])
        self.assertEqual(len(data['findings']), 2)
        self.assertEqual(data['severity_counts'], {'MEDIUM':2})
        self.assertEqual(data['findings'][0]['rule'], '99999')
        self.assertEqual(data['findings'][0]['confidence'], 'High')
        self.assertIn('Configure response headers', outputs['.html'])

    def test_gitleaks_does_not_publish_match_or_secret_anywhere(self):
        outputs = self.render('secrets', [dict(RuleID='rule', File='src/test.cs', StartLine=42,
            Secret='FAKE_SECRET', Match='context FAKE_SECRET', Description='Found FAKE_SECRET',
            Commit='a'*40, Author='PRIVATE_AUTHOR', Unknown='PRIVATE_UNKNOWN')])
        for output in outputs.values():
            for marker in ('FAKE_SECRET', 'PRIVATE_AUTHOR', 'PRIVATE_UNKNOWN'):
                self.assertNotIn(marker, output)
        self.assertIn('src/test.cs:42', outputs['.html'])

    def test_sast_sca_trivy_fields_and_failed_status(self):
        cases = [('sast', {'results':[dict(check_id='rule', path='src/a.cs', start={'line':9},
                 extra=dict(severity='WARNING', message='Fix dangerous call', lines='SECRET_SNIPPET'))]}),
                 ('sca', {'projects':[dict(path='a.csproj', frameworks=[dict(framework='net10.0',
                 topLevelPackages=[dict(id='package', resolvedVersion='1.0', vulnerabilities=[dict(severity='High', advisoryurl='https://example.com/advisory')])])])]}),
                 ('trivy', {'Results':[dict(Target='image', Vulnerabilities=[dict(VulnerabilityID='CVE-1', PkgName='pkg',
                    InstalledVersion='1', Severity='HIGH', FixedVersion='2')])]})]
        for scanner, report in cases:
            with self.subTest(scanner=scanner):
                outputs = self.render(scanner, report, 'execution_failed')
                data = json.loads(outputs['.json'])
                self.assertEqual(data['status'], 'execution_failed')
                self.assertEqual(len(data['findings']), 1)
                self.assertNotIn('SECRET_SNIPPET', outputs['.json'])

    def test_redact_credentials_personal_data_and_encoded_query(self):
        for text in ('password="FAKE_VALUE"', 'token=FAKE_VALUE', 'Bearer FAKE_VALUE',
                     'http://user:FAKE_VALUE@example.com/path', 'Cookie: FAKE_VALUE'):
            self.assertNotIn('FAKE_VALUE', readable.redact(text))
        self.assertNotIn('person@example.com', readable.redact('person@example.com'))

    def test_clean_unknown_severity_and_markdown_injection(self):
        outputs = self.render('sast', {'results':[dict(check_id='[click](https://evil)\n|evil|',
            path='a.cs', start={'line':1}, extra={})]})
        self.assertEqual(json.loads(outputs['.json'])['severity_counts'], {'UNKNOWN':1})
        self.assertNotIn('[click](https://evil)', outputs['.md'])
        clean = json.loads(self.render('secrets', [])['.json'])
        self.assertEqual(clean['instance_count'], 0)
        self.assertEqual(clean['status'], 'completed')

    def test_compound_secret_names_are_redacted_in_published_reports(self):
        names = ('access_token', 'refresh_token', 'client_secret', 'accessToken',
                 'refreshToken', 'client-secret', 'db_password', 'session_id', 'X-Api-Key')
        for name in names:
            for evidence in (json.dumps({name: 'SYNTHETIC_SECRET_VALUE'}),
                             f'{name}=SYNTHETIC_SECRET_VALUE',
                             json.dumps({name: 'prefix\"SYNTHETIC_SECRET_VALUE'})):
                with self.subTest(name=name, evidence=evidence):
                    report = clean_zap()
                    report['site'][0]['alerts'] = [dict(pluginid='1', name='Test alert',
                        riskcode='2', confidence='2', instances=[dict(
                            uri='http://api:8080/api/products', param='body', evidence=evidence)])]
                    outputs = self.render('zap', report)
                    for output in outputs.values():
                        self.assertNotIn('SYNTHETIC_SECRET_VALUE', output)
                    finding = json.loads(outputs['.json'])['findings'][0]
                    self.assertIn(name, finding['evidence'])
                    self.assertEqual(finding['location'], 'http://api:8080/api/products')
                    self.assertIn('[REDACTED]', finding['evidence'])

    def test_summary_groups_repeated_alerts_and_prioritizes_high_severity(self):
        report = clean_zap()
        report['site'][0]['alerts'] = [dict(pluginid='1', name='Repeated low alert',
            riskcode='1', confidence='2', instances=[dict(
                uri=f'http://api:8080/api/products/{i}', method='GET') for i in range(60)]),
            dict(pluginid='2', name='High severity alert', riskcode='3', confidence='2',
                 instances=[dict(uri='http://api:8080/api/stocks', method='POST')])]
        outputs = self.render('zap', report)
        markdown = outputs['.md']
        self.assertEqual(markdown.count('Repeated low alert'), 1)
        self.assertIn('| 60 |', markdown)
        self.assertLess(markdown.index('High severity alert'), markdown.index('Repeated low alert'))
        self.assertLess(outputs['.html'].index('High severity alert'), outputs['.html'].index('Repeated low alert'))
        data = json.loads(outputs['.json'])
        self.assertEqual(data['instance_count'], 61)
        self.assertEqual(data['severity_counts'], {'LOW':60, 'HIGH':1})
        self.assertEqual(len(data['findings']), 61)
        for i in range(60):
            self.assertIn(f'http://api:8080/api/products/{i}</summary>', outputs['.html'])

    def test_summary_limit_applies_after_severity_sort_and_grouping(self):
        report = {'results': [dict(check_id=f'low-{i:02}', path='a.cs', start={'line':i + 1},
                                  extra=dict(severity='INFO', message='Info')) for i in range(60)]}
        report['results'].append(dict(check_id='critical-rule', path='b.cs', start={'line':2},
                                      extra=dict(severity='ERROR', message='Danger')))
        outputs = self.render('sast', report)
        lines = [line for line in outputs['.md'].splitlines() if line.startswith('| ')]
        self.assertIn('critical-rule', lines[2])
        self.assertEqual(len(lines), 52)  # heading, separator, 50 groups
        self.assertIn('11 further groups', outputs['.md'])
        self.assertEqual(len(json.loads(outputs['.json'])['findings']), 61)

    def test_grouping_keeps_packages_versions_and_confidence_separate(self):
        base = dict(rule='CVE-1', title='Shared advisory', severity='HIGH', location='image')
        rows = [{**base, 'package':'a', 'installed_version':'1'},
                {**base, 'package':'b', 'installed_version':'1'},
                {**base, 'package':'a', 'installed_version':'2'},
                {**base, 'package':'a', 'installed_version':'1', 'confidence':'Low'}]
        self.assertEqual(len(readable.grouped_findings(rows)), 4)
