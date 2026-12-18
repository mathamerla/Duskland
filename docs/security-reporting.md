# Actionable security reports (SEC-09)

Each scanner job appends a severity overview and up to 50 finding groups to its GitHub
Actions Job Summary. Download that job's `security-<scanner>-<run>-<attempt>`
artifact and open `<scanner>-findings.html` locally for every instance. JSON and
Markdown versions accompany it. Artifacts expire after 14 days. No SSH is
required. HTML has no scripts or external resources; scanner content is escaped.

Reports include source-provided names, locations, severity, descriptions,
recommendations and references. ZAP includes every rule, confidence, HTTP method,
endpoint, parameter and redacted evidence. Repeated alerts remain individually
inspectable. NuGet and Trivy include package versions and advisories; fixed
versions appear when supplied. Missing fields read `Not provided`; severity is
`UNKNOWN` when the source supplies none. Semgrep severity labels retain their
native meaning. Gitleaks does not supply severity, so it remains `UNKNOWN`.
Groups are ordered by severity before applying the summary limit. Repeated rules
with the same severity, package/version and confidence share a group; HTML lets
you expand each group to inspect every instance. JSON retains every instance.
Instance counts are not unique vulnerabilities or CVEs; the machine v2 counter
keeps its existing scanner-specific semantics.

Only selected fields are projected. Gitleaks Secret/Match, authors, arbitrary
fields, Semgrep code snippets, ZAP attacks, response bodies, raw logs, environment
and runtime dumps are excluded. Known Gitleaks secret values are removed even
when repeated in a path or description. Credential assignments (including compound names such as `access_token`,
`refreshToken` and `client_secret`), authorization
and cookie headers, private keys, common token forms, URL credentials and email
addresses are redacted. All ZAP query values are hidden while retaining the path
and parameter names; values of sensitive parameters are removed from repeated
text and evidence too. Redaction uses patterns and scanner-designated secrets;
it cannot identify every arbitrary unlabelled secret or all personal data.
Use disposable test data in DAST and review new report fields before exposing them.

`completed`, `partial` and `execution_failed` distinguish execution state from
findings; zero findings in a failed report is not a clean scan. Invalid reports
still disable upload. Missing reports remain failures in aggregation and gate.
The existing `<scanner>.json` v2 contract and gate policy are unchanged.
The aggregator ignores the separate `*-findings.json` presentation files.

This supersedes earlier minimal-public-report and ZAP four-rule allowlist
instructions. Repository permissions, scan isolation, native private ZAP archive,
its retention and resource cleanup remain unchanged. The private archive is still
useful for restricted raw diagnostics; historical entries are not removed here.

Validation: Python security suite covers all five projections, unknown ZAP rules,
multiple instances, secret redaction, HTML/Markdown injection, execution state and
v2 compatibility. Before closing remote acceptance, run a trusted workflow dispatch
on this branch, inspect all five HTML/JSON artifacts and Job Summaries, verify no
synthetic credentials appear, and check gate plus DAST cleanup. This local change
does not itself prove runner execution or completeness of redaction on live data.
