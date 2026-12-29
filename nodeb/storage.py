"""Single writer, durable JSON replacement for one private node home."""
from contextlib import contextmanager
import json
import os
import tempfile


@contextmanager
def exclusive(home):
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (home / ".writer.lock").open("a+b") as lock:
        if os.name == "nt":
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        yield  # Closing releases the lock, including after process death.


def replace_json(path, obj):
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".nodeb-")
    try:
        with os.fdopen(fd, "w", encoding="utf8") as stream:
            json.dump(obj, stream, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
        if os.name == "posix":
            directory = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
