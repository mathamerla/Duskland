"""Reject absent, incompatible or expired vulnerability DB metadata, without logging it."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys


def validate(path, now=None):
    now = now or datetime.now(timezone.utc)
    metadata = json.loads(Path(path).read_text())
    if type(metadata.get('Version')) is not int or metadata['Version'] != 2:
        raise ValueError('Invalid DB schema')
    dates = [datetime.fromisoformat(metadata[k].replace('Z', '+00:00'))
             for k in ('UpdatedAt', 'NextUpdate', 'DownloadedAt')]
    updated, next_update, downloaded = dates
    if not all(d.tzinfo is not None for d in dates):
        raise ValueError('Missing timezone')
    if not (updated < next_update and updated <= now + timedelta(minutes=5)
            and downloaded <= now + timedelta(minutes=5) and next_update > now):
        raise ValueError('Expired or inconsistent DB')


if __name__ == '__main__':
    try:
        validate(sys.argv[1])
    except Exception:
        print('::error::Vulnerability database metadata is missing, invalid or expired.')
        sys.exit(1)
