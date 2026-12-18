"""Aggregate only minimal scanner summaries; never log report contents."""
import json
import os
from pathlib import Path
import re
import sys

SCANNERS = ("sast", "secrets", "sca", "trivy", "zap")
JOB_RESULTS = ("success", "failure", "cancelled", "skipped")


def require(condition):
    if not condition:
        raise ValueError("Invalid summary")


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result)
        result[key] = value
    return result


def load_summary(path, scanner, identity):
    require(not path.is_symlink() and path.stat().st_size <= 4096)
    report = json.loads(path.read_text(), object_pairs_hook=unique_object)
    require(isinstance(report, dict))
    require(report.get("scanner") == scanner)
    require(type(report.get("schema_version")) is int and report["schema_version"] == 2)
    require(all(report.get(k) == v for k, v in identity.items()))
    count, code = report.get("finding_count"), report.get("scanner_exit_code")
    require(type(count) is int and 0 <= count <= 2**53 - 1)
    require(type(code) is int and 0 <= code <= 255)
    if scanner == "secrets":
        require(code != 0 or count == 0)
        require(code != 2 or count > 0)
    return count, code


def aggregate(root, jobs, downloads, run_id, run_attempt, commit_sha):
    require(re.fullmatch(r"[0-9]+", run_id) is not None)
    require(re.fullmatch(r"[0-9]+", run_attempt) is not None)
    require(re.fullmatch(r"[0-9a-f]{40}", commit_sha) is not None)
    scanners = {}
    valid = True
    for scanner in SCANNERS:
        job = jobs[scanner]["result"]
        require(job in JOB_RESULTS)
        entry = dict(status="missing", job_result=job,
                     finding_count=None, scanner_exit_code=None)
        directory = Path(root) / scanner
        path = directory / f"{scanner}.json"
        if downloads.get(scanner) != "success":
            entry["status"] = "download_failed"
            valid = False
        elif not path.exists():
            valid = False
        else:
            try:
                # Details are ignored; extra summary copies/identities are invalid.
                summaries = [p for p in directory.rglob("*.json")
                             if not p.name.endswith(("-details.json", "-findings.json"))]
                require(summaries == [path])
                identity = dict(run_id=run_id, run_attempt=run_attempt, commit_sha=commit_sha)
                count, code = load_summary(path, scanner, identity)
                entry.update(finding_count=count, scanner_exit_code=code)
                if code == 0 or (scanner == "secrets" and code == 2):
                    entry["status"] = "completed"
                elif scanner == "sast" and code == 3:
                    entry.update(status="partial")
                else:
                    entry["status"] = "execution_failed"
            except (OSError, ValueError, TypeError):
                entry["status"] = "invalid"
                valid = False
        if entry["finding_count"] is None and job in ("skipped", "cancelled"):
            entry["status"] = job
        scanners[scanner] = entry
    complete = all(e["status"] == "completed" for e in scanners.values())
    return dict(schema_version=2, run_id=run_id, run_attempt=run_attempt,
                commit_sha=commit_sha, scanners=scanners,
                known_findings_total=sum(e["finding_count"] for e in scanners.values()
                                         if e["finding_count"] is not None),
                coverage="complete" if complete else "incomplete"), valid


def markdown(report):
    lines = ["# Security summary", "",
             "| Scanner | Analysis | Job | Known findings | Exit code |",
             "| --- | --- | --- | ---: | ---: |"]
    for scanner, entry in report["scanners"].items():
        cells = [scanner] + [str(entry[key]) if entry[key] is not None else "unknown"
                             for key in ("status", "job_result", "finding_count", "scanner_exit_code")]
        lines.append("| " + " | ".join(cells) + " |")
    lines += ["", f"Known findings total: {report['known_findings_total']} (not deduplicated).",
              f"Coverage: {report['coverage']}.", "",
              "Counts use scanner-specific units: ZAP alert groups; other scanners report occurrences. "
              "They are not unique vulnerabilities or CVEs. No severity data is available.",
              "Only artifacts from this run and attempt are used. Re-run all jobs to retry.",
              "Policy is evaluated by security-gate. Aggregation does not override upstream job failures.", ""]
    return "\n".join(lines)


def main():
    root = Path(os.environ["SUMMARY_DIR"])
    downloads = {s: os.environ[f"DOWNLOAD_{s.upper()}"] for s in SCANNERS}
    report, valid = aggregate(root / "inputs", json.loads(os.environ["NEEDS_JSON"]), downloads,
                              os.environ["GITHUB_RUN_ID"], os.environ["GITHUB_RUN_ATTEMPT"],
                              os.environ["GITHUB_SHA"])
    output = root / "publish"
    output.mkdir()
    (output / "security-report.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
    summary = markdown(report)
    (output / "security-report.md").write_text(summary)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as stream:
        stream.write(summary)
    with open(os.environ["GITHUB_OUTPUT"], "a") as stream:
        stream.write("ready=true\n")
    if not valid:
        print("::error::One or more expected security summaries are unavailable or invalid.")
    return 0 if valid else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        print("::error::Security aggregation failed; report contents withheld.")
        sys.exit(1)
