"""Regression tests for discovery, history and merge failures."""

from pathlib import Path
from unittest.mock import Mock

import pytest
import requests
from fastapi.testclient import TestClient

from api.app import app
from api.sync_history import SyncHistoryStore
from fork_sync.synchronizer import ForkSynchronizer


def http_error(status_code, message="blocked", headers=None):
    response = requests.Response()
    response.status_code = status_code
    response._content = f'{{"message": "{message}"}}'.encode()
    response.headers.update(headers or {})
    return requests.HTTPError(str(status_code), response=response)


class FakeGitHub:
    """GitHub account whose forks are all behind until they are merged."""

    def __init__(self, count=3, broken=None):
        self.session = Mock()
        self.names = [f"me/r{i}" for i in range(count)]
        self.broken = broken or {}
        self.behind = {name: 2 for name in self.names}
        self.merge_response = {"merge_type": "fast-forward"}
        self.requests = 0

    def get_authenticated_user(self):
        self.requests += 1
        return {"login": "me"}

    def list_repositories(self):
        self.requests += 1
        return [{"full_name": name, "fork": True, "default_branch": "main"} for name in self.names]

    def get_repository(self, name):
        self.requests += 1
        if name in self.broken:
            raise self.broken[name]
        return {
            "full_name": name,
            "fork": True,
            "default_branch": "main",
            "parent": {"full_name": "up/repo", "default_branch": "main"},
        }

    def compare_upstream(self, fork_full_name, **_):
        self.requests += 1
        return {"ahead_by": 0, "behind_by": self.behind[fork_full_name]}

    def merge_upstream(self, name, branch):
        self.requests += 1
        if self.merge_response["merge_type"] != "none":
            self.behind[name] = 0
        return self.merge_response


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


def post_sync(client, **payload):
    return client.post("/api/sync", json=payload, headers={"Authorization": "Bearer t"})


def sync_live(client, names):
    return post_sync(client, dry_run=False, confirmation="SYNC", repositories=names)


@pytest.mark.parametrize("status_code", [403, 451, 502])
def test_one_inaccessible_fork_does_not_block_the_others(client, use_github, status_code):
    github = use_github(FakeGitHub(broken={"me/r1": http_error(status_code)}))

    listing = post_sync(client, dry_run=True, mode="list")
    assert listing.status_code == 200
    assert [item["repository"] for item in listing.json()["results"]] == github.names
    assert listing.json()["diagnostics"]["valid_forks"] == 2
    assert listing.json()["diagnostics"]["unavailable_forks"] == 1

    checks = post_sync(client, dry_run=True, repositories=github.names).json()["results"]
    assert [item["status"] for item in checks] == ["behind", "error", "behind"]
    assert "blocked" in checks[1]["message"]

    synced = sync_live(client, github.names).json()["results"]
    assert [item["status"] for item in synced] == ["synced", "error", "synced"]


@pytest.mark.parametrize(
    "error",
    [
        http_error(401),
        http_error(429),
        http_error(403, "API rate limit exceeded"),
        http_error(403, headers={"X-RateLimit-Remaining": "0"}),
    ],
)
def test_token_and_rate_limit_failures_still_stop_discovery(error):
    with pytest.raises(requests.HTTPError):
        ForkSynchronizer(FakeGitHub(broken={"me/r1": error})).get_forks()


def test_batch_check_loads_only_the_requested_forks(client, use_github):
    github = use_github(FakeGitHub(count=100))

    response = post_sync(client, dry_run=True, repositories=github.names[:10])

    assert len(response.json()["results"]) == 10
    # user + repository list + (details and comparison for each requested fork)
    assert github.requests == 1 + 1 + 10 * 2


def test_merge_that_changed_nothing_is_not_reported_as_synced(client, use_github):
    github = use_github(FakeGitHub(count=1))
    github.merge_response = {"merge_type": "none"}

    result = sync_live(client, ["me/r0"]).json()["results"][0]

    assert result["status"] == "error"
    assert "still 2 upstream commit(s) behind" in result["message"]
    assert result["last_successful_sync"] is None


def test_merge_that_changed_nothing_on_a_current_fork_is_up_to_date():
    github = FakeGitHub(count=1)
    github.merge_response = {"merge_type": "none"}
    github.compare_upstream = Mock(
        side_effect=[{"ahead_by": 0, "behind_by": 1}, {"ahead_by": 0, "behind_by": 0}]
    )
    synchronizer = ForkSynchronizer(github)

    assert synchronizer.sync_fork(synchronizer.get_forks()[0])["status"] == "up-to-date"


def test_history_write_failure_does_not_hide_a_successful_sync(client, use_github, monkeypatch):
    use_github(FakeGitHub(count=1))
    monkeypatch.setattr(SyncHistoryStore, "_save", Mock(side_effect=PermissionError("locked")))

    response = sync_live(client, ["me/r0"])

    assert response.status_code == 200
    assert response.json()["history_saved"] is False
    assert response.json()["results"][0]["status"] == "synced"
    assert response.json()["results"][0]["last_successful_sync"]


def test_history_endpoint_reports_a_rejected_token(client, use_github):
    github = use_github(FakeGitHub())
    github.get_authenticated_user = Mock(side_effect=http_error(401))

    response = client.get("/api/history", headers={"Authorization": "Bearer t"})

    assert response.status_code == 401
    assert response.json()["state"] == "REAUTH_REQUIRED"


@pytest.mark.parametrize("live", [False, True])
def test_sign_in_rejected_half_way_through_the_check_stops_everything(client, use_github, live):
    github = use_github(FakeGitHub(count=3))
    compare = github.compare_upstream

    def reject_the_second(fork_full_name, **kwargs):
        if fork_full_name == "me/r1":
            raise http_error(401, "Bad credentials")
        return compare(fork_full_name, **kwargs)

    github.compare_upstream = reject_the_second
    github.merge_upstream = Mock()
    body = {"dry_run": not live, "repositories": github.names, **({"confirmation": "SYNC"} if live else {})}

    response = client.post("/api/sync", headers={"Authorization": "Bearer t"}, json=body)

    assert response.status_code == 401
    assert response.json()["state"] == "REAUTH_REQUIRED"
    github.merge_upstream.assert_not_called()


def test_missing_workflows_permission_is_not_a_sign_in_problem(client, use_github):
    github = use_github(FakeGitHub(count=1))
    github.merge_upstream = Mock(side_effect=http_error(
        422, "refusing to allow a GitHub App to create or update workflow without workflows permission"
    ))

    response = sync_live(client, ["me/r0"])

    assert response.status_code == 200
    assert "state" not in response.json()
    assert response.json()["results"][0]["status"] == "error"
    assert "HTTP 422: refusing to allow a GitHub App" in response.json()["results"][0]["message"]


def test_unreadable_history_is_not_overwritten(tmp_path, monkeypatch):
    store = SyncHistoryStore(tmp_path / "h.json")
    store.record_success("me", "me/a")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_text", Mock(side_effect=PermissionError("locked")))
        assert store.get_map("me") == {}
        with pytest.raises(PermissionError):
            store.record_success("me", "me/b")

    assert list(store.get_map("me")) == ["me/a"]


@pytest.mark.parametrize("content", [b'{"accounts": {"me"', b"[]", b'{"accounts": []}', b"\xff\xfe"])
def test_damaged_history_is_kept_aside_before_starting_a_new_one(tmp_path, content):
    path = tmp_path / "h.json"
    path.write_bytes(content)
    store = SyncHistoryStore(path)

    assert store.get_map("me") == {}
    store.record_success("me", "me/a")

    assert list(store.get_map("me")) == ["me/a"]
    backups = list(tmp_path.glob("h.json.corrupt-*"))
    assert [backup.read_bytes() for backup in backups] == [content]


def test_fork_list_includes_the_upstream_repository(client, use_github):
    use_github(FakeGitHub(count=2, broken={"me/r1": http_error(451)}))

    results = post_sync(client, dry_run=True, mode="list").json()["results"]

    assert results[0]["upstream_full_name"] == "up/repo"
    assert "upstream_full_name" not in results[1]
