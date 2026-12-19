"""Private atomic file and process-lock primitives shared by content pipelines."""
from __future__ import annotations

import fcntl
import os
from pathlib import Path
from uuid import uuid4


def atomic_write(directory: Path, path: Path, data: bytes) -> None:
    temporary = directory / ('.part-' + uuid4().hex)
    descriptor = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(descriptor, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        temporary.unlink(missing_ok=True)


class DirectoryLock:
    def __init__(self, path: Path, *, error=RuntimeError):
        self.path = path
        self.error = error
        self.descriptor = None

    def __enter__(self):
        self.descriptor = os.open(self.path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(self.descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BaseException as exc:
            os.close(self.descriptor)
            self.descriptor = None
            if isinstance(exc, BlockingIOError):
                raise self.error('This run is already executing') from exc
            raise
        return self

    def __exit__(self, *args):
        if self.descriptor is not None:
            try:
                fcntl.flock(self.descriptor, fcntl.LOCK_UN)
            finally:
                os.close(self.descriptor)
                self.descriptor = None
