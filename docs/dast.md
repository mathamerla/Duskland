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
Cold pulls need additional temporary disk space while downloading and unpacking
layers; check free space on the Docker storage filesystem before the first run.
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

The worker requires exactly 13 distinct business operations in OpenAPI (five
Products, eight Inventory); an API change requires reviewing this contract.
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
outer process timeout bounds a stuck worker. Configured duration limits are not
accepted as successful completion. The native JSON must belong solely to the
test target. A completion record binds execution to run ID, attempt and SHA;
the host adds cleanup confirmation only after removing and checking resources.
Neither a zero process exit nor an empty JSON report alone proves success.
Active scan uses the bundled rules at Low attack strength, two threads and a
25 ms delay per thread (up to about 80 requests/second before response latency).
The whole active scan has a ten-minute limit; per-rule truncation is disabled.
This changes scan effort, not the central gate's finding/severity policy.

`zap` uses policy `monitor`, `allow_partial=false`. Findings are warnings in the
central gate; execution, import, timeout, report and cleanup failures block.
`finding_count` counts distinct `(pluginid, alertRef)` alert groups for the target,
not instances, requests or CVEs. Only the minimal v2 summary is uploaded, even
when the repository is private. No automatic native report, request, response,
payload or raw log upload is permitted.

## Local execution and cleanup

Use the same commands as the workflow with a fresh directory prepared by
`security-reports.sh prepare zap` and the usual `RUNNER_TEMP`, `GITHUB_ENV`,
`GITHUB_RUN_ID`, `GITHUB_RUN_ATTEMPT`, `GITHUB_SHA` environment. Then run
`python3 .github/scripts/security-zap.py scan`, publish using
`security-report.py zap "$REPORT_DIR"`, and always run
`python3 .github/scripts/security-zap.py cleanup`. Use a trusted checkout only.
For private triage, reproduce locally with the pinned image and inspect
`$REPORT_DIR/raw/report.json` after `scan` and before `cleanup`. The disposable
stack is already removed at that point. Public CI deliberately keeps only the
count; it does not retain payloads for later diagnosis.

Resource names derive from the fresh report directory. Each execution owns its
image, volume and networks. The scan uses `finally` cleanup on success/failure
and SIGTERM/SIGINT; the workflow repeats cleanup with `always()`. Cleanup calls
Compose down with volumes, removes only the owned application image, checks all
project-labelled containers/networks/volumes are absent, then removes raw files.
Docker/permission errors are failures, not evidence that resources are absent.
There is no global prune. Shared pulled images are retained.

SIGKILL, host failure or loss of the runner can prevent cleanup. Inspect resources
by the exact `com.docker.compose.project=dast-...` label and recover that execution
using its private runtime file. Never delete another run's resources. Raw files
are sensitive and temporary; do not attach them to public issues or artifacts.
