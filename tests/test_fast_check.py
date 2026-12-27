"""The fork check reads each fork once and several forks at the same time."""

import threading
import time

import pytest
from fastapi.testclient import TestClient

from api.app import app
from api.recent_forks import KEEP_SECONDS, MAX_LISTS, RecentForks
from api.routes import CHECK_WORKERS
from test_sync_reliability import FakeGitHub, http_error


class CountingGitHub(FakeGitHub):
    """Records every request and how many of them run at the same time."""

    def __init__(self, count=3, broken=None, delay=0.0):
        super().__init__(count, broken)
        self.delay = delay
        self.calls = []
        self.running = 0
        self.most = {}
        self._lock = threading.Lock()

    def _record(self, kind, name, action):
        with self._lock:
            self.calls.append((kind, name))
            self.running += 1
            self.most[kind] = max(self.most.get(kind, 0), self.running)
        try:
            time.sleep(self.delay)
            return action()
        finally:
            with self._lock:
                self.running -= 1

    def count(self, kind):
        return sum(1 for call in self.calls if call[0] == kind)

    def list_repositories(self):
        return self._record("list", None, super().list_repositories)

    def get_repository(self, name):
        return self._record("details", name, lambda: FakeGitHub.get_repository(self, name))

    def compare_upstream(self, fork_full_name, **kwargs):
        return self._record(
            "compare", fork_full_name,
            lambda: FakeGitHub.compare_upstream(self, fork_full_name, **kwargs),
        )

    def merge_upstream(self, name, branch):
        return self._record("merge", name, lambda: FakeGitHub.merge_upstream(self, name, branch))


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def use_github(monkeypatch):
    def install(github):
        monkeypatch.setattr("api.routes.GitHubClient", lambda token: github)
        return github

    return install


def post_sync(client, token="t", **payload):
    return client.post("/api/sync", json=payload, headers={"Authorization": f"Bearer {token}"})


def load_list(client, token="t"):
    return post_sync(client, token, dry_run=True, mode="list")


def check(client, names, token="t"):
    return post_sync(client, token, dry_run=True, mode="check", repositories=names)


def test_a_check_after_the_list_reads_every_fork_only_once(client, use_github):
    github = use_github(CountingGitHub(12))

    assert load_list(client).status_code == 200
    first = check(client, github.names[:10]).json()["results"]
    second = check(client, github.names[10:]).json()["results"]

    assert [item["repository"] for item in first + second] == github.names
    assert {item["status"] for item in first + second} == {"behind"}
    assert (github.count("list"), github.count("details"), github.count("compare")) == (1, 12, 12)


def test_forks_are_read_several_at_a_time_but_never_too_many(client, use_github):
    github = use_github(CountingGitHub(12, delay=0.03))
    github.behind = {name: index for index, name in enumerate(github.names)}

    load_list(client)
    results = check(client, github.names).json()["results"]

    # The answers stay with the right fork, in the requested order.
    assert [(item["repository"], item["behind_by"]) for item in results] == list(github.behind.items())
    assert 1 < github.most["details"] <= CHECK_WORKERS
    assert 1 < github.most["compare"] <= CHECK_WORKERS


def test_the_final_safety_check_reads_everything_again(client, use_github):
    github = use_github(CountingGitHub(3))
    load_list(client)
    github.calls.clear()

    response = post_sync(client, dry_run=True, repositories=github.names)

    assert response.status_code == 200
    assert (github.count("list"), github.count("details"), github.count("compare")) == (1, 3, 3)


def test_a_live_sync_reads_everything_again_and_works_one_by_one(client, use_github):
    github = use_github(CountingGitHub(6, delay=0.01))
    load_list(client)
    github.calls.clear()
    github.most.clear()

    response = post_sync(client, dry_run=False, confirmation="SYNC", repositories=github.names)

    assert {item["status"] for item in response.json()["results"]} == {"synced"}
    assert (github.count("list"), github.count("details")) == (1, 6)
    assert [name for kind, name in github.calls if kind == "merge"] == github.names
    assert set(github.most.values()) == {1}


def test_a_check_without_a_list_still_works(client, use_github):
    github = use_github(CountingGitHub(2))

    results = check(client, github.names).json()["results"]

    assert [item["status"] for item in results] == ["behind", "behind"]
    assert github.count("details") == 2


def test_a_list_is_never_used_for_another_sign_in(client, use_github):
    github = use_github(CountingGitHub(2))
    load_list(client, "first")

    check(client, github.names, "second")

    assert (github.count("list"), github.count("details")) == (2, 4)


def test_a_fork_that_failed_in_the_list_is_read_again(client, use_github):
    github = use_github(CountingGitHub(3, broken={"me/r1": http_error(502)}))
    load_list(client)
    github.broken.clear()
    github.calls.clear()

    results = check(client, github.names).json()["results"]

    assert [item["status"] for item in results] == ["behind"] * 3
    assert [name for kind, name in github.calls if kind == "details"] == ["me/r1"]


def test_a_fork_deleted_after_the_list_does_not_stop_the_others(client, use_github):
    github = use_github(CountingGitHub(3))
    load_list(client)
    compare = github.compare_upstream

    def deleted(fork_full_name, **kwargs):
        if fork_full_name == "me/r1":
            raise http_error(404, "Not Found")
        return compare(fork_full_name, **kwargs)

    github.compare_upstream = deleted

    results = check(client, github.names).json()["results"]

    assert [item["status"] for item in results] == ["behind", "error", "behind"]


def test_a_rejected_sign_in_is_reported_from_a_parallel_check(client, use_github):
    github = use_github(CountingGitHub(5))
    load_list(client)

    def rejected(**_):
        raise http_error(401, "Bad credentials")

    github.compare_upstream = rejected

    response = check(client, github.names)

    assert response.status_code == 401
    assert response.json()["state"] == "REAUTH_REQUIRED"


@pytest.mark.parametrize("status_code, answer", [(401, 401), (429, 502)])
def test_an_account_wide_failure_stops_the_parallel_list(client, use_github, status_code, answer):
    names = [f"me/r{i}" for i in range(60)]
    github = use_github(CountingGitHub(
        60, broken={name: http_error(status_code) for name in names}, delay=0.005,
    ))

    assert load_list(client).status_code == answer
    assert github.count("details") < 60


def test_remembered_details_expire_and_hold_no_token():
    now = [100.0]
    recent = RecentForks(clock=lambda: now[0])
    fork = {
        "full_name": "me/a", "fork": True, "default_branch": "main", "private": True,
        "parent": {"full_name": "up/a", "default_branch": "dev", "description": "x"},
    }
    recent.remember("secret-token", [fork])

    assert recent.find("secret-token", ["me/a", "me/b"]) == [{
        "full_name": "me/a", "fork": True, "default_branch": "main",
        "parent": {"full_name": "up/a", "default_branch": "dev"},
    }]
    assert "secret-token" not in repr(vars(recent))

    now[0] += KEEP_SECONDS
    assert recent.find("secret-token", ["me/a"]) == []


def test_a_fork_with_incomplete_details_is_not_remembered():
    recent = RecentForks()
    recent.remember("t", [
        {"full_name": "me/a", "parent": {"full_name": "up/a"}, "discovery_error": "HTTP 502"},
        {"full_name": "me/b"},
    ])

    assert recent.find("t", ["me/a", "me/b"]) == []


def test_only_a_limited_number_of_lists_is_kept():
    recent = RecentForks()
    fork = {"full_name": "me/a", "parent": {"full_name": "up/a", "default_branch": "main"}}
    for index in range(MAX_LISTS + 1):
        recent.remember(f"t{index}", [fork])

    assert recent.find("t0", ["me/a"]) == []
    assert len(recent.find(f"t{MAX_LISTS}", ["me/a"])) == 1
