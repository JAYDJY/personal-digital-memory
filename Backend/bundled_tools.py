"""Shared bundled tool resolution; forced mode never uses host tools."""
from __future__ import annotations
import os
from pathlib import Path
import shutil

def tool_candidates(name):
    if os.name == "nt" and not name.lower().endswith(".exe"):
        name += ".exe"
    paths = []
    if os.environ.get("PDM_BUNDLED_BIN_DIR"):
        paths.append(str(Path(os.environ["PDM_BUNDLED_BIN_DIR"]) / name))
    paths.append(str(Path(__file__).resolve().parent.parent / "bin" / name))
    if os.environ.get("PDM_FORCE_BUNDLED") != "1":
        if os.name != "nt":
            paths.append(str(Path.home() / "Desktop/毕设/备份实验/bin" / name))
        found = shutil.which(name)
        if found:
            paths.append(found)
    return paths

def resolve_tool(name, fallback=None):
    for path in tool_candidates(name):
        if Path(path).is_file() and os.access(path, os.X_OK):
            return path
    if fallback and os.environ.get("PDM_FORCE_BUNDLED") != "1":
        return fallback
    raise FileNotFoundError("Missing bundled tool: " + name)


def read_private(path):
    if os.name != "nt":
        return path.read_text(encoding="utf-8")
    import win32crypt
    return win32crypt.CryptUnprotectData(path.read_bytes(), None, None, None, 1)[1].decode("utf-8")


def save_windows_private(path, value):
    import tempfile
    import win32crypt
    data = win32crypt.CryptProtectData(value.encode("utf-8"), "PDM", None, None, None, 1)
    path.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(data)
    try:
        Path(f.name).replace(path)
    finally:
        Path(f.name).unlink(missing_ok=True)


def run_tool(*args, **kwargs):
    import subprocess
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS
        if kwargs.get("text"):
            kwargs.update(encoding="utf-8", errors="replace")
    return subprocess.run(*args, **kwargs)

# ---------------------------------------------------------------------------
# SQLite reliability helpers
# ---------------------------------------------------------------------------
from collections.abc import Callable
import sqlite3
import time
from typing import Any, TypeVar
from urllib.parse import parse_qs, urlsplit

SQLITE_TIMEOUT_SECONDS = 15.0
SQLITE_BUSY_TIMEOUT_MS = 15_000
SQLITE_LOCK_RETRIES = 6
_SQLITE_T = TypeVar("_SQLITE_T")


def _sqlite_is_lock_error(exc: BaseException) -> bool:
    if not isinstance(exc, sqlite3.OperationalError):
        return False
    message = str(exc).lower()
    return "database is locked" in message or "database is busy" in message


def retry_locked(operation: Callable[[], _SQLITE_T], *, retries: int = SQLITE_LOCK_RETRIES) -> _SQLITE_T:
    """对瞬时 SQLite locked/busy 以 50~400ms 退避重试，最多六次。"""
    attempt = 0
    while True:
        try:
            return operation()
        except sqlite3.OperationalError as exc:
            if not _sqlite_is_lock_error(exc) or attempt >= retries:
                raise
            time.sleep(min(0.05 * (2**attempt), 0.4))
            attempt += 1


class ResilientCursor(sqlite3.Cursor):
    def execute(self, sql: str, parameters: Any = ()) -> "ResilientCursor":
        return retry_locked(lambda: sqlite3.Cursor.execute(self, sql, parameters))

    def executemany(self, sql: str, seq_of_parameters: Any) -> "ResilientCursor":
        return retry_locked(lambda: sqlite3.Cursor.executemany(self, sql, seq_of_parameters))

    def executescript(self, sql_script: str) -> "ResilientCursor":
        return retry_locked(lambda: sqlite3.Cursor.executescript(self, sql_script))


class ResilientConnection(sqlite3.Connection):
    def cursor(self, factory: type[sqlite3.Cursor] | None = None) -> ResilientCursor:
        return sqlite3.Connection.cursor(self, factory or ResilientCursor)  # type: ignore[return-value]

    def execute(self, sql: str, parameters: Any = ()) -> ResilientCursor:
        return self.cursor().execute(sql, parameters)

    def executemany(self, sql: str, seq_of_parameters: Any) -> ResilientCursor:
        return self.cursor().executemany(sql, seq_of_parameters)

    def executescript(self, sql_script: str) -> ResilientCursor:
        return self.cursor().executescript(sql_script)

    def commit(self) -> None:
        retry_locked(lambda: sqlite3.Connection.commit(self))

    def __enter__(self) -> "ResilientConnection":
        return self

    def __exit__(self, exc_type: Any, exc_value: Any, traceback: Any) -> bool:
        if exc_type is None:
            self.commit()
        else:
            self.rollback()
        return False


def _sqlite_is_memory(database: str, *, uri: bool) -> bool:
    if database == ":memory:" or database.startswith("file::memory:"):
        return True
    if uri and database.startswith("file:"):
        return parse_qs(urlsplit(database).query).get("mode", [""])[0] == "memory"
    return False


def _sqlite_is_read_only_uri(database: str, *, uri: bool) -> bool:
    if not uri or not database.startswith("file:"):
        return False
    query = parse_qs(urlsplit(database).query)
    return query.get("mode", [""])[0].lower() == "ro" or query.get("immutable", [""])[0] == "1"


def _configure_sqlite_connection(conn: ResilientConnection, database: str, *, uri: bool) -> None:
    retry_locked(lambda: conn.execute(f"PRAGMA busy_timeout = {SQLITE_BUSY_TIMEOUT_MS}"))
    retry_locked(lambda: conn.execute("PRAGMA synchronous = NORMAL"))
    if _sqlite_is_memory(database, uri=uri) or _sqlite_is_read_only_uri(database, uri=uri):
        return
    retry_locked(lambda: conn.execute("PRAGMA journal_mode = WAL"))


def sqlite_connect(database: Any, *, uri: bool = False, timeout: float = SQLITE_TIMEOUT_SECONDS, **kwargs: Any) -> ResilientConnection:
    """创建统一配置的 SQLite 连接，忽略调用方较短的 timeout 以保证 15 秒等待。"""
    del timeout
    database_value = str(database)
    conn = sqlite3.connect(
        database,
        timeout=SQLITE_TIMEOUT_SECONDS,
        uri=uri,
        factory=ResilientConnection,
        **kwargs,
    )
    try:
        _configure_sqlite_connection(conn, database_value, uri=uri)
    except BaseException:
        conn.close()
        raise
    return conn
