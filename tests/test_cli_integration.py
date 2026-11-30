import main


class FakeSession:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


class FakeGitHubClient:
    instances = []

    def __init__(self, token):
        self.token = token
        self.session = FakeSession()
        type(self).instances.append(self)

    def get_authenticated_user(self):
        return {"login": "octocat"}


class FakeSynchronizer:
    instances = []

    def __init__(self, github_client):
        self.github = github_client
        type(self).instances.append(self)

    def get_forks(self):
        return [
            {"full_name": "octocat/demo-fork", "fork": True, "parent": {}},
        ]

    def sync_all(self, forks=None):
        return [{"repository": "octocat/demo-fork", "status": "synced"}]


class FakeAccountManager:
    def list_accounts(self):
        return []


def setup_fake_cli(monkeypatch, token="fake-token"):
    FakeGitHubClient.instances.clear()
    FakeSynchronizer.instances.clear()

    monkeypatch.setattr(main, "GitHubClient", FakeGitHubClient)
    monkeypatch.setattr(main, "ForkSynchronizer", FakeSynchronizer)
    monkeypatch.setattr(main, "AccountManager", FakeAccountManager)
    monkeypatch.setattr(main, "load_dotenv", lambda: None)
    monkeypatch.setattr(main, "confirm_synchronization", lambda forks: True)

    if token is None:
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    else:
        monkeypatch.setenv("GITHUB_TOKEN", token)


def test_cli_runs_successful_workflow_without_network(monkeypatch, capsys):
    setup_fake_cli(monkeypatch)

    result = main.main([])

    captured = capsys.readouterr()
    client = FakeGitHubClient.instances[0]

    assert result == 0
    assert "GitHub account: octocat" in captured.out
    assert "Selected 1 fork repository/repositories." in captured.out
    assert "octocat/demo-fork: synced" in captured.out
    assert len(FakeSynchronizer.instances) == 1
    assert client.session.closed


def test_cli_exits_when_token_is_missing(monkeypatch, capsys):
    setup_fake_cli(monkeypatch, token=None)

    result = main.main([])

    captured = capsys.readouterr()
    assert result == 1
    assert "No token configured" in captured.err
    assert FakeGitHubClient.instances == []


def test_cli_closes_session_if_authentication_fails(monkeypatch, capsys):
    setup_fake_cli(monkeypatch)
    closed = []

    class TrackingSession(FakeSession):
        def close(self):
            super().close()
            closed.append(True)

    class FailingGitHubClient(FakeGitHubClient):
        def __init__(self, token):
            super().__init__(token)
            self.session = TrackingSession()

        def get_authenticated_user(self):
            raise RuntimeError("fake API failure")

    monkeypatch.setattr(main, "GitHubClient", FailingGitHubClient)

    result = main.main([])

    captured = capsys.readouterr()
    assert result == 1
    assert "Unexpected error: fake API failure" in captured.err
    assert closed == [True]
