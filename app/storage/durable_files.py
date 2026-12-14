"""Publish a complete local file and flush its directory entry."""
import os
from pathlib import Path
import tempfile


def write_file(path, write, *, text=False, replace=True):
    path = Path(path)
    fd, name = tempfile.mkstemp(prefix='.jt-write-', dir=path.parent)
    temp = Path(name)
    try:
        mode = 'w' if text else 'wb'
        with os.fdopen(fd, mode, encoding='utf-8' if text else None) as output:
            write(output)
            output.flush()
            os.fsync(output.fileno())
        if replace:
            os.replace(temp, path)
        else:
            os.link(temp, path)
            temp.unlink()
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        temp.unlink(missing_ok=True)
