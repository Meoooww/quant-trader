"""Shared durable file writes, exclusive locks and SQLite transactions."""
from contextlib import closing, contextmanager
import fcntl
import json
import os
from pathlib import Path
import sqlite3

def write_json(path, data):
    path = Path(path)
    temp = path.with_suffix(".tmp")
    with temp.open("w") as stream:
        json.dump(data, stream, default=str, ensure_ascii=False, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    temp.replace(path)

def acquire_lock(path):
    stream = Path(path).open("a")
    try:
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BaseException:
        stream.close()
        raise
    return stream

def locked(path):
    return closing(acquire_lock(path))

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
