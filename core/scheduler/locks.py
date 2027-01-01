"""One lock per data source, so two syncs never use the same account at once.

Provider logins renew a saved session and write it back to disk. Two at the
same time can overwrite each other's session and force a fresh login.

Covers a single process. Separate ones, such as an MCP server started with
`docker exec`, don't see these locks.
"""
import threading
from contextlib import contextmanager
from typing import Iterator

_LOCKS = {source: threading.Lock() for source in ("garmin", "strava", "mi_fitness", "tonal")}


class ProviderBusyError(RuntimeError):
    """Something else is still using this provider."""


@contextmanager
def provider_lock(source: str, timeout: float | None = None) -> Iterator[None]:
    """Waits for as long as it takes, or raises ProviderBusyError after
    `timeout` seconds. Not re-entrant: a holder must not ask again."""
    lock = _LOCKS[source]
    if not lock.acquire(timeout=-1 if timeout is None else timeout):
        raise ProviderBusyError(source)
    try:
        yield
    finally:
        lock.release()
