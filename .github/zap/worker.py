"""Runs inside ZAP, with no checkout, credentials or Docker socket.

API control stays on loopback. Seed requests traverse the local proxy so ZAP
has real, successful messages in addition to the OpenAPI importer templates.
"""
import json
import os
import re
from pathlib import Path
import socket
import sys
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import uuid

ROOT = Path('/zap/wrk')
TARGET = 'http://api:8080'
METHODS = {'get', 'post', 'patch', 'put', 'delete', 'head', 'options'}
CONTRACT = json.loads(Path(__file__).with_name('contract.json').read_text())
EXPECTED = {(method, path) for method, path, _ in CONTRACT['operations']}
GUID_PATTERN = '[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}'
OBSERVED = set()
direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
proxy = urllib.request.build_opener(urllib.request.ProxyHandler({'http': 'http://127.0.0.1:8090'}))


def require(value):
    if not value:
        raise ValueError('Incomplete DAST')


def control(component, kind, name, **parameters):
    url = f'http://127.0.0.1:8090/JSON/{component}/{kind}/{name}/?'
    with direct.open(url + urllib.parse.urlencode(parameters), timeout=15) as response:
        result = json.load(response)
    require('code' not in result)
    return result


def request(method, path, body=None, headers=None, expected=200, via_proxy=True):
    require(path.startswith('/') and not path.startswith('//'))
    payload = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(TARGET + path, data=payload, method=method,
                                 headers={'Content-Type': 'application/json', **(headers or {})})
    with (proxy if via_proxy else direct).open(req, timeout=15) as response:
        require(response.status == expected and response.url.startswith(TARGET + '/'))
        data = response.read()
        if via_proxy:
            actual_path = urllib.parse.urlsplit(path).path.rstrip('/')
            for operation in EXPECTED:
                pattern = re.sub(r'\\\{[^}]+\\\}', GUID_PATTERN, re.escape(operation[1]))
                if operation[0] == method and re.fullmatch(pattern, actual_path):
                    OBSERVED.add(operation)
        return (json.loads(data) if data and response.headers.get('Content-Type', '').startswith('application/json')
                else data), response.headers


def wait_ready():
    deadline = time.monotonic() + 90
    while True:
        try:
            control('core', 'view', 'version')
            request('GET', '/health', via_proxy=False)
            return
        except Exception:
            if time.monotonic() >= deadline:
                raise TimeoutError('Readiness timeout') from None
            time.sleep(2)


def validate_openapi(document):
    require(isinstance(document, dict) and document.get('openapi', '').startswith('3.'))
    def walk(value):
        if isinstance(value, dict):
            for key, child in value.items():
                if key == '$ref':
                    require(isinstance(child, str) and child.startswith('#/'))
                if key == 'servers':
                    require(isinstance(child, list) and all(s.get('url') in (TARGET, TARGET + '/', '/') for s in child))
                walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)
    walk(document)
    # Health is a readiness probe, not part of the business scan context.
    document.get('paths', {}).pop('/health', None)
    operations = {(method.upper(), path) for path, item in document.get('paths', {}).items()
                  for method in item if method in METHODS}
    require(operations == EXPECTED)
    require({(method.upper(), path, item.get('operationId'))
             for path, methods in document['paths'].items()
             for method, item in methods.items() if method in METHODS}
            == {tuple(item) for item in CONTRACT['operations']})
    return operations


def seed():
    store = str(uuid.UUID('aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'))
    products = f'/api/stores/{store}/products'
    inventory = f'/api/stores/{store}/inventory'
    _, headers = request('POST', products + '/', {'sku': 'DAST-001', 'name': 'DAST product', 'price': 10}, expected=201)
    location = urllib.parse.urlsplit(headers['Location'])
    require(not location.netloc or location.netloc == 'api:8080')
    product = str(uuid.UUID(location.path.rstrip('/').split('/')[-1]))
    pp, ip = products + '/' + product + '/', inventory + '/' + product
    request('GET', products + '/')
    request('GET', products + '/scroll/?pageSize=1')
    _, headers = request('GET', pp)
    request('PATCH', pp, {'name': 'DAST updated', 'price': 11}, {'If-Match': headers['ETag']}, 204)
    request('POST', inventory + '/?productId=' + product, {'quantity': 1000}, expected=201)
    _, headers = request('GET', ip + '/')
    request('PATCH', ip + '/quantity', {'quantity': 1000}, {'If-Match': headers['ETag']}, 204)
    request('POST', ip + '/add/', {'stockToAdd': 10}, expected=204)
    request('POST', ip + '/remove/', {'stockToRemove': 1}, expected=204)
    for action in ('confirm', 'release'):
        data, _ = request('POST', inventory + '/reservation?productId=' + product,
                          {'orderId': str(uuid.uuid4()), 'quantity': 1}, expected=201)
        rid = str(uuid.UUID(data['reservationId']))
        request('POST', inventory + f'/reservation/{rid}/{action}?productId={product}', expected=204)
    # Keep an active reservation for importer/active-scan templates.
    data, _ = request('POST', inventory + '/reservation?productId=' + product,
                      {'orderId': str(uuid.uuid4()), 'quantity': 1}, expected=201)
    return {'storeId': store, 'productId': product, 'reservationId': data['reservationId']}


def run():
    import yaml
    os.environ['no_proxy'] = ''
    os.environ['NO_PROXY'] = ''
    (ROOT / 'stage.txt').write_text('health')
    wait_ready()
    # No default route, DB DNS, external network or host gateway is permitted.
    routes = Path('/proc/net/route').read_text().splitlines()[1:]
    require(not any(line.split()[1] == '00000000' for line in routes))
    try:
        socket.getaddrinfo('postgres', 5432)
    except socket.gaierror:
        pass
    else:
        raise ValueError('DB visible to scanner')
    (ROOT / 'stage.txt').write_text('openapi')
    document, _ = request('GET', '/openapi/v1.json', via_proxy=False)
    operations = validate_openapi(document)
    OBSERVED.clear()
    (ROOT / 'stage.txt').write_text('seed')
    ids = seed()
    require(OBSERVED == operations)
    (ROOT / 'seed.json').write_text(json.dumps(ids))
    # These are disposable input examples, not modifications to the application schema.
    for item in document['paths'].values():
        for method, operation in item.items():
            if method not in METHODS:
                continue
            for parameter in operation.get('parameters', []):
                if parameter.get('name') in ids:
                    parameter['example'] = ids[parameter['name']]
                    parameter.setdefault('schema', {})['default'] = ids[parameter['name']]
    document['servers'] = [{'url': TARGET}]
    (ROOT / 'openapi.json').write_text(json.dumps(document))
    plan = yaml.safe_load((ROOT / 'plan.yaml').read_text())
    for job in plan['jobs']:
        if job['type'] == 'activeScan':
            job['parameters']['maxScanDurationInMins'] = CONTRACT['active_seconds'] // 60
        for test in job.get('tests', []):
            if test.get('statistic') == 'openapi.urls.added':
                test['value'] = len(EXPECTED)
    # JSON is a YAML subset, avoiding interpolation/escaping of generated input.
    (ROOT / 'runtime-plan.yaml').write_text(json.dumps(plan))
    started = time.monotonic()
    (ROOT / 'stage.txt').write_text('af')
    plan_id = control('automation', 'action', 'runPlan', filePath='/zap/wrk/runtime-plan.yaml')['planId']
    progress = wait_plan(plan_id, started)
    (ROOT / 'stage.txt').write_text('validation')
    scans = control('ascan', 'view', 'scans')['scans']
    require(int(control('pscan', 'view', 'recordsToScan')['recordsToScan']) == 0)
    statistics = control('stats', 'view', 'stats')
    validate_active_completion(scans, statistics)
    require(int(statistics.get('openapi.urls.added', 0)) >= len(EXPECTED))
    require(int(statistics.get('stats.ascan.urls', 0)) > 0)
    for job, count in [('passiveScan-config', 1), ('openapi', 1), ('passiveScan-wait', 2),
                       ('activeScan', 1), ('report', 1)]:
        require(int(statistics.get(f'stats.auto.job.{job}.run', 0)) == count)
    require((ROOT / 'report.json').is_file())
    elapsed = time.monotonic() - started
    require(elapsed < CONTRACT['plan_seconds'])
    identity = json.loads((ROOT / 'identity.json').read_text())
    evidence = {**identity, 'target': TARGET, 'operations': len(operations), 'seed_completed': True,
                'plan': progress, 'active_scans': scans, 'passive_remaining': 0,
                'statistics': statistics, 'operation_contract': CONTRACT['operations'],
                'plan_elapsed_seconds': elapsed}
    (ROOT / 'completion.json').write_text(json.dumps(evidence))


def wait_plan(plan_id, started):
    while True:
        progress = control('automation', 'view', 'planProgress', planId=plan_id)
        (ROOT / 'progress.json').write_text(json.dumps(progress))
        require(not progress.get('error') and not progress.get('warn'))
        if time.monotonic() - started >= CONTRACT['plan_seconds']:
            control('automation', 'action', 'stopPlan', planId=plan_id)
            raise TimeoutError('Plan timeout')
        if progress.get('finished'):
            return progress
        time.sleep(2)


def validate_active_completion(scans, statistics):
    require(bool(scans) and all(s.get('state') == 'FINISHED' and str(s['progress']) == '100' for s in scans))
    require(int(statistics.get('stats.ascan.stopped', 0)) == 0)
    require(0 < int(statistics['stats.ascan.time']) < CONTRACT['active_seconds'] * 1000)


if __name__ == '__main__':
    try:
        run()
    except Exception:
        (ROOT / 'worker-error.log').write_text(traceback.format_exc())
        print('DAST environment, coverage or execution validation failed; raw diagnostics withheld.')
        sys.exit(1)
