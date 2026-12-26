"""The one-command start: python start.py"""

import asyncio
import socket
import subprocess
import sys
import urllib.request
from pathlib import Path

import pytest
from fastapi import FastAPI

import start

EXAMPLE = Path(start.__file__).with_name(".env.example").read_text(encoding="utf-8")
SECRET = "very-private-value"
FILLED = (
    "GITHUB_APP_CLIENT_ID=client\n"
    f"GITHUB_APP_CLIENT_SECRET={SECRET}\n"
    "BROKER_CALLBACK_URL=http://127.0.0.1:8000/auth/callback\n"
)


@pytest.fixture(autouse=True)
def no_settings_from_this_computer(monkeypatch):
    for name in start.REQUIRED_SETTINGS:
        monkeypatch.delenv(name, raising=False)


def free_port():
    with socket.socket() as sock:
        sock.bind((start.HOST, 0))
        return sock.getsockname()[1]


def test_missing_env_file_is_created_and_the_empty_values_are_named(tmp_path):
    (tmp_path / ".env.example").write_text(EXAMPLE, encoding="utf-8")

    with pytest.raises(start.StartError) as error:
        start.check_settings(tmp_path)

    assert (tmp_path / ".env").read_text(encoding="utf-8") == EXAMPLE
    assert "GITHUB_APP_CLIENT_ID" in str(error.value)
    assert "GITHUB_APP_CLIENT_SECRET" in str(error.value)
    assert "BROKER_CALLBACK_URL" not in str(error.value)


def test_existing_env_file_is_used_and_never_changed(tmp_path):
    (tmp_path / ".env").write_text(FILLED, encoding="utf-8")

    start.check_settings(tmp_path)

    assert (tmp_path / ".env").read_text(encoding="utf-8") == FILLED


def test_wrong_setting_is_explained_without_showing_secrets(tmp_path):
    (tmp_path / ".env").write_text(
        FILLED.replace("http://127.0.0.1:8000/", "http://example.com/"), encoding="utf-8"
    )

    with pytest.raises(start.StartError, match="callback_url") as error:
        start.check_settings(tmp_path)

    assert SECRET not in str(error.value)


def test_busy_port_is_reported():
    with socket.socket() as other:
        other.bind((start.HOST, 0))
        other.listen()
        port = other.getsockname()[1]
        with pytest.raises(start.StartError, match=f"Port {port} is used"):
            start.reserve_port(port)


def test_both_parts_run_together_and_stop_together():
    answers = []
    apps = []
    ports = []
    for name in ("broker", "dashboard"):
        app = FastAPI()
        app.get("/")(lambda name=name: {"part": name})
        sock = start.reserve_port(free_port())
        ports.append(sock.getsockname()[1])
        apps.append((app, sock))

    async def scenario():
        loop = asyncio.get_running_loop()

        def fetch_and_stop(stop):
            for port in ports:
                with urllib.request.urlopen(f"http://{start.HOST}:{port}/", timeout=10) as reply:
                    answers.append(reply.read().decode())
            stop()

        await start.serve(apps, lambda stop: loop.run_in_executor(None, fetch_and_stop, stop))

    original = {
        name: start.signal.getsignal(getattr(start.signal, name))
        for name in ("SIGINT", "SIGTERM", "SIGBREAK")
        if hasattr(start.signal, name)
    }
    try:
        asyncio.run(asyncio.wait_for(scenario(), timeout=30))
    finally:
        for name, handler in original.items():
            start.signal.signal(getattr(start.signal, name), handler)

    assert ["broker" in answers[0], "dashboard" in answers[1]] == [True, True]
    for port in ports:
        start.reserve_port(port).close()


def test_second_start_only_opens_the_running_app(monkeypatch, capsys):
    opened = []
    monkeypatch.setattr(start, "already_running", lambda: True)
    monkeypatch.setattr(start.webbrowser, "open", opened.append)
    monkeypatch.setattr(start, "check_settings", lambda root: pytest.fail("must not start again"))

    start.run_app(open_browser=True)

    assert opened == ["http://127.0.0.1:8001/"]
    assert "already running" in capsys.readouterr().out


def test_another_program_on_the_ports_is_not_taken_for_the_app(monkeypatch):
    monkeypatch.setattr(start, "_read", lambda url: "Some other page")
    assert start.already_running() is False


def test_first_start_creates_the_environment_and_installs_packages(tmp_path, monkeypatch):
    commands = []

    def fake_run(command, **options):
        commands.append(command[1:])
        return subprocess.CompletedProcess(command, 1 if "-c" in command else 0)

    monkeypatch.setattr(start, "has_packages", lambda: False)
    monkeypatch.setattr(start.subprocess, "run", fake_run)

    assert start.prepare_python(tmp_path) == start.venv_python(tmp_path)
    assert commands[0] == ["-m", "venv", str(tmp_path / ".venv")]
    assert commands[-1] == ["-m", "pip", "install", "-r", str(tmp_path / "requirements.txt")]


def test_ready_python_is_used_without_any_setup(tmp_path, monkeypatch):
    monkeypatch.setattr(start, "has_packages", lambda: True)
    monkeypatch.setattr(start, "_run", lambda command: pytest.fail("nothing to set up"))
    assert start.prepare_python(tmp_path) is None


def test_failed_setup_stops_with_a_clear_message(tmp_path, monkeypatch):
    monkeypatch.setattr(start, "has_packages", lambda: False)
    monkeypatch.setattr(
        start.subprocess, "run", lambda command, **_: subprocess.CompletedProcess(command, 1)
    )
    with pytest.raises(start.StartError, match="setup step failed"):
        start.prepare_python(tmp_path)


def test_help_works_from_any_folder(tmp_path):
    result = subprocess.run(
        [sys.executable, start.__file__, "--help"],
        cwd=tmp_path, capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0
    assert "--no-browser" in result.stdout
