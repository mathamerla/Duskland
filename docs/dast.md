# Disposable API DAST (SEC-08)

The manually dispatched security pipeline runs a fifth scanner, `zap`, on the
trusted self-hosted security runner. It builds the checked-out application and
scans only its own disposable `http://api:8080` instance. No target URL input,
production credentials, deployment or new application endpoints are involved.

## Runtime requirements and network boundary

Linux Docker Engine 28+ and Docker Compose with `!reset`/`!override` support
(2.24.4+; validate the actual runner version) are required. The implementation
checks the merged model before creating resources, and inspects actual network
membership and port bindings afterwards. Images are pulled and the application
is built before starting the isolated stack. The ZAP image is pinned by digest;
its core is ZAP 2.17.1 and bundled Automation Framework, OpenAPI and report
add-ons are used offline. Updating the digest also requires reviewing the native
report version and API contract.
Preflight requires a local Unix-socket daemon and measures free space on its
DockerRootDir filesystem and RUNNER_TEMP. Before a cold pull it requires at least
8 GiB free on Docker storage; a cached image and RUNNER_TEMP each require 2 GiB.
These are minimum admission budgets, not a guarantee under concurrent disk use.
Runner acceptance must also check separately mounted build/containerd snapshot
storage; DockerRootDir alone cannot describe every administrator-defined layout.
Measurements and image cache state are retained privately in raw/preflight.json.
The ZAP pull has a 30-minute deadline (including extraction); its elapsed time
is recorded after success. No images or cache are pruned to meet the budget.
The official stable image also includes browser tooling, though this API scan
does not launch browsers.

`compose.dast.yaml` is explicitly combined with `compose.yaml`. API joins two
internal bridges: `application` (DB/migrator) and `scan` (ZAP). No ports are
published. The ordinary `frontend` network is removed. Both bridges use Docker's
`gateway_mode_ipv4=isolated`: unlike a normal internal bridge, the host bridge
has no address. ZAP has no backend network, host network, extra host mapping,
Docker socket or repository mount. Its only bind mount is a fresh work directory
containing the worker, plan and disposable scan inputs/results. The worker checks
that it has no default route and cannot resolve the DB service. No updates or
add-on downloads occur during scanning. Docker administrators remain trusted.

ZAP runs as the runner UID, without capabilities, with a read-only root filesystem,
temporary HOME, CPU/memory/PID limits, and API bound to container loopback only.
API, PostgreSQL and the migrator also have explicit CPU/memory/PID limits.
API-key authentication is disabled solely on that isolated loopback interface.
Disposable database credentials stay in a private host runtime file and container
environment; they are never passed to ZAP or written to public artifacts. Do not
print the effective Compose configuration or runtime file.

## Seed and coverage

The existing migrator runs Products then Inventory before API starts. Readiness
has a 90-second deadline and requires `/health`; successful seed requests then
exercise both DB-backed modules. `/health` itself only checks `SELECT 1`.

Seed uses HTTP through the ZAP proxy: a fixed test store UUID, a product whose
real UUID is obtained from `Location`, stock, quantity/add/remove, pagination,
product update, and independent confirm/release reservations. Every response
must have its expected success status. PATCH obtains a fresh ETag immediately
before use. Inventory query parameters include the real `productId`. There is
no Store creation API. Returned reservation IDs are read from JSON. An additional
active reservation and real IDs provide OpenAPI parameter examples/defaults.

The shared `.github/zap/contract.json` enumerates method, path and operationId
for all 13 business operations (five Products, eight Inventory). The worker
compares the exact set with OpenAPI, then verifies successful seed requests
traversed every expected method/path. Replacing an endpoint while preserving
the count is rejected. Import test thresholds and publisher checks derive from
the same contract; API changes require reviewing it.
Health is removed from the imported business schema. External `$ref` and server
URLs are rejected. The scan imports a validated local definition with explicit
target override, drains passive analysis, runs active analysis, drains passive
analysis again and generates native JSON. All business operations receive a
successful seed request through the proxy. This proves baseline traversal, not
successful execution of every mutated active-scan request. Mutations can exhaust
ETags or reservation state and produce 409/412 responses. Active rule coverage,
authorization and business logic correctness are not claimed. Reservation expiry
has no HTTP endpoint in this version.

## Completion, findings and failures

The worker invokes AF through its loopback API and polls `planProgress`. AF
errors and warnings are fatal, independently of findings. It requires a finished
plan, active scans at 100%, an empty passive queue and a native report. Import
statistics must show all 13 operations, active request count must be positive,
the scanner stop counter must be zero and every required job must have run
(including two passive waits). A separate
22.5-minute outer worker timeout bounds readiness, seed and plan validation.
The plan has a separate 15-minute deadline covering import, both passive waits,
active scan and report; completion after that deadline is rejected. Configured duration limits are not
accepted as successful completion. The native JSON must belong solely to the
test target. A completion record binds execution to run ID, attempt and SHA;
the host adds cleanup confirmation only after removing and checking resources.
Neither a zero process exit nor an empty JSON report alone proves success.
Active scan uses the bundled rules at Low attack strength, two threads and a
25 ms delay per thread (up to about 80 requests/second before response latency).
The active scan alone has a ten-minute limit; per-rule truncation is disabled.
Acceptance requires FINISHED/100%, no scanner stops and a measured
`stats.ascan.time` strictly below 600000 ms. A completed plan taking, for example,
700 s with a 590 s active scan is valid; passive/import/report time does not
consume the active budget. Time limits are versioned in contract.json.
The workflow allows 80 minutes for cold pull, PostgreSQL pull, build, startup,
worker and cleanup; this is a hard job limit, not a guarantee after runner loss.
This changes scan effort, not the central gate's finding/severity policy.

`zap` uses policy `monitor`, `allow_partial=false`. Findings are warnings in the
central gate; execution, import, timeout, report and cleanup failures block.
`finding_count` counts distinct `(pluginid, alertRef)` alert groups for the target,
not instances, requests or CVEs. The unchanged v2 summary and a separate allowlisted metadata report are uploaded. No automatic native report, request, response,
payload or raw log upload is permitted.

## Local execution and cleanup

Use the same commands as the workflow with a fresh directory prepared by
`security-reports.sh prepare zap` and the usual `RUNNER_TEMP`, `GITHUB_ENV`,
`GITHUB_RUN_ID`, `GITHUB_RUN_ATTEMPT`, `GITHUB_SHA` environment. Then run
`python3 .github/scripts/security-zap.py scan`, publish using
`security-report.py zap "$REPORT_DIR"`, and always run
`python3 .github/scripts/security-zap.py cleanup`. Use a trusted checkout only.
For private triage, use SSH as the trusted runner user and read the private archive
specified below. Public artifacts never contain raw reports.

Resource names derive from the fresh report directory. Each execution owns its
image, volume and networks. The scan uses `finally` cleanup on success/failure
and SIGTERM/SIGINT; the workflow repeats cleanup with `always()`. Cleanup calls
Compose down with volumes, removes only the owned application image, checks all
project-labelled containers/networks/volumes are absent, then removes raw files.
Cleanup collects failures while attempting independent image removal and all
three resource checks even if Compose down fails. Any failure remains a failure;
raw/runtime.json, credentials and safe cleanup-status.json stay available for
recovery. The final CLI removes raw files only after successful cleanup.
Docker/permission errors are failures, not evidence that resources are absent.
There is no global prune. Shared pulled images are retained.

SIGKILL, host failure or loss of the runner can prevent cleanup. Inspect resources
by the exact `com.docker.compose.project=dast-...` label and recover that execution
using its private runtime file. Never delete another run's resources. Raw files
are sensitive and temporary; do not attach them to public issues or artifacts.

## Target runner acceptance still required

Before merging, run the trusted feature branch via workflow_dispatch and inspect
all seven jobs/artifacts, identities, gate decisions and cleanup. For the cold
case use a fresh dedicated Docker daemon/runner with no pinned ZAP image, rather
than deleting shared images or using global prune. Inspect private preflight.json:
image_cached must be false, storage must meet the admission budget, pull must
complete within 1800 s, and the complete scan/cleanup must succeed. Repeat warm
on that runner. A warm local run does not close the cold-start acceptance item.
If network or concurrent disk use exceeds these budgets, record failure and
provision adequate capacity or deliberately revise limits; never publish clean.

## SEC-08.1 reporting and diagnostics

The owner authorized publication of limited alert categories. `zap-details.json`
contains only run/attempt/SHA, rule ID, integer risk (0–3), confidence (0–4) and
instance counts. IDs come from a reviewed catalogue: 10020, 10021, 10038, 10049
(https://www.zaproxy.org/docs/alerts/10020/ and the corresponding ID pages).
No native names, alertRef, URLs, parameters, evidence or unknown fields are copied.
Other rule IDs are withheld; `withheld_groups` counts omitted native groups.
Rows aggregate native instances by rule/risk/confidence; these are neither unique
vulnerabilities nor the v2 finding count. Catalogue additions require review.
Malformed risk/confidence fails report publication. Alerts remain triage candidates.
The existing summary/gate reads only `zap.json`; metadata does not change policy.

Private full reports default to `~/.local/state/duskland-dast-reports` for the
runner account. Administrators may set `DAST_PRIVATE_REPORT_ROOT` to a persistent
absolute path outside the checkout and RUNNER_TEMP, owned by that account with
mode 0700. Use a dedicated runner account; other jobs under that UID and Docker
administrators are trusted. Never serve this directory or upload its contents.
Each `<run>-<attempt>-<sha>` directory contains `report.json`, an escaped static
`report.html` view of the entire JSON, and `identity.json` plus `status.json`; files are 0600 and
directories 0700. Runtime configuration, disposable credentials and logs are
excluded. SSH into the runner as that account, locate the exact identity, and
read JSON or securely copy HTML to a trusted machine for manual triage.
An archived report can be from an incomplete scan. `status.json` records whether
the worker returned successfully, resource cleanup succeeded, and the completion
record was saved, plus the failed scan stage when applicable. Archiving runs
after resource cleanup, including on failure. These diagnostic flags do not
replace v2 publisher validation: check the workflow and validated v2 report
before interpreting the scan as complete.

Retention is opportunistic: entries expire after 14 days when the next report is archived.
There is no background deletion guarantee during inactivity. Only matching owned
archive directories are removed; shared Docker images/cache are untouched.
The archive is locked across concurrent writers, capped at 512 MiB, and reserves
16 MiB free disk space. A native JSON is limited to 64 MiB. Capacity failure
blocks the run rather than deleting unexpired reports. Expired entries are
removed before admission. Interrupted `.pending-*` directories are never blindly
deleted: inspect and remove them as the runner administrator after confirming no
writer is active. Archive write failures block success but still attempt all
resource cleanup. Public logs expose only fixed stage/reason codes, validated
normalized numeric Engine/Compose versions (distribution suffixes are accepted) and numeric storage budgets. Worker stage markers
distinguish OpenAPI, seed, AF and validation failures without emitting stderr.

Runner acceptance: dispatch the trusted feature; inspect `zap-details.json` for
privacy and identity, SSH-check report permissions/content/retention, ensure all
owned Docker resources are removed, and verify monitor findings plus fail-closed
archive/preflight/cleanup failures in gate. Cold/warm acceptance remains separate.

## SEC-09 reporting update

See [actionable reporting](security-reporting.md) for the current public report contract. This supersedes earlier minimal-report and four-rule ZAP allowlist descriptions; gate v2 and scan isolation remain unchanged.
