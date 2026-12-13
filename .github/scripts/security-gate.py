"""Evaluate minimal facts against explicit policy; never emit input contents."""
import json
import os
from pathlib import Path
import re
import sys

SCANNERS = ("sast", "secrets", "sca", "trivy", "zap")


def require(condition):
    if not condition:
        raise ValueError("Invalid gate input")


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result)
        result[key] = value
    return result


def load(path):
    path = Path(path)
    require(not path.is_symlink() and path.stat().st_size <= 65536)
    return json.loads(path.read_text(), object_pairs_hook=unique_object,
                      parse_constant=lambda _: require(False))


def evaluate(policy, report, jobs, identity):
    require(isinstance(policy, dict) and set(policy) == {"schema_version", "scanners"})
    require(type(policy["schema_version"]) is int and policy["schema_version"] == 1)
    require(isinstance(policy["scanners"], dict) and set(policy["scanners"]) == set(SCANNERS))
    for scanner, rule in policy["scanners"].items():
        require(isinstance(rule, dict) and set(rule) == {"mode", "allow_partial"})
        require(rule["mode"] in ("monitor", "block") and type(rule["allow_partial"]) is bool)
        require(not rule["allow_partial"] or scanner == "sast")
    require(all(re.fullmatch(r"[1-9][0-9]*", identity[k]) for k in ("run_id", "run_attempt")))
    require(re.fullmatch(r"[0-9a-f]{40}", identity["commit_sha"]) is not None)
    require(isinstance(report, dict) and type(report.get("schema_version")) is int
            and report["schema_version"] == 2)
    require(all(report.get(k) == v for k, v in identity.items()))
    require(isinstance(report.get("scanners"), dict) and set(report["scanners"]) == set(SCANNERS))
    require(set(jobs) == {*SCANNERS, "security-summary"})
    require(all(jobs[s]["result"] in ("success", "failure", "cancelled", "skipped") for s in jobs))
    upstream_ok = all(jobs[s]["result"] == "success" for s in jobs)
    entries = {}
    total = 0
    complete = True
    for scanner in SCANNERS:
        entry, rule = report["scanners"][scanner], policy["scanners"][scanner]
        count, code = entry["finding_count"], entry["scanner_exit_code"]
        require(type(count) is int and 0 <= count <= 2**53 - 1)
        require(type(code) is int and 0 <= code <= 255)
        require(entry["job_result"] == jobs[scanner]["result"])
        require(scanner != "secrets" or ((code != 0 or count == 0) and (code != 2 or count > 0)))
        status = ("completed" if code == 0 or (scanner == "secrets" and code == 2)
                  else "partial" if scanner == "sast" and code == 3 else "execution_failed")
        require(entry["status"] == status)
        total += count
        complete = complete and status == "completed"
        decision, reason = "pass", "clean"
        if status == "execution_failed":
            decision, reason = "fail", "scanner_execution_failed"
        elif status == "partial" and not rule["allow_partial"]:
            decision, reason = "fail", "partial_disallowed"
        elif count and rule["mode"] == "block":
            decision, reason = "fail", "blocking_findings"
        elif status == "partial" or count:
            decision, reason = "warning", "partial_analysis" if status == "partial" else "monitored_findings"
        if jobs[scanner]["result"] != "success":
            decision, reason = "fail", "upstream_job_failed"
        entries[scanner] = {**rule, "finding_count": count, "decision": decision, "reason": reason}
    require(type(report.get("known_findings_total")) is int and report["known_findings_total"] == total)
    require(report.get("coverage") == ("complete" if complete else "incomplete"))
    decision = ("fail" if not upstream_ok or any(e["decision"] == "fail" for e in entries.values())
                else "warning" if any(e["decision"] == "warning" for e in entries.values()) else "pass")
    return {"schema_version": 1, **identity, "policy_schema_version": 1, "decision": decision,
            "reason": "evaluated" if upstream_ok else "upstream_job_failed", "scanners": entries}


def markdown(result):
    lines = ["# Security gate", "", f"Decision: {result['decision']}. Reason: {result['reason']}.", "",
             "| Scanner | Mode | Allow partial | Findings | Decision | Reason |",
             "| --- | --- | --- | ---: | --- | --- |"]
    for scanner, entry in result["scanners"].items():
        lines.append("| " + " | ".join([scanner] + [str(entry[k]) for k in
                     ("mode", "allow_partial", "finding_count", "decision", "reason")]) + " |")
    return "\n".join(lines) + "\n"


def main():
    root = Path(os.environ["GATE_DIR"])
    identity = dict(run_id=os.environ["GITHUB_RUN_ID"], run_attempt=os.environ["GITHUB_RUN_ATTEMPT"],
                    commit_sha=os.environ["GITHUB_SHA"])
    # Safe fixed fallback, including when policy/report cannot be parsed.
    result = dict(schema_version=1, decision="fail", reason="invalid_or_unavailable_input", scanners={})
    failure_reason = "report_download_failed"
    try:
        require(os.environ["DOWNLOAD_REPORT"] == "success")
        failure_reason = "invalid_policy"
        policy = load(Path(__file__).parents[1] / "security-policy.json")
        failure_reason = "invalid_report_or_policy"
        require(sorted(p.name for p in (root / "inputs").iterdir()) ==
                ["security-report.json", "security-report.md"])
        result = evaluate(policy,
                          load(root / "inputs/security-report.json"),
                          json.loads(os.environ["NEEDS_JSON"], object_pairs_hook=unique_object), identity)
    except Exception:
        result["reason"] = failure_reason
    output = root / "publish"
    output.mkdir()
    (output / "security-gate.json").write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")
    text = markdown(result)
    (output / "security-gate.md").write_text(text)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as stream:
        stream.write(text)
    with open(os.environ["GITHUB_OUTPUT"], "a") as stream:
        stream.write("ready=true\n")
    return 1 if result["decision"] == "fail" else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        print("::error::Security gate failed; input contents withheld.")
        sys.exit(1)
