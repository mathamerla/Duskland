"""Private DAST archive. Never copy runtime, environment or scanner logs."""
import fcntl
import html
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import time

RETENTION_SECONDS = 14 * 86400
MAX_BYTES = 512 * 1024 * 1024
ENTRY = re.compile(r'[1-9][0-9]*-[1-9][0-9]*-[0-9a-f]{40}')


def secure_directory(path):
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise ValueError('Unsafe archive directory')


def archive(raw, identity, root, status=None):
    root = Path(root)
    if not root.is_absolute() or root.is_symlink():
        raise ValueError('Unsafe archive path')
    resolved = root.resolve()
    if resolved.is_relative_to(Path(__file__).resolve().parents[2]):
        raise ValueError('Archive inside checkout')
    for key in ('RUNNER_TEMP', 'GITHUB_WORKSPACE'):
        if os.environ.get(key) and resolved.is_relative_to(Path(os.environ[key]).resolve()):
            raise ValueError('Archive inside ephemeral directory')
    name = f"{identity['run_id']}-{identity['run_attempt']}-{identity['commit_sha']}"
    if not ENTRY.fullmatch(name):
        raise ValueError('Invalid archive identity')
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    secure_directory(root)
    # Lock creation must never follow a pre-existing symlink.
    fd = os.open(root / '.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w') as lock:
        lock_info = os.fstat(lock.fileno())
        if (lock_info.st_uid != os.getuid() or not stat.S_ISREG(lock_info.st_mode)
                or stat.S_IMODE(lock_info.st_mode) != 0o600):
            raise ValueError('Unsafe archive lock')
        fcntl.flock(lock, fcntl.LOCK_EX)
        entries = []
        for entry in root.iterdir():
            if entry.name == '.lock':
                continue
            if not ENTRY.fullmatch(entry.name):
                # Interrupted writes consume capacity: require explicit recovery.
                raise ValueError('Unexpected archive entry')
            secure_directory(entry)
            files = list(entry.iterdir())
            if any(p.is_symlink() or not p.is_file() for p in files):
                raise ValueError('Unsafe archive entry')
            size = sum(p.stat().st_size for p in files)
            if time.time() - entry.stat().st_mtime >= RETENTION_SECONDS:
                shutil.rmtree(entry)
            else:
                entries.append((entry, size))
        source = raw / 'zap/report.json'
        if source.is_symlink() or not source.is_file() or source.stat().st_size > MAX_BYTES // 8:
            raise ValueError('Missing or oversized native report')
        content = source.read_text()
        json.loads(content)  # Partial/invalid JSON must never be presented as a report.
        document = '<!doctype html><meta charset="utf-8"><title>Private DAST report</title><pre>' + html.escape(content) + '</pre>'
        payloads = {'report.json': content, 'report.html': document,
                    'identity.json': json.dumps(identity),
                    'status.json': json.dumps(status or {
                        'worker_completed': False, 'cleanup_completed': False,
                        'completion_record_saved': False, 'failure_stage': 'unknown'})}
        size = sum(len(v.encode()) for v in payloads.values())
        if size > MAX_BYTES:
            raise ValueError('Archive capacity exceeded')
        # Never evict another run to make room: provision capacity or wait for expiry.
        if sum(s for _, s in entries) + size > MAX_BYTES or shutil.disk_usage(root).free < size + 16 * 1024 * 1024:
            raise ValueError('Archive capacity exceeded')
        destination = root / name
        if destination.exists():
            raise ValueError('Archive already exists')
        temporary = Path(tempfile.mkdtemp(prefix='.pending-', dir=root))
        try:
            for filename, value in payloads.items():
                target = temporary / filename
                descriptor = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                with os.fdopen(descriptor, 'w') as stream:
                    stream.write(value)
                    stream.flush()
                    os.fsync(stream.fileno())
            temporary.rename(destination)
        finally:
            if temporary.exists():
                shutil.rmtree(temporary)
