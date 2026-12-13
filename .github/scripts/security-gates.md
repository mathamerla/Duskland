# Security pipeline and gates

Run **Security Pipeline** manually on a trusted branch using `workflow_dispatch`.
The five jobs run on `[self-hosted, linux, x64, security]`. There are no PR triggers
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

Gate `pass` and `warning` exit 0; `fail` exits 1. No numeric thresholds or severity
gates are implemented. Counts represent occurrences, not unique vulnerabilities.
The gate output includes each scanner's rule, count, decision and reason.
A blocking finding still fails when partial analysis is allowed.

Gitleaks exit 2 now means a successful scan with findings: the scanner job returns
0, while its report preserves code 2. `security-gate` enforces blocking. Other
scanner execution errors remain failures. Semgrep exit 3 is accepted partial
analysis, not evidence of full coverage. SAST/SCA findings remain monitoring only.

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
It independently checks all four upstream job results via `needs`; failed upload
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
on that branch. Check all five job conclusions, Step Summary, downloaded JSON and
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
