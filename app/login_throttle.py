import threading
import time
from collections import deque
from typing import Callable


class LoginThrottle:
    """Locks login for a while after repeated wrong passwords.

    Counts for the whole app rather than per visitor: client addresses can be
    faked, and there is only one account to protect. Held in memory, so a
    restart clears it. Thread-safe, since login runs on worker threads.
    """

    def __init__(
        self, max_failures: int = 10, window_seconds: float = 900, clock: Callable[[], float] = time.monotonic
    ):
        self._max_failures = max_failures
        self._window_seconds = window_seconds
        self._clock = clock
        self._failures: deque[float] = deque()
        self._locked_until: float | None = None
        self._lock = threading.Lock()

    def is_locked(self) -> bool:
        with self._lock:
            return self._locked_until is not None and self._clock() < self._locked_until

    def record_failure(self) -> None:
        with self._lock:
            now = self._clock()
            self._failures.append(now)
            while self._failures[0] <= now - self._window_seconds:
                self._failures.popleft()
            if len(self._failures) >= self._max_failures:
                self._locked_until = now + self._window_seconds
                self._failures.clear()

    def record_success(self) -> None:
        with self._lock:
            self._failures.clear()
