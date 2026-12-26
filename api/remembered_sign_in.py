"""Keep the last web sign-in in the system keyring, so it survives a restart.

Only one sign-in is kept: a new one replaces it and signing out deletes it. The
browser cookie is stored as a hash, so the keyring entry alone cannot be used
to open the dashboard.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

import keyring

from auth_broker.security import hash_secret, verify_secret

SERVICE_NAME = "DreamerolSyncWeb"
ENTRY_NAME = "last-sign-in"
REMEMBER_SECONDS = 7 * 24 * 3600.0
# The keyring is rewritten at most once a day while the sign-in is in use.
RENEW_AFTER_SECONDS = 24 * 3600.0

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SignIn:
    session_hash: str
    access_token: str = field(repr=False)
    account: str
    avatar_url: str | None
    expires_at: float


class RememberedSignIn:
    """One sign-in in the system keyring; keyring problems never break the app."""

    def __init__(self, *, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._lock = threading.RLock()
        self._loaded = False
        self._entry: SignIn | None = None

    def save(self, session_id: str, access_token: str, account: str, avatar_url: str | None) -> None:
        """Remember this sign-in instead of the previous one."""
        self._write(SignIn(
            session_hash=hash_secret(session_id),
            access_token=access_token,
            account=account,
            avatar_url=avatar_url,
            expires_at=self._clock() + REMEMBER_SECONDS,
        ))

    def find(self, session_id: str) -> SignIn | None:
        """Return the sign-in of this browser session and keep it for longer."""
        with self._lock:
            entry = self._current()
            if entry is None or not verify_secret(session_id, entry.session_hash):
                return None
            expires_at = self._clock() + REMEMBER_SECONDS
            if expires_at - entry.expires_at >= RENEW_AFTER_SECONDS:
                entry = SignIn(**{**vars(entry), "expires_at": expires_at})
                self._write(entry)
            return entry

    def forget(self, session_id: str | None = None) -> None:
        """Delete the sign-in; with a session id only when it belongs to it."""
        with self._lock:
            entry = self._current()
            if entry is None:
                return
            if session_id is not None and not verify_secret(session_id, entry.session_hash):
                return
            self._delete()

    def _current(self) -> SignIn | None:
        if not self._loaded:
            self._loaded = True
            self._entry = self._read()
        if self._entry is not None and self._clock() >= self._entry.expires_at:
            self._delete()
        return self._entry

    def _read(self) -> SignIn | None:
        try:
            raw = keyring.get_password(SERVICE_NAME, ENTRY_NAME)
        except Exception as error:  # Keyring backends raise their own error types.
            self._warn("read", error)
            return None
        if not raw:
            return None
        try:
            entry = SignIn(**json.loads(raw))
            valid = (
                all(
                    isinstance(value, str) and value
                    for value in (entry.session_hash, entry.access_token, entry.account)
                )
                and (entry.avatar_url is None or isinstance(entry.avatar_url, str))
                and isinstance(entry.expires_at, (int, float))
            )
        except (ValueError, TypeError):
            valid = False
        if not valid:
            self._delete()
            return None
        # A clock that was set back must not keep the sign-in for longer.
        if entry.expires_at > self._clock() + REMEMBER_SECONDS:
            self._delete()
            return None
        return entry

    def _write(self, entry: SignIn) -> None:
        with self._lock:
            self._loaded = True
            self._entry = entry
            try:
                keyring.set_password(SERVICE_NAME, ENTRY_NAME, json.dumps(vars(entry)))
            except Exception as error:
                self._warn("save", error)

    def _delete(self) -> None:
        self._entry = None
        try:
            if keyring.get_password(SERVICE_NAME, ENTRY_NAME) is not None:
                keyring.delete_password(SERVICE_NAME, ENTRY_NAME)
        except Exception as error:
            self._warn("delete", error)

    @staticmethod
    def _warn(action: str, error: Exception) -> None:
        # Only the error type: its text could contain the stored value.
        logger.warning(
            "Could not %s the remembered sign-in in the system keyring (%s).",
            action,
            type(error).__name__,
        )


def remembered_sign_in_from_env() -> RememberedSignIn | None:
    """REMEMBER_SIGN_IN=true keeps the sign-in; false also deletes a kept one."""
    setting = os.getenv("REMEMBER_SIGN_IN", "").strip().lower()
    if setting in {"1", "true", "yes", "on"}:
        return RememberedSignIn()
    if setting in {"0", "false", "no", "off"}:
        RememberedSignIn().forget()
    return None
