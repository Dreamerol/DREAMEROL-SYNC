"""The web sign-in survives a restart, kept in the system keyring."""

import json
from unittest.mock import Mock

import keyring
import pytest
from fastapi.testclient import TestClient

from api import remembered_sign_in as module
from api.app import app
from api.auth import SESSION_COOKIE, UnknownSession, WebAuthManager
from api.remembered_sign_in import (
    ENTRY_NAME,
    REMEMBER_SECONDS,
    RENEW_AFTER_SECONDS,
    SERVICE_NAME,
    RememberedSignIn,
    remembered_sign_in_from_env,
)
from auth_broker.client import AuthPoll, AuthStart

KEY = (SERVICE_NAME, ENTRY_NAME)
TOKEN = "github-token"


@pytest.fixture
def vault(monkeypatch):
    """A keyring that outlives the app, like the one of the operating system."""
    entries = {}
    monkeypatch.setattr(keyring, "get_password", lambda service, name: entries.get((service, name)))
    monkeypatch.setattr(
        keyring, "set_password", lambda service, name, value: entries.__setitem__((service, name), value)
    )
    monkeypatch.setattr(keyring, "delete_password", lambda service, name: entries.pop((service, name)))
    return entries


class Clock:
    def __init__(self):
        self.now = 1_000_000.0

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


def start_app(clock, *, remember=True, login="demo-user", token=TOKEN):
    """A freshly started app: nothing in memory yet."""
    broker = Mock()
    broker.start.return_value = AuthStart("transaction-1", "https://github.com/login/oauth/authorize")
    broker.poll.return_value = AuthPoll("DELIVERY_AUTHORIZED", access_token=token, token_type="bearer")
    github = Mock()
    github.get_authenticated_user.return_value = {"login": login, "avatar_url": "https://a.test/x.png"}
    return WebAuthManager(
        "http://127.0.0.1:8000",
        clock=clock,
        broker_client_factory=lambda url: broker,
        github_client_factory=lambda token: github,
        remembered=RememberedSignIn(clock=clock) if remember else None,
    )


def sign_in(manager):
    session_id, _ = manager.start()
    assert manager.status(session_id)["state"] == "AUTHENTICATED"
    return session_id


def test_sign_in_survives_a_restart(vault, clock):
    session_id = sign_in(start_app(clock))

    restarted = start_app(clock)

    assert restarted.status(session_id) == {
        "state": "AUTHENTICATED",
        "account": "demo-user",
        "avatar_url": "https://a.test/x.png",
    }
    assert restarted.credentials(session_id) == (TOKEN, "demo-user")


def test_browser_session_id_is_not_stored(vault, clock):
    session_id = sign_in(start_app(clock))
    assert list(vault) == [KEY]
    assert session_id not in vault[KEY]


def test_another_browser_cannot_use_the_kept_sign_in(vault, clock):
    session_id = sign_in(start_app(clock))
    restarted = start_app(clock)

    for stranger in ("someone-else", json.loads(vault[KEY])["session_hash"]):
        assert restarted.credentials(stranger) is None
        with pytest.raises(UnknownSession):
            restarted.status(stranger)
        restarted.logout(stranger)
    assert restarted.credentials(session_id) == (TOKEN, "demo-user")


def test_sign_out_deletes_the_kept_sign_in(vault, clock):
    session_id = sign_in(start_app(clock))
    restarted = start_app(clock)

    restarted.logout(session_id)

    assert vault == {}
    assert restarted.credentials(session_id) is None
    assert start_app(clock).credentials(session_id) is None


def test_only_the_last_sign_in_is_kept(vault, clock):
    first = sign_in(start_app(clock, login="first", token="first-token"))
    second = sign_in(start_app(clock, login="second", token="second-token"))

    restarted = start_app(clock)

    assert restarted.credentials(first) is None
    assert restarted.credentials(second) == ("second-token", "second")
    assert "first-token" not in vault[KEY]


def test_sign_in_is_kept_during_a_break_and_expires_after_a_week_without_use(vault, clock):
    manager = start_app(clock)
    session_id = sign_in(manager)

    clock.now += manager.ttl_seconds + 1
    assert manager.credentials(session_id) == (TOKEN, "demo-user")
    for _ in range(3):  # The week is renewed at most once a day.
        clock.now += REMEMBER_SECONDS - RENEW_AFTER_SECONDS
        assert start_app(clock).credentials(session_id) == (TOKEN, "demo-user")

    clock.now += REMEMBER_SECONDS
    assert start_app(clock).credentials(session_id) is None
    assert vault == {}


def test_waiting_sign_in_is_not_kept(vault, clock):
    session_id, _ = start_app(clock).start()
    assert vault == {}
    assert start_app(clock).credentials(session_id) is None


def test_sign_out_during_the_github_answer_keeps_nothing(vault, clock):
    manager = start_app(clock)
    session_id, _ = manager.start()
    resolve = manager._resolve_account

    def sign_out_meanwhile(token):
        manager.logout(session_id)
        return resolve(token)

    manager._resolve_account = sign_out_meanwhile
    manager.status(session_id)

    assert vault == {}


@pytest.mark.parametrize(
    "content",
    ["not json", "[]", "{}", '{"session_hash": 1}', json.dumps({
        "session_hash": "a" * 64, "access_token": "t", "account": "me",
        "avatar_url": None, "expires_at": 9e15,
    })],
)
def test_damaged_entry_is_removed(vault, clock, content):
    vault[KEY] = content
    assert start_app(clock).credentials("any") is None
    assert vault == {}


def test_app_works_without_a_keyring_and_logs_no_secret(monkeypatch, clock, caplog):
    def broken(*_):
        raise RuntimeError(f"no keyring for {TOKEN}")

    for name in ("get_password", "set_password", "delete_password"):
        monkeypatch.setattr(keyring, name, broken)

    manager = start_app(clock)
    session_id = sign_in(manager)

    assert manager.credentials(session_id) == (TOKEN, "demo-user")
    manager.logout(session_id)
    assert manager.credentials(session_id) is None
    assert "Could not save the remembered sign-in" in caplog.text
    assert TOKEN not in caplog.text


def test_nothing_is_kept_when_it_is_turned_off(vault, clock):
    manager = start_app(clock, remember=False)
    session_id = sign_in(manager)
    assert vault == {}
    assert manager.cookie_seconds == manager.ttl_seconds
    assert start_app(clock, remember=False).credentials(session_id) is None


def test_setting_turns_it_on_or_off_and_off_deletes_the_kept_sign_in(vault, monkeypatch):
    vault[KEY] = json.dumps({
        "session_hash": "a" * 64, "access_token": "t", "account": "me",
        "avatar_url": None, "expires_at": module.time.time() + 60,
    })
    monkeypatch.setenv("REMEMBER_SIGN_IN", "true")
    assert isinstance(remembered_sign_in_from_env(), RememberedSignIn)
    monkeypatch.delenv("REMEMBER_SIGN_IN")
    assert remembered_sign_in_from_env() is None
    assert KEY in vault
    monkeypatch.setenv("REMEMBER_SIGN_IN", "false")
    assert remembered_sign_in_from_env() is None
    assert vault == {}


def test_browser_stays_signed_in_until_github_rejects_the_token(vault, clock, monkeypatch):
    from requests.exceptions import HTTPError

    session_id = sign_in(start_app(clock))
    app.state.auth_manager = start_app(clock)  # conftest.py restores the original.
    with TestClient(app) as client:
        client.cookies.set(SESSION_COOKIE, session_id)
        status = client.get("/api/auth/status")
        assert status.json()["account"] == "demo-user"
        assert f"Max-Age={int(REMEMBER_SECONDS)}" in status.headers["set-cookie"]
        assert "HttpOnly" in status.headers["set-cookie"]

        github = Mock()
        github.list_repositories.side_effect = HTTPError(response=Mock(status_code=401, headers={}))
        monkeypatch.setattr("api.routes.GitHubClient", lambda token: github)
        rejected = client.post("/api/sync", json={"dry_run": True, "mode": "list"})

    assert rejected.status_code == 401
    assert rejected.json()["state"] == "REAUTH_REQUIRED"
    assert vault == {}
