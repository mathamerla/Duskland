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


def validate(scanner, report, expected_image_id=None):
    if scanner == "zap":
        require(isinstance(report, dict) and report.get('@version') == '2.17.1')
        sites = report.get('site')
        require(isinstance(sites, list) and len(sites) == 1)
        site = sites[0]
        require(site.get('@name') == 'http://api:8080' and site.get('@host') == 'api'
                and str(site.get('@port')) == '8080' and str(site.get('@ssl')).lower() == 'false')
        alerts = site.get('alerts')
        require(isinstance(alerts, list))
        groups = set()
        for alert in alerts:
            require(isinstance(alert, dict) and isinstance(alert.get('pluginid'), str)
                    and alert['pluginid'].isdigit() and isinstance(alert.get('alertRef'), str))
            instances = alert.get('instances')
            require(isinstance(instances, list) and bool(instances))
            for instance in instances:
                from urllib.parse import urlsplit
                url = urlsplit(instance['uri'])
                require(url.scheme == 'http' and url.netloc == 'api:8080'
                        and url.path.startswith('/api/'))
            groups.add((alert['pluginid'], alert['alertRef']))
        return len(groups)
    if scanner == "trivy":
        return validate_trivy(report, expected_image_id)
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


def validate_trivy(report, expected_image_id):
    require(isinstance(expected_image_id, str) and
            re.fullmatch(r"sha256:[0-9a-f]{64}", expected_image_id) is not None)
    require(isinstance(report, dict) and type(report.get("SchemaVersion")) is int
            and report["SchemaVersion"] == 2)
    require(report.get("ArtifactType") == "container_image")
    metadata = report.get("Metadata")
    require(isinstance(metadata, dict) and metadata.get("ImageID") == expected_image_id)
    os_info = metadata.get("OS")
    require(isinstance(os_info, dict) and os_info.get("Family") in
            ("debian", "ubuntu", "alpine", "azurelinux", "cbl-mariner"))
    require(isinstance(os_info.get("Name"), str) and bool(os_info["Name"]))
    require(os_info.get("EOSL", False) is False)
    results = report.get("Results")
    # A recognized package inventory is required even for zero vulnerabilities.
    require(isinstance(results, list) and len(results) == 1)
    result = results[0]
    require(isinstance(result, dict) and result.get("Class") == "os-pkgs")
    require(result.get("Type") == os_info["Family"])
    require(isinstance(result.get("Target"), str) and bool(result["Target"]))
    packages = result.get("Packages")
    require(isinstance(packages, list) and bool(packages))
    for package in packages:
        require(isinstance(package, dict) and isinstance(package.get("Name"), str)
                and bool(package["Name"]) and isinstance(package.get("Version"), str))
    vulnerabilities = result.get("Vulnerabilities", [])
    require(isinstance(vulnerabilities, list))
    for item in vulnerabilities:
        require(isinstance(item, dict) and all(isinstance(item.get(k), str) and bool(item[k])
                for k in ("VulnerabilityID", "PkgName", "InstalledVersion", "Severity")))
        require(item["Severity"] in ("UNKNOWN", "LOW", "MEDIUM", "HIGH", "CRITICAL"))
    return len(vulnerabilities)


# Reviewed rule identifiers from https://www.zaproxy.org/docs/alerts/<id>/.
# Names and alertRef are never copied from native reports.
ZAP_PUBLIC_RULES = frozenset(('10020', '10021', '10038', '10049'))


def zap_details(report):
    validate('zap', report)
    rows = {}
    withheld = 0
    for alert in report['site'][0]['alerts']:
        rule = alert['pluginid']
        risk, confidence = alert.get('riskcode'), alert.get('confidence')
        require(type(risk) is str and risk in ('0', '1', '2', '3'))
        require(type(confidence) is str and confidence in ('0', '1', '2', '3', '4'))
        if rule not in ZAP_PUBLIC_RULES:
            withheld += 1
            continue
        key = (rule, risk, confidence)
        rows[key] = rows.get(key, 0) + len(alert['instances'])
    return {'schema_version': 1, 'withheld_groups': withheld,
            'alerts': [{'rule_id': rule, 'risk': int(risk), 'confidence': int(confidence),
                        'instance_count': count}
                       for (rule, risk, confidence), count in sorted(rows.items())]}


def publish(scanner, directory, private=False):
    directory = Path(directory)
    # A fresh directory is created per job/attempt. No fallback to previous reports.
    report = json.loads((directory / "raw/report.json").read_text(), parse_constant=reject_constant)
    expected = (directory / "raw/image-id").read_text().strip() if scanner == "trivy" else None
    count = validate(scanner, report, expected)
    exit_code = int((directory / "raw/exit-code").read_text())
    require(0 <= exit_code <= 255)
    if scanner == "zap":
        evidence = json.loads((directory / 'raw/completion.json').read_text())
        contract = json.loads((Path(__file__).parents[1] / 'zap/contract.json').read_text())
        require(exit_code == 0 and evidence.get('cleanup_completed') is True
                and evidence.get('target') == 'http://api:8080'
                and evidence.get('operations') == len(contract['operations']) and evidence.get('seed_completed') is True
                and evidence.get('passive_remaining') == 0)
        require(evidence.get('operation_contract') == contract['operations'])
        elapsed = evidence.get('plan_elapsed_seconds')
        require(type(elapsed) in (int, float) and 0 < elapsed < contract['plan_seconds'])
        progress = evidence['plan']
        require(bool(progress.get('started')) and bool(progress.get('finished')))
        require(progress.get('error') == [] and progress.get('warn') == [])
        require(bool(evidence['active_scans']) and all(s.get('state') == 'FINISHED' and str(s['progress']) == '100'
                for s in evidence['active_scans']))
        stats = evidence['statistics']
        require(int(stats.get('openapi.urls.added', 0)) >= len(contract['operations'])
                and int(stats.get('stats.ascan.urls', 0)) > 0
                and int(stats.get('stats.ascan.stopped', 0)) == 0)
        require(0 < int(stats['stats.ascan.time']) < contract['active_seconds'] * 1000)
        for job, total in [('passiveScan-config', 1), ('openapi', 1), ('passiveScan-wait', 2),
                           ('activeScan', 1), ('report', 1)]:
            require(int(stats.get(f'stats.auto.job.{job}.run', 0)) == total)
        require(all(evidence.get(k) == os.environ[v] for k, v in
                    (('run_id', 'GITHUB_RUN_ID'), ('run_attempt', 'GITHUB_RUN_ATTEMPT'),
                     ('commit_sha', 'GITHUB_SHA'))))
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
    if scanner == "zap":
        safe = {**identity, **zap_details(report)}
        with (directory / 'publish/zap-details.json').open('x') as output:
            json.dump(safe, output, allow_nan=False)
    if private and scanner != "zap":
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
