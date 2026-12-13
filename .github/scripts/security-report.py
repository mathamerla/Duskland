"""Validate native reports and publish only explicitly permitted data.

Never print scanner data or parsing exceptions: they may contain secrets.
"""
import json
import os
import re
from pathlib import Path
import sys


def require(condition):
    if not condition:
        raise ValueError("Invalid report")


def reject_constant(_value):
    raise ValueError("Invalid JSON constant")


def validate(scanner, report):
    if scanner == "sast":
        require(isinstance(report, dict))
        require(isinstance(report.get("version"), str))
        require(isinstance(report.get("results"), list))
        require(isinstance(report.get("errors"), list))
        require(all(isinstance(item, dict) and isinstance(item.get("check_id"), str)
                    for item in report["results"]))
        return len(report["results"])
    if scanner == "secrets":
        require(isinstance(report, list))
        for item in report:
            require(isinstance(item, dict) and isinstance(item.get("RuleID"), str))
            require(isinstance(item.get("File"), str))
            require(type(item.get("StartLine")) is int and item["StartLine"] >= 0)
        return len(report)
    if scanner == "sca":
        require(isinstance(report, dict) and report.get("version") == 1)
        require(isinstance(report.get("projects"), list) and bool(report["projects"]))
        problems = report.get("logs", [])
        require(isinstance(problems, list))
        require(all(isinstance(item, dict) and item.get("level") != "error" for item in problems))
        count = 0
        for project in report["projects"]:
            require(isinstance(project, dict) and isinstance(project.get("path"), str))
            # NuGet omits frameworks entirely when a project has no findings.
            frameworks = project.get("frameworks", [])
            require(isinstance(frameworks, list))
            for framework in frameworks:
                require(isinstance(framework, dict) and isinstance(framework.get("framework"), str))
                for key in ("topLevelPackages", "transitivePackages"):
                    packages = framework.get(key, [])
                    require(isinstance(packages, list))
                    for package in packages:
                        require(isinstance(package, dict) and isinstance(package.get("id"), str))
                        vulnerabilities = package.get("vulnerabilities")
                        require(isinstance(vulnerabilities, list) and bool(vulnerabilities))
                        require(all(isinstance(item, dict) and isinstance(item.get("severity"), str)
                                    and isinstance(item.get("advisoryurl"), str) for item in vulnerabilities))
                        count += len(vulnerabilities)
        return count
    raise ValueError("Unknown scanner")


def publish(scanner, directory, private=False):
    directory = Path(directory)
    # A fresh directory is created per job/attempt. No fallback to previous reports.
    report = json.loads((directory / "raw/report.json").read_text(), parse_constant=reject_constant)
    count = validate(scanner, report)
    exit_code = int((directory / "raw/exit-code").read_text())
    require(0 <= exit_code <= 255)
    if scanner == "secrets":
        require(exit_code != 0 or count == 0)
        require(exit_code != 2 or count > 0)
    # Keep the summary contract identical for public and private repositories.
    identity = {"run_id": os.environ["GITHUB_RUN_ID"],
                "run_attempt": os.environ["GITHUB_RUN_ATTEMPT"],
                "commit_sha": os.environ["GITHUB_SHA"]}
    require(all(re.fullmatch(r"[1-9][0-9]*", identity[k]) for k in ("run_id", "run_attempt")))
    require(re.fullmatch(r"[0-9a-f]{40}", identity["commit_sha"]) is not None)
    payload = {"schema_version": 2, **identity, "scanner": scanner,
               "scanner_exit_code": exit_code, "finding_count": count}
    if private:
        if scanner == "secrets":
            # Never include Match, Secret, commit messages, authors or unknown fields.
            report = [{key: item[key] for key in ("RuleID", "File", "StartLine")}
                      for item in report]
        details = directory / "publish" / f"{scanner}-details.json"
        with details.open("x") as output:
            json.dump(report, output, indent=2, allow_nan=False)
            output.write("\n")
    target = directory / "publish" / f"{scanner}.json"
    with target.open("x") as output:
        json.dump(payload, output, indent=2, allow_nan=False)
        output.write("\n")


if __name__ == "__main__":
    try:
        publish(sys.argv[1], sys.argv[2], os.environ.get("REPOSITORY_PRIVATE") == "true")
        with open(os.environ["GITHUB_OUTPUT"], "a") as output:
            output.write("ready=true\n")
    except Exception:
        print("::error::Security report missing, invalid or unsafe; artifact upload disabled.")
        sys.exit(1)
