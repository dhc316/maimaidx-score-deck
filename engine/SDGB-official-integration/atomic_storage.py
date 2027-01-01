"""Durable same-directory replacement. Never remove exclusive attempt markers."""
import os
from pathlib import Path
from tempfile import NamedTemporaryFile


def atomic_bytes(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, suffix='.tmp', delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            stream.close()  # Windows replacement requires a closed source handle.
            temp.replace(path)
        finally:
            stream.close()
            temp.unlink(missing_ok=True)
