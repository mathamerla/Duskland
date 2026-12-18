# Security pipeline and gates

Run **Security Pipeline** manually on a trusted branch using `workflow_dispatch`.
The seven jobs run on `[self-hosted, linux, x64, security]`. There are no PR triggers
or required status checks in this stage. A failed manual run does not itself block
merging or deployment. Policy in the evaluated branch is versioned configuration,
not an independent trust boundary.

## Policy

`.github/security-policy.json` has schema version 1 and an explicit scanner list.
Each rule has `mode` (`monitor` or `block`) and boolean `allow_partial`.
Only SAST supports partial analysis. Initial rules:

| Scanner | Findings | Partial | Execution failure |
| --- | --- | --- | --- |
| sast | warning | warning | fail |
| secrets | fail | fail | fail |
| sca | warning | fail | fail |
| trivy | warning | fail | fail |
| zap | warning | fail | fail |

Gate `pass` and `warning` exit 0; `fail` exits 1. No numeric thresholds or severity
gates are implemented. Counts use scanner-specific units: ZAP alert groups, other scanners occurrences;
these are not unique vulnerabilities or CVEs.
The gate output includes each scanner's rule, count, decision and reason.
A blocking finding still fails when partial analysis is allowed.

Gitleaks exit 2 now means a successful scan with findings: the scanner job returns
0, while its report preserves code 2. `security-gate` enforces blocking. Other
scanner execution errors remain failures. Semgrep exit 3 is accepted partial
analysis, not evidence of full coverage. SAST/SCA/Trivy/ZAP findings remain monitoring only.

## Contracts and artifacts

Minimal scanner reports now have `schema_version: 2`, `run_id`, `run_attempt`,
`commit_sha`, `scanner`, `scanner_exit_code` and `finding_count`. IDs are strings.
The publisher validates identity; the aggregator verifies it against the current
run. Public reports contain no raw scanner details.

The aggregate `security-report.json` is schema version 2. Its per-scanner entries
contain `status`, `job_result`, `finding_count`, `scanner_exit_code`. Version 1's
`policy` field was removed. Aggregation reports facts and does not apply policy.
It retains `known_findings_total` and `coverage`; incomplete coverage alone is not
a gate failure because partial SAST is allowed. Existing v1 consumers must migrate.

The gate reads only the aggregate from `security-summary-RUN_ID-RUN_ATTEMPT` and
validates version, identity, scanner set, counts, exit/status consistency and totals.
It independently checks all six upstream job results via `needs`; failed upload
or cleanup cannot be hidden by a clean report. Missing/invalid reports or policy,
failed downloads, unknown states and failed aggregation fail closed.

`security-gate-RUN_ID-RUN_ATTEMPT` contains `security-gate.json` (schema version 1)
and `security-gate.md`. The decision is also appended to GitHub Step Summary.
Only validated fields and fixed reasons are emitted. Unavailable/invalid input
produces a minimal fail result when the output directory remains writable.
Decision artifacts are uploaded even after a blocking evaluation. Upload and
cleanup errors fail the job. Artifacts have 14-day retention.

Use **Re-run all jobs**. There is no fallback to older attempts. Partial reruns
can lack current-attempt artifacts and fail closed. Cancellation or runner loss
can prevent gate execution, cleanup and artifact publication; a decision artifact
is not guaranteed in these cases. Absence of the artifact is not a PASS.

## Validation

Local regression suite:

```bash
python3 -m unittest discover -s tests/security -v
```

Validate the workflow with actionlint, configuring the existing custom runner
label `security`. Local tests cover policy decisions, invalid input, metadata,
upstream failure and the publisher/aggregator/gate contract. They do not prove
GitHub artifact transport, scheduling, or cancellation behavior.

After publishing the feature branch with an explicit same-branch refspec, dispatch
on that branch. Check all seven job conclusions, Step Summary, downloaded JSON and
Markdown, matching run/attempt/SHA, artifact names and cleanup. Exercise controlled
fixtures for clean, monitored findings, partial SAST, blocking findings, scanner
execution failure, missing/malformed data and stale identity. Use synthetic data,
never a real secret. For upload/download/cleanup failures, verify that the final
workflow remains failed even if report contents are clean. Test missing gate output
and failed gate upload explicitly; neither is a successful completion. Keep fault
injection confined to a trusted disposable test branch and remove it before review.
Do not enable automatic runs of untrusted code on the self-hosted runner.

Explicit NuGet audit sources and earlier private diagnostic procedures remain
separate work; this change does not resolve them.

## Container image scanning (SEC-07.2)

The `trivy` job builds the Dockerfile `final` target and scans that exact
image in the same job. Its policy is `monitor`, `allow_partial=false`: OS findings
produce warning; build, scanner, database, report, transport and cleanup failures
fail the workflow. The aggregate now requires five scanner entries; report schema
version remains 2. Old three- or four-scanner reports are rejected by the updated gate.

Trivy 0.76.2 is pinned to OCI index digest
`sha256:8f6bb947dbc528902e11f2f5be52f7b519f6a39d5d148f41166f2040499768fb`.
It scans only OS packages (`--scanners vuln --pkg-types os`), without severity or
unfixed filters. NuGet remains responsible for .NET dependencies. OS-only coverage
is not complete image coverage. No API, database, registry push or DAST is used.
The scanner reads a `docker save` archive, never the Docker socket or checkout.
The build step still uses the trusted runner's Docker daemon.

The scanner runs as the runner UID/GID, with read-only root filesystem, all Linux
capabilities dropped and no-new-privileges. Writable mounts are limited to reports
and cache, plus a 1 GiB temporary `/tmp`. Network is needed for DB updates.
Automatic config and ignore-file loading, telemetry and version notices are disabled.
The native JSON must identify the exact image config digest, a supported non-EOL OS and one
OS package inventory, even when vulnerabilities are absent. The config digest is
computed from the single tagged archive entry, since Docker may expose an OCI
index digest through `image inspect .Id`. The initial validator
accepts Debian, Ubuntu, Alpine, Azure Linux and CBL-Mariner; other distributions
fail validation pending deliberate review. Public artifacts expose only the v2
identity, exit code and occurrence count. Private details follow existing policy.

### Runner cache and lifecycle

The default cache is `$HOME/.cache/duskland-security/trivy/$RUNNER_NAME`; an
administrator may set the runner environment variable `TRIVY_CACHE_DIR` to another
dedicated local path. It must be outside checkout and `RUNNER_TEMP`, owned by the
runner UID, mode 700. `python3`, `flock`, `realpath`, GNU `stat` and Docker are needed.
Do not share this cache across hosts. A single `flock` lock covers DB access through
update, scan and freshness validation, including runners sharing the same path.
Lock wait is bounded to 10 minutes; the job timeout is 35 minutes.

`--cache-dir /cache` persists the CVE DB; `--cache-backend memory` discards analysis
cache at process exit. This backend is experimental, so revalidate it on upgrades.
Updates remain enabled. DB schema 2 and timezone-aware UpdatedAt/NextUpdate/
DownloadedAt are validated after the scan; expired or inconsistent metadata fails,
even if a report was generated. There is no stale-DB success fallback. A warm DB
is checked according to Trivy's normal update schedule, not forcibly downloaded on
every run. Validate runner clock synchronization when troubleshooting freshness.

Image tags, container names and report directories are scoped to run/attempt.
Cleanup removes only the owned tag/container and ephemeral archive/reports, keeping
the CVE DB. No global prune is used. Docker build cache and downloaded scanner/base
images remain daemon-managed; allow disk capacity for build layers, the exported
archive, extracted image and DB. Runner loss/cancellation can prevent cleanup;
inspect only the affected run's resources before removing them manually.

### Acceptance checks

Run the Python regression suite and actionlint. On the trusted runner, validate a
cold then warm cache scan, matching image ID, current DB metadata and five-scanner
aggregate. Inject synthetic clean/findings/error reports without real secrets.
Verify expired/missing/malformed DB, unavailable DB update, unknown/EOL OS, missing
report, stale run identity and failed build/upload/download/cleanup all fail.
Confirm the Trivy container mounts contain no socket or checkout, and that cleanup
preserves the DB. Dispatch only on trusted branches; automatic PR triggers and
required checks remain outside this stage. Inspect the downloaded JSON/Markdown
and gate decision after both successful and failing runs.

## Disposable API DAST (SEC-08)

The fifth scanner, `zap`, scans only an isolated disposable API with seeded data.
The pipeline has five scanner jobs, `security-summary` and `security-gate`.
See [DAST lifecycle, limits, private triage and runner acceptance](../../docs/dast.md).
ZAP details remain private even for private repositories; only its v2 summary is uploaded.

## SEC-09 reporting update

See [actionable reporting](../../docs/security-reporting.md) for the current public report contract. This supersedes earlier minimal-report and four-rule ZAP allowlist descriptions; gate v2 and scan isolation remain unchanged.
