"""Keep the fork details of the last list for a short time.

The dashboard loads the fork list first and then checks the forks in small
groups. Without this memory every group would read the same details from GitHub
again. Only the read-only checks use it; a live synchronization and the final
safety check always read fresh data.
"""

import hashlib
import threading
import time
from collections.abc import Iterable

KEEP_SECONDS = 5 * 60
MAX_LISTS = 50


def _key(token: str) -> str:
    """Identify a credential without keeping the credential itself."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _details(fork: dict) -> dict:
    """Keep only the fields that a check needs."""
    parent = fork.get("parent") or {}
    return {
        "full_name": fork["full_name"],
        "fork": True,
        "default_branch": fork.get("default_branch"),
        "parent": {
            "full_name": parent.get("full_name"),
            "default_branch": parent.get("default_branch"),
        },
    }


class RecentForks:
    """The last fork list of each credential, kept in memory only."""

    def __init__(self, clock=time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._lists: dict[str, tuple[float, dict[str, dict]]] = {}

    def remember(self, token: str, forks: Iterable[dict]) -> None:
        """Replace the list; a fork that could not be loaded is read again later."""
        known = {
            fork["full_name"]: _details(fork)
            for fork in forks
            if "discovery_error" not in fork and isinstance(fork.get("parent"), dict)
        }
        now = self._clock()
        with self._lock:
            self._lists = {
                key: entry
                for key, entry in self._lists.items()
                if now - entry[0] < KEEP_SECONDS
            }
            key = _key(token)
            self._lists.pop(key, None)
            while len(self._lists) >= MAX_LISTS:
                del self._lists[next(iter(self._lists))]
            self._lists[key] = (now, known)

    def find(self, token: str, names: Iterable[str]) -> list[dict]:
        """Return the remembered forks among ``names``; the rest are unknown."""
        with self._lock:
            entry = self._lists.get(_key(token))
        if entry is None or self._clock() - entry[0] >= KEEP_SECONDS:
            return []
        return [entry[1][name] for name in names if name in entry[1]]
