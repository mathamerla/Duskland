import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[2] / ".github/scripts/security-summary.py"
spec = importlib.util.spec_from_file_location("security_summary", SCRIPT)
summary = importlib.util.module_from_spec(spec)
spec.loader.exec_module(summary)


class SummaryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.inputs = self.root / "inputs"
        self.jobs = {s: {"result": "success"} for s in summary.SCANNERS}
        self.downloads = {s: "success" for s in summary.SCANNERS}
        for scanner in summary.SCANNERS:
            (self.inputs / scanner).mkdir(parents=True)
            self.write(scanner)

    def path(self, scanner):
        return self.inputs / scanner / f"{scanner}.json"

    def write(self, scanner, count=0, code=0, **extra):
        self.path(scanner).write_text(json.dumps(dict(scanner=scanner, finding_count=count,
                                                      scanner_exit_code=code, schema_version=2, run_id="123",
                                                      run_attempt="2", commit_sha="a" * 40, **extra)))

    def aggregate(self):
        return summary.aggregate(self.inputs, self.jobs, self.downloads, "123", "2", "a" * 40)

    def test_clean_contract(self):
        report, valid = self.aggregate()
        self.assertTrue(valid)
        self.assertEqual(report["schema_version"], 2)
        self.assertEqual(report["run_attempt"], "2")
        self.assertEqual(report["coverage"], "complete")
        self.assertEqual(report["known_findings_total"], 0)
        self.assertEqual(list(report["scanners"]), list(summary.SCANNERS))

    def test_findings_do_not_add_gates(self):
        self.write("sast", 2)
        self.write("secrets", 1, 2)
        self.write("sca", 4)
        self.jobs["secrets"]["result"] = "failure"
        report, valid = self.aggregate()
        self.assertTrue(valid)
        self.assertEqual(report["coverage"], "complete")
        self.assertEqual(report["known_findings_total"], 7)
        self.assertNotIn("policy", report["scanners"]["secrets"])
        self.assertEqual(report["scanners"]["secrets"]["job_result"], "failure")
        self.assertNotIn("policy", report["scanners"]["sca"])

    def test_partial_is_incomplete_but_valid(self):
        self.write("sast", 2, 3)
        report, valid = self.aggregate()
        self.assertTrue(valid)
        self.assertEqual(report["coverage"], "incomplete")
        self.assertEqual(report["scanners"]["sast"]["status"], "partial")
        self.assertEqual(report["known_findings_total"], 2)

    def test_execution_errors_with_valid_reports_pass_aggregation(self):
        for scanner, code in (("sast", 2), ("secrets", 1), ("sca", 1), ("trivy", 1), ("zap", 1)):
            self.write(scanner, 1, code)
            self.jobs[scanner]["result"] = "failure"
        report, valid = self.aggregate()
        self.assertTrue(valid)
        self.assertEqual(report["coverage"], "incomplete")
        self.assertEqual(report["known_findings_total"], 5)
        for entry in report["scanners"].values():
            self.assertEqual(entry["status"], "execution_failed")
            self.assertNotIn("policy", entry)

    def test_job_failure_does_not_change_scan_result(self):
        self.jobs["sca"]["result"] = "failure"
        report, valid = self.aggregate()
        self.assertTrue(valid)
        self.assertEqual(report["scanners"]["sca"]["status"], "completed")
        self.assertEqual(report["scanners"]["sca"]["job_result"], "failure")

    def test_missing_and_failed_download_preserve_other_counts(self):
        self.path("sast").unlink()
        self.downloads["secrets"] = "failure"
        self.write("sca", 4)
        report, valid = self.aggregate()
        self.assertFalse(valid)
        self.assertEqual(report["coverage"], "incomplete")
        self.assertEqual(report["known_findings_total"], 4)
        self.assertIsNone(report["scanners"]["sast"]["finding_count"])
        self.assertEqual(report["scanners"]["secrets"]["status"], "download_failed")

    def test_cancelled_and_skipped_are_distinct(self):
        for scanner, result in (("sast", "cancelled"), ("secrets", "skipped")):
            self.path(scanner).unlink()
            self.downloads[scanner] = "failure"
            self.jobs[scanner]["result"] = result
        report, valid = self.aggregate()
        self.assertFalse(valid)
        self.assertEqual(report["scanners"]["sast"]["status"], "cancelled")
        self.assertEqual(report["scanners"]["secrets"]["status"], "skipped")

    def test_invalid_summaries(self):
        cases = ["", "{", "[]", "{} {}", "null", "NaN",
                 '{"scanner":"sast","scanner":"sast","finding_count":0,"scanner_exit_code":0}']
        for value in (True, -1, 1.5, None, "1", 2**53):
            cases.append(json.dumps(dict(scanner="sast", finding_count=value, scanner_exit_code=0)))
        for value in (True, -1, 256, 1.5, None, "0"):
            cases.append(json.dumps(dict(scanner="sast", finding_count=0, scanner_exit_code=value)))
        cases.append(json.dumps(dict(scanner="sca", finding_count=0, scanner_exit_code=0)))
        for content in cases:
            with self.subTest(content=content):
                self.path("sast").write_text(content)
                report, valid = self.aggregate()
                self.assertFalse(valid)
                self.assertEqual(report["scanners"]["sast"]["status"], "invalid")
                self.assertIsNone(report["scanners"]["sast"]["finding_count"])

    def test_gitleaks_inconsistent_report_is_invalid(self):
        for count, code in ((1, 0), (0, 2)):
            self.write("secrets", count, code)
            report, valid = self.aggregate()
            self.assertFalse(valid)
            self.assertEqual(report["scanners"]["secrets"]["status"], "invalid")

    def test_duplicate_summary_is_invalid_and_details_are_ignored(self):
        details = self.inputs / "sast/sast-details.json"
        details.write_text("THIS IS NOT EVEN JSON")
        self.assertTrue(self.aggregate()[1])
        nested = self.inputs / "sast/copy"
        nested.mkdir()
        (nested / "sast.json").write_text(self.path("sast").read_text())
        self.assertFalse(self.aggregate()[1])

    def test_cli_writes_partial_outputs_before_failure_without_leaks(self):
        marker = "FICTIONAL_SECRET_<script>_::error::"
        self.path("sast").write_text(marker)
        self.write("sca", 3, details=marker)
        (self.inputs / "secrets/secrets-details.json").write_text(marker)
        output = self.root / "outputs"
        step_summary = self.root / "step-summary"
        env = {**os.environ, "SUMMARY_DIR": str(self.root), "NEEDS_JSON": json.dumps(self.jobs),
               "GITHUB_RUN_ID": "123", "GITHUB_RUN_ATTEMPT": "2", "GITHUB_SHA": "a" * 40,
               "GITHUB_OUTPUT": str(output), "GITHUB_STEP_SUMMARY": str(step_summary),
               **{f"DOWNLOAD_{s.upper()}": "success" for s in summary.SCANNERS}}
        result = subprocess.run(["python3", str(SCRIPT)], env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(output.read_text(), "ready=true\n")
        report = json.loads((self.root / "publish/security-report.json").read_text())
        self.assertEqual(report["known_findings_total"], 3)
        self.assertEqual(step_summary.read_text(), (self.root / "publish/security-report.md").read_text())
        published = "".join(p.read_text() for p in (self.root / "publish").iterdir())
        self.assertNotIn(marker, published + step_summary.read_text() + result.stdout + result.stderr)

    def test_cli_success_preserves_facts_without_policy(self):
        self.write("secrets", 1, 2)
        self.jobs["secrets"]["result"] = "failure"
        env = {**os.environ, "SUMMARY_DIR": str(self.root), "NEEDS_JSON": json.dumps(self.jobs),
               "GITHUB_RUN_ID": "123", "GITHUB_RUN_ATTEMPT": "2", "GITHUB_SHA": "a" * 40,
               "GITHUB_OUTPUT": str(self.root / "outputs"),
               "GITHUB_STEP_SUMMARY": str(self.root / "step-summary"),
               **{f"DOWNLOAD_{s.upper()}": "success" for s in summary.SCANNERS}}
        result = subprocess.run(["python3", str(SCRIPT)], env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = json.loads((self.root / "publish/security-report.json").read_text())
        self.assertNotIn("policy", report["scanners"]["secrets"])
        self.assertEqual(report["scanners"]["secrets"]["job_result"], "failure")
        self.assertEqual((self.root / "outputs").read_text(), "ready=true\n")

    def test_metadata_cannot_inject_output(self):
        with self.assertRaises(ValueError):
            summary.aggregate(self.inputs, self.jobs, self.downloads, "123\n::error::", "1", "a" * 40)

    def test_old_attempt_is_not_a_fallback(self):
        # A partial rerun's missing artifact must stay unknown despite old files nearby.
        old = self.root / "old-attempt"
        old.mkdir()
        self.path("sast").rename(old / "sast.json")
        report, valid = self.aggregate()
        self.assertFalse(valid)
        self.assertIsNone(report["scanners"]["sast"]["finding_count"])


if __name__ == "__main__":
    unittest.main()
