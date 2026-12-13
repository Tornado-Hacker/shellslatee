"""Request pacing: concurrency, requests-per-minute, and inter-request delay.

One :class:`RateLimiter` per vault, held for the life of the process. Every
network call in the hunter layer goes through :meth:`RateLimiter.acquire`.

The three limits are independent and all are enforced:

* ``concurrency`` - a bounded semaphore caps in-flight requests.
* ``requests_per_minute`` - a sliding 60-second window; when it is full the
  caller sleeps until the oldest request ages out.
* ``delay_ms`` - a floor between the ends of consecutive requests, which is what
  keeps a scan from looking like a burst at the TCP level even when under the
  per-minute cap.

Study vaults get an inert limiter: no waiting, no logging, no threads.
"""

from __future__ import annotations

import sys
import threading
import time
from collections import deque
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterator

from . import workspace as workspace_mod
from .util import ensure_private_dir, hunter_dir, utc_now

WINDOW_SECONDS = 60.0


class RateLimiter:
    """Thread-safe sliding-window limiter."""

    def __init__(
        self,
        requests_per_minute: int = 30,
        concurrency: int = 2,
        delay_ms: int = 500,
        *,
        logger: Callable[[str], None] | None = None,
        clock: Callable[[], float] | None = None,
        sleeper: Callable[[float], None] | None = None,
    ) -> None:
        self.requests_per_minute = max(1, int(requests_per_minute))
        self.concurrency = max(1, int(concurrency))
        self.delay_seconds = max(0, int(delay_ms)) / 1000.0
        self._semaphore = threading.BoundedSemaphore(self.concurrency)
        self._lock = threading.Lock()
        self._window: deque[float] = deque()
        self._last_finished: float | None = None
        self._clock = clock or time.monotonic
        self._sleep = sleeper or time.sleep
        self._logger = logger

    # -- internals -------------------------------------------------------

    def _log(self, message: str) -> None:
        text = f"[rate] {message}"
        if self._logger is not None:
            self._logger(text)
        else:
            print(text, file=sys.stderr)

    def _trim(self, now: float) -> None:
        cutoff = now - WINDOW_SECONDS
        while self._window and self._window[0] <= cutoff:
            self._window.popleft()

    def _wait_for_window(self) -> None:
        while True:
            now = self._clock()
            self._trim(now)
            if len(self._window) < self.requests_per_minute:
                return
            oldest = self._window[0]
            wait = WINDOW_SECONDS - (now - oldest)
            if wait <= 0:
                continue
            self._log(
                f"throttle rpm: {len(self._window)}/{self.requests_per_minute} in window, "
                f"sleeping {wait:.2f}s"
            )
            self._sleep(wait)

    def _wait_for_delay(self) -> None:
        if self.delay_seconds <= 0 or self._last_finished is None:
            return
        gap = self._clock() - self._last_finished
        remaining = self.delay_seconds - gap
        if remaining > 0:
            self._log(f"throttle delay: sleeping {remaining:.3f}s")
            self._sleep(remaining)

    # -- public ----------------------------------------------------------

    def wait(self) -> None:
        """Block until one request may start, without taking a slot."""
        with self._lock:
            self._wait_for_delay()
            self._wait_for_window()
        self._semaphore.acquire()
        try:
            with self._lock:
                self._wait_for_delay()
                self._wait_for_window()
                self._window.append(self._clock())
        except BaseException:
            self._semaphore.release()
            raise

    def release(self) -> None:
        with self._lock:
            self._last_finished = self._clock()
        try:
            self._semaphore.release()
        except ValueError:  # pragma: no cover - defensive
            pass

    @contextmanager
    def acquire(self) -> Iterator["RateLimiter"]:
        """Context manager wrapping one network request."""
        self.wait()
        try:
            yield self
        finally:
            self.release()

    def snapshot(self) -> dict:
        now = self._clock()
        with self._lock:
            self._trim(now)
            return {
                "requests_per_minute": self.requests_per_minute,
                "concurrency": self.concurrency,
                "delay_ms": int(round(self.delay_seconds * 1000)),
                "used_in_window": len(self._window),
                "in_flight": self.concurrency - self._semaphore._value,  # noqa: SLF001
            }


class NullRateLimiter:
    """Study-mode limiter: satisfies the interface, does nothing."""

    requests_per_minute = 0
    concurrency = 0
    delay_seconds = 0.0

    def wait(self) -> None:
        return None

    def release(self) -> None:
        return None

    @contextmanager
    def acquire(self) -> Iterator["NullRateLimiter"]:
        yield self

    def snapshot(self) -> dict:
        return {"mode": "study", "unlimited": True}


# ---- per-vault cache -------------------------------------------------------

_LIMITERS: dict[str, object] = {}
_REGISTRY_LOCK = threading.Lock()


def _key(vault: Path) -> str:
    return str(Path(vault).expanduser().resolve())


def throttle_log_path(vault: Path) -> Path:
    return hunter_dir(vault) / "ledger" / "throttle.log"


def _file_logger(vault: Path) -> Callable[[str], None]:
    path = throttle_log_path(vault)

    def write(message: str) -> None:
        try:
            ensure_private_dir(path.parent)
            with path.open("a", encoding="utf-8") as stream:
                stream.write(f"{utc_now()} {message}\n")
        except OSError:
            pass

    return write


def for_vault(vault: Path, *, rebuild: bool = False) -> RateLimiter | NullRateLimiter:
    """Return the limiter for this vault, creating it from workspace.json once.

    Cached on purpose: the sliding window and the semaphore only mean anything if
    they survive across tool calls. Rebuilding per call would let a caller exceed
    ``requests_per_minute`` one fresh limiter at a time.
    """
    key = _key(vault)
    with _REGISTRY_LOCK:
        if not rebuild and key in _LIMITERS:
            return _LIMITERS[key]  # type: ignore[return-value]
        config = workspace_mod.load_workspace(vault)
        if config["mode"] != workspace_mod.MODE_HUNTER:
            limiter: RateLimiter | NullRateLimiter = NullRateLimiter()
        else:
            rate = config["rate_limit"]
            limiter = RateLimiter(
                requests_per_minute=rate["requests_per_minute"],
                concurrency=rate["concurrency"],
                delay_ms=rate["delay_ms"],
                logger=_file_logger(vault),
            )
        _LIMITERS[key] = limiter
        return limiter


def reset(vault: Path | None = None) -> None:
    """Drop cached limiters. Tests use this; the UI uses it after a config save."""
    with _REGISTRY_LOCK:
        if vault is None:
            _LIMITERS.clear()
        else:
            _LIMITERS.pop(_key(vault), None)
