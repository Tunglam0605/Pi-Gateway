"""Build a portable Pi archive with Linux permissions, independent of Windows ACLs."""
from pathlib import Path
import re
import sys
import tarfile


def build(output):
    root = Path(__file__).resolve().parents[1]
    inputs = ('gateway', 'agvctl2', 'tools', 'systemd', 'web-assets', 'channel-manifests',
              'docs', 'gatewayd.py', 'webui.py', 'gateway.yaml',
              'requirements-gateway.txt', 'README.md')
    with tarfile.open(output, 'w:gz', format=tarfile.USTAR_FORMAT) as archive:
        for name in inputs:
            source = root / name
            paths = sorted(source.rglob('*')) if source.is_dir() else [source]
            for path in paths:
                if not path.is_file() or path.is_symlink():
                    continue
                if ('__pycache__' in path.parts or path.suffix == '.pyc'
                        or path.name == 'AGENTS.md' or re.search(r' \(\d+\)\.', path.name)):
                    continue
                info = archive.gettarinfo(str(path), path.relative_to(root).as_posix())
                info.uid = info.gid = 0
                info.uname = info.gname = 'root'
                info.mode = 0o755 if path.suffix == '.sh' else 0o644
                with path.open('rb') as stream:
                    archive.addfile(info, stream)


if __name__ == '__main__':
    build(sys.argv[1])
