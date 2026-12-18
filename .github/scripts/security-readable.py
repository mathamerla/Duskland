"""SEC-09: projected, redacted reports; never publish native logs or secret matches."""
import collections
import html
import json
import re
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode

SENSITIVE = r'(?:password|passwd|pwd|token|secret|api[_-]?key|authorization|cookie|credential|session|access[_-]?key|private[_-]?key)'
# Match the entire identifier: a word boundary before 'token' misses access_token,
# refreshToken and client-secret. Keep the original name and redact only its value.
SENSITIVE_NAME = r'[A-Za-z0-9_-]*' + SENSITIVE + r'[A-Za-z0-9_-]*'
SEVERITY_ORDER = {name: index for index, name in enumerate(
    ('CRITICAL', 'HIGH', 'ERROR', 'MEDIUM', 'WARNING', 'LOW', 'INFORMATIONAL', 'INFO', 'UNKNOWN'))}


def grouped_findings(rows):
    groups = {}
    for row in rows:
        # Package/version and confidence distinguish findings needing different triage.
        key = tuple(str(row.get(k, '')) for k in
                    ('severity', 'rule', 'title', 'package', 'installed_version', 'fixed_version', 'confidence'))
        groups.setdefault(key, []).append(row)
    return sorted(groups.values(), key=lambda group: (
        SEVERITY_ORDER.get(str(group[0]['severity']).upper(), len(SEVERITY_ORDER)),
        str(group[0]['rule']), str(group[0].get('package', '')), str(group[0]['title'])))


def redact(value, secrets=()):
    text = str(value if value is not None else 'Not provided')
    for secret in sorted(set(secrets), key=len, reverse=True):
        if secret:
            text = text.replace(secret, '[REDACTED]')
    text = re.sub(r'-----BEGIN [^-]*PRIVATE KEY-----.*?-----END [^-]*PRIVATE KEY-----', '[REDACTED]', text, flags=re.S)
    text = re.sub(r'(?im)\b(?:Authorization|Cookie|Set-Cookie)\s*:[^\r\n]*', '[REDACTED HEADER]', text)
    text = re.sub(r'(?i)\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]+', '[REDACTED]', text)
    text = re.sub(r'(?i)(["\']?\b' + SENSITIVE_NAME + r'["\']?\s*[:=]\s*)(?:"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|[^\s&,;<>]+)', r'\1[REDACTED]', text)
    text = re.sub(r'(?i)(https?://)[^/@\s]+:[^/@\s]+@', r'\1[REDACTED]@', text)
    text = re.sub(r'\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b', '[REDACTED EMAIL]', text)
    text = re.sub(r'\b(?:gh[pousr]_[A-Za-z0-9_]+|github_pat_[A-Za-z0-9_]+|AKIA[A-Z0-9]{16}|eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+)\b', '[REDACTED]', text)
    return text


def findings(scanner, report):
    rows = []
    def add(rule, title, severity, location, description=None, recommendation=None, references=None, **extra):
        rows.append(dict(rule=rule, title=title, severity=severity or 'UNKNOWN', location=location,
                         description=description, recommendation=recommendation, references=references, **extra))
    if scanner == 'sast':
        for item in report['results']:
            extra = item.get('extra', {}); meta = extra.get('metadata', {})
            add(item['check_id'], meta.get('shortDescription', item['check_id']), extra.get('severity'),
                f"{item.get('path', 'Not provided')}:{item.get('start', {}).get('line', '?')}",
                extra.get('message'), extra.get('fix') or meta.get('recommendation'), meta.get('references'))
    elif scanner == 'secrets':
        for item in report:
            add(item['RuleID'], item.get('Description', item['RuleID']), 'UNKNOWN',
                f"{item['File']}:{item['StartLine']}",
                recommendation='Revoke or rotate the credential; remove it from code and review its history.',
                commit=item.get('Commit'))
    elif scanner == 'sca':
        for project in report['projects']:
            for framework in project.get('frameworks', []):
                for kind in ('topLevelPackages', 'transitivePackages'):
                    for package in framework.get(kind, []):
                        for vuln in package['vulnerabilities']:
                            add(vuln['advisoryurl'], package['id'], vuln['severity'], project['path'],
                                references=[vuln['advisoryurl']], installed_version=package.get('resolvedVersion'),
                                framework=framework['framework'], dependency=kind)
    elif scanner == 'trivy':
        for result in report['Results']:
            for item in result.get('Vulnerabilities', []):
                add(item['VulnerabilityID'], item.get('Title', item['VulnerabilityID']), item['Severity'],
                    result['Target'], item.get('Description'),
                    'Upgrade to ' + item['FixedVersion'] if item.get('FixedVersion') else None,
                    item.get('References'), package=item['PkgName'], installed_version=item['InstalledVersion'],
                    fixed_version=item.get('FixedVersion'))
    elif scanner == 'zap':
        for alert in report['site'][0]['alerts']:
            risk = {'0':'INFORMATIONAL', '1':'LOW', '2':'MEDIUM', '3':'HIGH'}[str(alert['riskcode'])]
            confidence = {'0':'False positive', '1':'Low', '2':'Medium', '3':'High', '4':'Confirmed'}[str(alert['confidence'])]
            for instance in alert['instances']:
                # Query values are test inputs, not locations: redact all, including unlabelled credentials.
                url = urlsplit(instance['uri'])
                uri = urlunsplit((url.scheme, url.netloc, url.path,
                    urlencode([(k, '[REDACTED]') for k, _ in parse_qsl(url.query, keep_blank_values=True)]), ''))
                parameter = instance.get('param', '')
                evidence = '[REDACTED]' if re.search(SENSITIVE, parameter, re.I) else instance.get('evidence')
                add(alert['pluginid'], alert.get('name', alert.get('alert', alert['pluginid'])), risk,
                    uri, alert.get('desc'), alert.get('solution'), alert.get('reference'),
                    confidence=confidence, method=instance.get('method'), parameter=parameter, evidence=evidence)
    return rows


def publish(scanner, report, directory, identity, status):
    secrets = [str(i[k]) for i in report for k in ('Secret', 'Match') if i.get(k)] if scanner == 'secrets' else []
    if scanner == 'zap':
        # Remove sensitive parameter values wherever the scanner repeats them.
        for alert in report['site'][0]['alerts']:
            for instance in alert['instances']:
                url = urlsplit(instance['uri'])
                secrets.extend(v for k, v in parse_qsl(url.query, keep_blank_values=True)
                               if re.search(SENSITIVE, k, re.I) and v)
                if re.search(SENSITIVE, instance.get('param', ''), re.I):
                    secrets.extend(str(instance[k]) for k in ('evidence', 'attack') if instance.get(k))
    rows = findings(scanner, report)
    # Redact every projected string, including names, paths, references and nested values.
    def clean(value):
        if isinstance(value, dict): return {k: clean(v) for k, v in value.items()}
        if isinstance(value, list): return [clean(v) for v in value]
        return redact(value, secrets) if isinstance(value, str) else value
    rows = clean(rows)
    counts = dict(collections.Counter(str(r['severity']).upper() for r in rows))
    payload = dict(schema_version=1, **identity, scanner=scanner, status=status,
                   instance_count=len(rows), severity_counts=counts, findings=rows)
    stem = directory / f'{scanner}-findings'
    stem.with_suffix('.json').write_text(json.dumps(payload, indent=2, allow_nan=False) + '\n')
    esc = lambda value: html.escape(str(value if value is not None else 'Not provided'), quote=True)
    overview = f'{scanner}: {status}; {len(rows)} instances; severity {counts}'
    groups = grouped_findings(rows)
    sections = []
    for group in groups:
        first = group[0]
        instances = []
        for row in group:
            fields = ''.join(f'<dt>{esc(k)}</dt><dd><pre>{esc(v)}</pre></dd>' for k, v in row.items())
            instances.append(f'<details><summary>{esc(row["location"])}</summary><dl>{fields}</dl></details>')
        sections.append(f'<details><summary>{esc(first["severity"])} — {esc(first["title"])} — {len(group)} instances</summary>' + ''.join(instances) + '</details>')
    stem.with_suffix('.html').write_text('<!doctype html><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'"><title>Security findings</title><style>body{font:16px sans-serif;max-width:1000px;margin:2em auto}pre{white-space:pre-wrap;overflow-wrap:anywhere}details{padding:1em;border-bottom:1px solid #bbb}</style><h1>' + esc(overview) + '</h1><p>' + esc(identity) + '</p>' + ''.join(sections))
    # HTML entities also neutralize Markdown, workflow commands, links and table delimiters.
    def md(value):
        return ''.join(f'&#{ord(c)};' if c in '\\`*_{}[]<>()#+!|&\r\n' else c for c in esc(value))
    lines = [f'### {scanner} findings', '', md(overview), '',
             f'Download security-{scanner} artifact and open {scanner}-findings.html for every instance.', '',
             '| Severity | Finding | Instances | Example location |', '| --- | --- | ---: | --- |']
    for group in groups[:50]:
        row = group[0]
        lines.append('| ' + ' | '.join((md(row['severity']), md(row['title']),
                                        str(len(group)), md(row['location']))) + ' |')
    if len(groups) > 50: lines += ['', f'{len(groups) - 50} further groups in the artifact.']
    markdown = '\n'.join(lines) + '\n'
    stem.with_suffix('.md').write_text(markdown)
    return markdown
