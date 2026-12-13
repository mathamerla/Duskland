"""Read the config identity from a single tagged Docker archive without extracting it.

Docker with the containerd store may expose an OCI index ID through inspect .Id;
Trivy Metadata.ImageID identifies the image config instead.
"""
import hashlib
import json
from pathlib import Path
import sys
import tarfile


def config_identity(archive, tag):
    with tarfile.open(archive, 'r') as stream:
        manifest = stream.getmember('manifest.json')
        if not manifest.isfile() or manifest.size > 65536:
            raise ValueError('Invalid manifest')
        entries = json.load(stream.extractfile(manifest))
        if not isinstance(entries, list) or len(entries) != 1 or entries[0].get('RepoTags') != [tag]:
            raise ValueError('Unexpected image selection')
        config = stream.getmember(entries[0]['Config'])
        if not config.isfile() or config.size > 16 * 1024 * 1024:
            raise ValueError('Invalid image config')
        content = stream.extractfile(config).read()
        parsed = json.loads(content)
        if parsed.get('os') != 'linux' or parsed.get('architecture') != 'amd64':
            raise ValueError('Unexpected platform')
        return 'sha256:' + hashlib.sha256(content).hexdigest()


if __name__ == '__main__':
    try:
        Path(sys.argv[3]).write_text(config_identity(sys.argv[1], sys.argv[2]) + '\n')
    except Exception:
        print('::error::Image archive identity is missing or invalid.')
        sys.exit(1)
