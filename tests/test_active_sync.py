"""The server remembers a running live sync, so a reloaded page can follow it."""

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from api.active_sync import ActiveSyncs
from api.app import app

HEADERS = {"Authorization": "Bearer t"}


class SlowGitHub:
    """GitHub stand-in whose merges wait until the test lets them continue."""

    def __init__(self, names, login="me"):
        self.login = login
        self.behind = dict.fromkeys(names, 1)
        self.merges = []
        self.merging = threading.Semaphore(0)
        self.go_on = threading.Semaphore(0)
        self.error = None
        self.session = type("Session", (), {"close": staticmethod(lambda: None)})()

    def get_authenticated_user(self):
        return {"login": self.login}

    def list_repositories(self):
        if self.error:
            raise self.error
        return [{"full_name": name, "fork": True, "default_branch": "main"} for name in self.behind]

    def get_repository(self, name):
        if self.error:
            raise self.error
        return {
            "full_name": name,
            "fork": True,
            "default_branch": "main",
            "parent": {"full_name": "up/repo", "default_branch": "main"},
        }

    def compare_upstream(self, fork_full_name, **_):
        return {"ahead_by": 0, "behind_by": self.behind[fork_full_name]}

    def merge_upstream(self, name, branch):
        self.merges.append(name)
        self.merging.release()
        assert self.go_on.acquire(timeout=20)
        self.behind[name] = 0
        return {"merge_type": "fast-forward"}


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client


def use(monkeypatch, github):
    monkeypatch.setattr("api.routes.GitHubClient", lambda token: github)


def sync(client, names):
    body = {"dry_run": False, "confirmation": "SYNC", "repositories": names}
    return client.post("/api/sync", json=body, headers=HEADERS)


def history(client):
    return client.get("/api/history", headers=HEADERS).json()


def test_running_sync_is_reported_with_progress_until_its_result_is_saved(client, monkeypatch):
    github = SlowGitHub(["me/current", "me/a", "me/b"])
    github.behind["me/current"] = 0
    use(monkeypatch, github)

    with ThreadPoolExecutor() as pool:
        running = pool.submit(sync, client, ["me/current", "me/a", "me/b"])
        try:
            assert github.merging.acquire(timeout=20)
            first = history(client)
            github.go_on.release()
            assert github.merging.acquire(timeout=20)
            second = history(client)
        finally:
            github.go_on.release(5)
        response = running.result(timeout=20)

    assert (first["active_sync"]["processed"], first["active_sync"]["total"]) == (1, 3)
    assert first["operations"] == []
    assert second["active_sync"]["processed"] == 2
    done = history(client)
    assert done["active_sync"] is None
    assert done["operations"][0]["operation_id"] == first["active_sync"]["operation_id"]
    assert response.json()["operation_id"] == first["active_sync"]["operation_id"]


def test_second_sync_of_the_same_account_is_refused_while_one_runs(client, monkeypatch):
    github = SlowGitHub(["me/a", "me/b"])
    use(monkeypatch, github)

    with ThreadPoolExecutor() as pool:
        running = pool.submit(sync, client, ["me/a"])
        try:
            assert github.merging.acquire(timeout=20)
            second = sync(client, ["me/b"])
            still_running = history(client)["active_sync"]
        finally:
            github.go_on.release(5)
        assert running.result(timeout=20).status_code == 200

    assert second.status_code == 409
    assert "already running" in second.json()["detail"]
    assert still_running is not None
    assert github.merges == ["me/a"]
    assert sync(client, ["me/b"]).status_code == 200


def test_failed_sync_does_not_block_the_next_one(client, monkeypatch):
    github = SlowGitHub(["me/a"])
    github.go_on.release(5)
    use(monkeypatch, github)

    assert sync(client, ["me/missing"]).status_code == 400
    assert history(client)["active_sync"] is None
    github.error = RuntimeError("unexpected")
    with pytest.raises(RuntimeError):
        sync(client, ["me/a"])
    github.error = None
    assert history(client)["active_sync"] is None
    assert sync(client, ["me/a"]).json()["results"][0]["status"] == "synced"


def test_accounts_do_not_see_or_block_each_other():
    syncs = ActiveSyncs()
    assert syncs.begin("Me", "op-1", ["me/a"]) is True
    assert syncs.begin("me", "op-2", ["me/b"]) is False
    assert syncs.get("other") is None
    assert syncs.begin("other", "op-3", ["other/a"]) is True
    syncs.finish("ME")
    assert syncs.get("me") is None
    assert syncs.get("other")["operation_id"] == "op-3"


def test_progress_never_exceeds_the_total():
    syncs = ActiveSyncs()
    syncs.advance("me")
    syncs.begin("me", "op-1", ["me/a", "me/b"])
    syncs.advance("me", 5)
    assert syncs.get("me")["processed"] == 2
