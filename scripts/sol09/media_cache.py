"""Verified scoped checkpoints for media produced by the existing renderer and mixer."""
import fcntl
import hashlib
import json
from pathlib import Path
import shutil
import tempfile

from app.content.sol06.store import digest


def checksum(path):
    with path.open('rb') as handle:
        return hashlib.file_digest(handle, 'sha256').hexdigest()


def implementation(root, *directories):
    return {str(p.relative_to(root)): checksum(p)
            for directory in directories for p in sorted((root / directory).iterdir())
            if p.suffix in ('.mjs', '.py', '.html') and not p.name.startswith(('.', '_baseline'))}


class MediaCache:
    def __init__(self, root, tenant, project):
        self.scope = Path(root) / digest([tenant, project])

    def materialize(self, kind, inputs, destination, required, produce):
        key = digest([kind, inputs])
        root = self.scope / kind
        root.mkdir(parents=True, exist_ok=True)
        record = root / key
        with (root / (key + '.lock')).open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            manifest = record / 'checkpoint.json'
            files = json.loads(manifest.read_text()) if manifest.is_file() else {}
            hit = required <= files.keys() and all((record / name).is_file() and
                                                    checksum(record / name) == value
                                                    for name,value in files.items())
            if hit:
                for name in files:
                    shutil.copyfile(record / name, destination / name)
            else:
                artifacts = produce()
                if not required <= artifacts:
                    raise ValueError(f'Incomplete {kind} checkpoint')
                with tempfile.TemporaryDirectory(dir=root) as temp:
                    staged = Path(temp) / 'record'
                    staged.mkdir()
                    for name in artifacts:
                        shutil.copyfile(destination / name, staged / name)
                    files = {name:checksum(staged / name) for name in sorted(artifacts)}
                    (staged / 'checkpoint.json').write_text(json.dumps(files,sort_keys=True))
                    if record.exists():
                        shutil.rmtree(record)
                    staged.rename(record)
        return {'key':key,'executed':not hit,'artifacts':files}
