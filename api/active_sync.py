"""Remember which live synchronization is running for each account.

The dashboard reads this after a page reload, so it can keep showing a
synchronization that the server is still working on.
"""

import threading
from collections.abc import Iterable

from api.sync_history import _normalize_account, _now_iso


class ActiveSyncs:
    """At most one running live synchronization per account, kept in memory."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._running: dict[str, dict] = {}

    def begin(self, account: str, operation_id: str, targets: Iterable[str]) -> bool:
        """Register a synchronization; return False when one is already running."""
        key = _normalize_account(account)
        with self._lock:
            if key in self._running:
                return False
            self._running[key] = {
                "operation_id": operation_id,
                "started_at": _now_iso(),
                "total": len(list(targets)),
                "processed": 0,
            }
            return True

    def advance(self, account: str, count: int = 1) -> None:
        """Count finished repositories."""
        with self._lock:
            entry = self._running.get(_normalize_account(account))
            if entry is not None:
                entry["processed"] = min(entry["total"], entry["processed"] + count)

    def finish(self, account: str) -> None:
        with self._lock:
            self._running.pop(_normalize_account(account), None)

    def get(self, account: str) -> dict | None:
        with self._lock:
            entry = self._running.get(_normalize_account(account))
            return dict(entry) if entry is not None else None
