"""Host-side disposable DAST orchestration. Never print subprocess output/config."""
import importlib.util
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
CONTRACT = json.loads((ROOT / '.github/zap/contract.json').read_text())
# Resolved and verified against the publisher during implementation.
ZAP_IMAGE = 'ghcr.io/zaproxy/zaproxy:stable@sha256:d0fa70b1d435b883ed66ab97f8b50a5406dc75e9fbaeef80a8884293c8f9437c'


def require(value):
    if not value:
        raise ValueError('Unsafe DAST configuration')


def normalized_version(value):
    # Distribution/build suffixes are accepted but never echoed to public logs.
    match = re.fullmatch(r'v?([0-9]+)\.([0-9]+)\.([0-9]+)(?:[-+][0-9A-Za-z][0-9A-Za-z.+~-]*)?', value.strip())
    require(match is not None)
    return tuple(int(part) for part in match.groups())


def log_version(component, value, minimum):
    version = normalized_version(value)
    require(version >= minimum)
    print('DAST ' + component + '_version=' + '.'.join(map(str, version)), flush=True)


def command(args, env=None, timeout=120):
    result = subprocess.run(args, env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, timeout=timeout)
    if result.returncode:
        with (Path(os.environ['REPORT_DIR']) / 'raw/diagnostic.log').open('ab') as stream:
            stream.write(result.stdout + result.stderr)
    result.check_returncode()
    return result.stdout.decode()


def context():
    directory = Path(os.environ['REPORT_DIR']).resolve()
    require(directory.parent == Path(os.environ['RUNNER_TEMP']).resolve())
    require(re.fullmatch(r'security-zap-[0-9]+-[0-9]+\.[A-Za-z0-9_-]+', directory.name))
    project = 'dast-' + hashlib.sha256(str(directory).encode()).hexdigest()[:20]
    return directory, project


def compose(env, project, *args, timeout=120):
    return command(['docker', 'compose', '-p', project, '-f', str(ROOT / 'compose.yaml'),
                    '-f', str(ROOT / 'compose.dast.yaml'), *args], env, timeout)


def validate_config(config, project, work):
    services = config['services']
    require(set(services) == {'api', 'postgres', 'migrate', 'zap'})
    require(all(services[name]['image'] == 'duskland-local:' + project for name in ('api', 'migrate')))
    require(services['zap']['image'] == ZAP_IMAGE)
    memberships = {'api': {'application', 'scan'}, 'postgres': {'application'},
                   'migrate': {'application'}, 'zap': {'scan'}}
    require(set(config['networks']) == {'application', 'scan'})
    for network in config['networks'].values():
        require(network.get('internal') is True and not network.get('external'))
        require(network['driver_opts']['com.docker.network.bridge.gateway_mode_ipv4'] == 'isolated')
    for name, service in services.items():
        require(not service.get('ports') and not service.get('network_mode'))
        require(set(service['networks']) == memberships[name])
        require(not service.get('privileged') and not service.get('extra_hosts'))
        mounts = service.get('volumes', [])
        require(len(mounts) == (1 if name in ('postgres', 'zap') else 0))
        for mount in mounts:
            require((name == 'postgres' and mount['type'] == 'volume' and mount['source'] == 'postgres-data')
                    or (name == 'zap' and mount['type'] == 'bind' and mount['target'] == '/zap/wrk'
                        and mount['source'] == str(work)))
    require(set(config['volumes']) == {'postgres-data'} and not config['volumes']['postgres-data'].get('external'))
    require(config['volumes']['postgres-data']['name'] == project + '_postgres-data')


def cleanup(directory, project):
    runtime = directory / 'raw/runtime.json'
    failures = []
    def attempt(label, action):
        try:
            return action()
        except Exception:
            failures.append(label)
            return None
    # Even failures before saving the config must check for orphaned resources.
    if runtime.exists():
        def runtime_environment():
            values = json.loads(runtime.read_text())
            require(isinstance(values, dict) and all(isinstance(k, str) and isinstance(v, str)
                                                   for k, v in values.items()))
            return {**os.environ, **values}
        env = attempt('runtime_invalid', runtime_environment)
        if env is not None:
            attempt('compose_down_failed', lambda: compose(env, project, 'down', '--volumes', '--remove-orphans', timeout=90))
            # The tag is derived independently; never delete an arbitrary runtime-file image.
            image = 'duskland-local:' + project
            images = attempt('image_lookup_failed', lambda: command(['docker', 'image', 'ls', '-q', image], timeout=30))
            if images and images.strip():
                attempt('image_removal_failed', lambda: command(['docker', 'image', 'rm', image], timeout=30))
    for resource, fields in (('container', ['ls', '-aq']), ('network', ['ls', '-q']), ('volume', ['ls', '-q'])):
        result = attempt(resource + '_lookup_failed', lambda: command(
            ['docker', resource, *fields, '--filter', f'label=com.docker.compose.project={project}'], timeout=30))
        if result and result.strip():
            failures.append(resource + '_remaining')
    if failures:
        for failure in failures:
            print('::error::DAST reason=cleanup_' + failure, flush=True)
        # Keep runtime/credentials and diagnostics for recovery; no raw output is emitted.
        (directory / 'raw/cleanup-status.json').write_text(json.dumps({'failures': failures}))
        raise RuntimeError('DAST cleanup incomplete')


def preflight(directory):
    endpoint = os.environ.get('DOCKER_HOST') or command(
        ['docker', 'context', 'inspect', '--format', '{{.Endpoints.docker.Host}}'], timeout=30).strip()
    require(endpoint.startswith('unix://'))
    rows = command(['docker', 'image', 'ls', '--digests', '--format', '{{json .}}',
                    ZAP_IMAGE.split(':stable@')[0]], timeout=30).splitlines()
    cached = any(json.loads(row).get('Digest') == ZAP_IMAGE.split('@')[1] for row in rows)
    info = json.loads(command(['docker', 'info', '--format', '{{json .}}'], timeout=30))
    # This workflow requires a local daemon: runner filesystem measurements must
    # refer to Docker's actual storage, not merely the checkout's filesystem.
    docker_free = shutil.disk_usage(info['DockerRootDir']).free
    temp_free = shutil.disk_usage(directory).free
    minimum = CONTRACT['warm_free_bytes' if cached else 'cold_free_bytes']
    result = {'image_cached': cached, 'docker_free_bytes': docker_free,
              'runner_temp_free_bytes': temp_free, 'required_docker_free_bytes': minimum,
              'server_version': info['ServerVersion']}
    (directory / 'raw/preflight.json').write_text(json.dumps(result))
    print('DAST storage docker_available_bytes=' + str(docker_free)
          + ' docker_required_bytes=' + str(minimum)
          + ' temp_available_bytes=' + str(temp_free)
          + ' temp_required_bytes=' + str(CONTRACT['warm_free_bytes']), flush=True)
    log_version('engine', info['ServerVersion'], (28, 0, 0))
    require(docker_free >= minimum and temp_free >= CONTRACT['warm_free_bytes'])
    return result


def scan():
    directory, project = context()
    raw = directory / 'raw'
    work = raw / 'zap'
    work.mkdir(mode=0o700)
    identity = {key: os.environ[value] for key, value in
                (('run_id', 'GITHUB_RUN_ID'), ('run_attempt', 'GITHUB_RUN_ATTEMPT'), ('commit_sha', 'GITHUB_SHA'))}
    env_values = {'DUSKLAND_DB_PASSWORD': secrets.token_hex(24), 'DUSKLAND_IMAGE_TAG': project,
                  'DUSKLAND_IMAGE_TAG_FULL': 'duskland-local:' + project,
                  'DUSKLAND_ZAP_IMAGE': ZAP_IMAGE, 'DUSKLAND_ZAP_WORK': str(work),
                  'DUSKLAND_SCAN_UID': str(os.getuid()), 'DUSKLAND_SCAN_GID': str(os.getgid())}
    (raw / 'runtime.json').write_text(json.dumps(env_values))
    os.chmod(raw / 'runtime.json', 0o600)
    env = {**os.environ, **env_values}
    for source in ('worker.py', 'plan.yaml', 'contract.json'):
        shutil.copyfile(ROOT / '.github/zap' / source, work / source)
    (work / 'identity.json').write_text(json.dumps(identity))
    code = 1
    stage = 'engine'
    def progress(value):
        nonlocal stage
        stage = value
        print('DAST stage=' + stage, flush=True)
    try:
        progress('engine')
        log_version('engine', command(['docker', 'version', '--format', '{{.Server.Version}}']), (28, 0, 0))
        progress('compose')
        log_version('compose', command(['docker', 'compose', 'version', '--short']), (2, 24, 4))
        progress('model')
        config = json.loads(compose(env, project, 'config', '--format', 'json'))
        validate_config(config, project, work)
        progress('storage')
        readiness = preflight(directory)
        progress('pull')
        pull_started = time.monotonic()
        command(['docker', 'pull', ZAP_IMAGE], timeout=CONTRACT['pull_seconds'])
        readiness['pull_elapsed_seconds'] = time.monotonic() - pull_started
        (raw / 'preflight.json').write_text(json.dumps(readiness))
        compose(env, project, 'pull', 'postgres', timeout=300)
        progress('build')
        compose(env, project, 'build', 'api', timeout=600)
        image_id = command(['docker', 'image', 'inspect', env_values['DUSKLAND_IMAGE_TAG_FULL'],
                            '--format', '{{.Id}}']).strip()
        progress('start_migrate_health')
        compose(env, project, 'up', '-d', 'api', 'zap', timeout=180)
        # Inspect actual resources rather than trusting only the merged model.
        for service in ('api', 'postgres', 'migrate', 'zap'):
            cid = compose(env, project, 'ps', '-aq', service).strip()
            info = json.loads(command(['docker', 'inspect', cid]))[0]
            require(not info['HostConfig']['PortBindings'])
            if service in ('api', 'migrate'):
                require(info['Image'] == image_id)
            require(set(info['NetworkSettings']['Networks']) ==
                    {project + '_' + n for n in config['services'][service]['networks']})
        for network in ('application', 'scan'):
            info = json.loads(command(['docker', 'network', 'inspect', project + '_' + network]))[0]
            require(info['Internal'] and info['Options']['com.docker.network.bridge.gateway_mode_ipv4'] == 'isolated')
        progress('seed_af_validation')
        compose(env, project, 'exec', '-T', 'zap', 'python3', '/zap/wrk/worker.py', timeout=CONTRACT['worker_seconds'])
        code = 0
    except Exception:
        if stage == 'seed_af_validation':
            try:
                worker_stage = (work / 'stage.txt').read_text()
                if worker_stage in ('health', 'openapi', 'seed', 'af', 'validation'):
                    stage = worker_stage
            except OSError:
                pass
        try:
            (raw / 'scanner.log').write_text(compose(env, project, 'logs', '--no-color', timeout=15))
        except Exception:
            pass
        print('::error::DAST reason=' + stage + '_failed')
    finally:
        worker_completed = code == 0
        failure_stage = None if worker_completed else stage
        cleanup_completed = False
        try:
            progress('cleanup')
            cleanup(directory, project)
            cleanup_completed = True
            if code == 0:
                evidence = json.loads((work / 'completion.json').read_text())
                evidence['cleanup_completed'] = True
                (raw / 'completion.json').write_text(json.dumps(evidence))
                shutil.copyfile(work / 'report.json', raw / 'report.json')
        except Exception:
            code = 1
            print('::error::DAST cleanup or completion validation failed.')
        try:
            if (work / 'report.json').exists():
                progress('archive')
                spec = importlib.util.spec_from_file_location('zap_archive', ROOT / '.github/scripts/security-zap-archive.py')
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                module.archive(raw, identity, os.environ.get('DAST_PRIVATE_REPORT_ROOT',
                               str(Path.home() / '.local/state/duskland-dast-reports')),
                               status={'worker_completed': worker_completed,
                                       'cleanup_completed': cleanup_completed,
                                       'completion_record_saved': (raw / 'completion.json').is_file(),
                                       'failure_stage': failure_stage})
            elif code == 0:
                raise ValueError('Missing report')
        except Exception:
            code = 1
            print('::error::DAST reason=archive_failed')
        (raw / 'exit-code').write_text(str(code))
    return code


def interrupted(_signal, _frame):
    raise RuntimeError('DAST interrupted')


if __name__ == '__main__':
    os.umask(0o077)
    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGINT, interrupted)
    try:
        if sys.argv[1] == 'scan':
            sys.exit(scan())
        elif sys.argv[1] == 'cleanup':
            directory, project = context()
            cleanup(directory, project)
            shutil.rmtree(directory)
        else:
            raise ValueError('Unknown action')
    except Exception:
        print('::error::DAST operation failed; diagnostic contents withheld.')
        sys.exit(1)
