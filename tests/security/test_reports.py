"""Run with: python3 -m unittest discover -s tests/security -v"""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / ".github/scripts/security-report.py"
spec = importlib.util.spec_from_file_location("security_report", SCRIPT)
reports = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reports)


class ReportTests(unittest.TestCase):
    def setUp(self):
        identity = {"GITHUB_RUN_ID": "123", "GITHUB_RUN_ATTEMPT": "2", "GITHUB_SHA": "a" * 40}
        self.identity_patch = patch.dict(os.environ, identity)
        self.identity_patch.start()
        self.addCleanup(self.identity_patch.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        (self.directory / "raw").mkdir()
        (self.directory / "publish").mkdir()

    def write(self, payload, code=0):
        (self.directory / "raw/report.json").write_text(json.dumps(payload))
        (self.directory / "raw/exit-code").write_text(str(code))

    def output(self, scanner):
        return json.loads((self.directory / f"publish/{scanner}.json").read_text())

    def test_public_artifact_contains_no_scanner_strings(self):
        marker = "FICTIONAL_SECRET_MUST_NOT_BE_PUBLISHED"
        self.write([{"RuleID": marker, "File": marker, "StartLine": 1,
                     "Secret": marker, "Match": marker, "Author": marker}], 2)
        reports.publish("secrets", self.directory)
        self.assertEqual(self.output("secrets"), {
            "scanner": "secrets", "scanner_exit_code": 2, "finding_count": 1,
            "schema_version": 2, "run_id": "123", "run_attempt": "2", "commit_sha": "a" * 40})
        self.assertNotIn(marker, (self.directory / "publish/secrets.json").read_text())

    def test_private_gitleaks_allowlist_discards_unknown_fields(self):
        self.write([{"RuleID": "test", "File": "test.txt", "StartLine": 1,
                     "Secret": "FICTIONAL", "Match": "FICTIONAL", "FutureField": "FICTIONAL"}], 2)
        reports.publish("secrets", self.directory, private=True)
        self.assertEqual(self.output("secrets"), {
            "scanner": "secrets", "scanner_exit_code": 2, "finding_count": 1,
            "schema_version": 2, "run_id": "123", "run_attempt": "2", "commit_sha": "a" * 40})
        details = json.loads((self.directory / "publish/secrets-findings.json").read_text())
        self.assertEqual(details["findings"][0]["location"], "test.txt:1")
        self.assertNotIn("FICTIONAL", json.dumps(details))

    def test_summary_contract_does_not_depend_on_visibility(self):
        for scanner, payload in (
            ("secrets", []),
            ("sast", {"version": "1.188.0", "results": [], "errors": []}),
            ("sca", {"version": 1, "projects": [{"path": "clean.csproj"}]}),
        ):
            with self.subTest(scanner=scanner):
                self.write(payload)
                reports.publish(scanner, self.directory)
                public = self.output(scanner)
                self.assertFalse((self.directory / f"publish/{scanner}-details.json").exists())
                (self.directory / f"publish/{scanner}.json").unlink()
                reports.publish(scanner, self.directory, private=True)
                self.assertEqual(self.output(scanner), public)
                self.assertEqual(json.loads((self.directory / f"publish/{scanner}-findings.json").read_text())["findings"], [])

    def test_gitleaks_rejects_exit_code_and_report_disagreement(self):
        finding = {"RuleID": "test", "File": "test.txt", "StartLine": 1}
        for code, payload in ((0, [finding]), (2, [])):
            for private in (False, True):
                with self.subTest(code=code, private=private):
                    self.write(payload, code)
                    with self.assertRaises(ValueError):
                        reports.publish("secrets", self.directory, private=private)
                    self.assertEqual(list((self.directory / "publish").iterdir()), [])

    def test_valid_report_after_gitleaks_execution_error_keeps_original_code(self):
        self.write([], 1)
        reports.publish("secrets", self.directory)
        self.assertEqual(self.output("secrets")["scanner_exit_code"], 1)

    def test_clean_reports(self):
        for scanner, payload in (
            ("secrets", []),
            ("sast", {"version": "1.188.0", "results": [], "errors": []}),
            ("sca", {"version": 1, "projects": [{"path": "clean.csproj"},
                                                    {"path": "test.csproj", "frameworks": [{"framework": "net10.0"}]}]}),
        ):
            with self.subTest(scanner=scanner):
                self.write(payload)
                reports.publish(scanner, self.directory)
                self.assertEqual(self.output(scanner)["finding_count"], 0)

    def test_semgrep_execution_error_kept_separate_from_findings(self):
        self.write({"version": "1.188.0", "results": [{"check_id": "test"}], "errors": [{}]}, 3)
        reports.publish("sast", self.directory)
        self.assertEqual(self.output("sast")["scanner_exit_code"], 3)
        self.assertEqual(self.output("sast")["finding_count"], 1)

    def test_nuget_counts_transitive_and_direct_advisories(self):
        package = {"id": "test", "vulnerabilities": [{"severity": "High", "advisoryurl": "https://example.test"}]}
        self.write({"version": 1, "projects": [{"path": "test.csproj", "frameworks": [
            {"framework": "net10.0", "topLevelPackages": [package], "transitivePackages": [package]}]}]})
        reports.publish("sca", self.directory)
        self.assertEqual(self.output("sca")["finding_count"], 2)

    def test_rejects_missing_malformed_wrong_schema_and_audit_error(self):
        for scanner, payload in (("secrets", {}), ("secrets", ["bad"]),
                                 ("sast", {"results": []}), ("sca", {"version": 1, "projects": []}),
                                 ("sca", {"version": 1, "projects": [{}], "logs": [{"level": "error"}]})):
            with self.subTest(scanner=scanner, payload=payload):
                self.write(payload)
                with self.assertRaises(ValueError):
                    reports.publish(scanner, self.directory)
        for content in ("", "{", "[] []", "NaN", "Infinity"):
            (self.directory / "raw/report.json").write_text(content)
            with self.assertRaises(ValueError):
                reports.publish("secrets", self.directory)
        (self.directory / "raw/report.json").unlink()
        with self.assertRaises(FileNotFoundError):
            reports.publish("secrets", self.directory)
        self.assertEqual(list((self.directory / "publish").iterdir()), [])

    def test_cli_failure_does_not_log_untrusted_content_or_enable_upload(self):
        marker = "FICTIONAL_SECRET"
        (self.directory / "raw/report.json").write_text(marker)
        output = self.directory / "outputs"
        result = subprocess.run(["python3", str(SCRIPT), "secrets", str(self.directory)],
                                env={**os.environ, "GITHUB_OUTPUT": str(output)}, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn(marker, result.stdout + result.stderr)
        self.assertFalse(output.exists())

    def test_prepare_isolates_repeated_attempts_and_old_reports(self):
        env_file = self.directory / "env"
        env = {**os.environ, "RUNNER_TEMP": str(self.directory), "GITHUB_ENV": str(env_file),
               "GITHUB_RUN_ID": "123", "GITHUB_RUN_ATTEMPT": "1"}
        paths = []
        for _ in range(2):
            subprocess.run(["bash", str(ROOT / ".github/scripts/security-reports.sh"), "prepare", "secrets"],
                           env=env, check=True)
            path = Path(env_file.read_text().splitlines()[-1].split("=", 1)[1])
            self.assertEqual(path.stat().st_mode & 0o777, 0o700)
            paths.append(path)
        (paths[0] / "raw/report.json").write_text("[]")
        self.assertNotEqual(paths[0], paths[1])
        with self.assertRaises(FileNotFoundError):
            reports.publish("secrets", paths[1])


if __name__ == "__main__":
    unittest.main()
