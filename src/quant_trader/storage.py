"""Shared durable file writes, exclusive locks and SQLite transactions."""
from contextlib import closing, contextmanager
import fcntl, json, os, sqlite3
from pathlib import Path

def write_json(path, data):
    path = Path(path)
    temp = path.with_suffix(".tmp")
    with temp.open("w") as stream:
        json.dump(data, stream, default=str, ensure_ascii=False, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    temp.replace(path)

def acquire_lock(path, *, blocking=False):
    stream = Path(path).open("a")
    try:
        fcntl.flock(stream, fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BaseException:
        stream.close()
        raise
    return stream

def locked(path, *, blocking=False): return closing(acquire_lock(path, blocking=blocking))

@contextmanager
def database(path, *, readonly=False, timeout=5, rows=False):
    path = Path(path).resolve()
    target = path.as_uri() + "?mode=ro" if readonly else str(path)
    with closing(sqlite3.connect(target, uri=readonly, timeout=timeout)) as db:
        if rows:
            db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        with db:
            yield db


def read_json(path, default=None):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        if default is None: raise
        return default
