"""Compatibility exports for the bundled SQLite reliability helpers."""
try:
    from bundled_tools import (
        SQLITE_BUSY_TIMEOUT_MS,
        SQLITE_LOCK_RETRIES,
        SQLITE_TIMEOUT_SECONDS,
        ResilientConnection,
        ResilientCursor,
        retry_locked,
        sqlite_connect,
    )
except ImportError:  # pragma: no cover - package-style imports
    from .bundled_tools import (
        SQLITE_BUSY_TIMEOUT_MS,
        SQLITE_LOCK_RETRIES,
        SQLITE_TIMEOUT_SECONDS,
        ResilientConnection,
        ResilientCursor,
        retry_locked,
        sqlite_connect,
    )

connect = sqlite_connect

__all__ = [
    "SQLITE_BUSY_TIMEOUT_MS",
    "SQLITE_LOCK_RETRIES",
    "SQLITE_TIMEOUT_SECONDS",
    "ResilientConnection",
    "ResilientCursor",
    "connect",
    "retry_locked",
]
