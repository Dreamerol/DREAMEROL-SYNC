"""The desktop icon: python start.py --icon"""

import os
import subprocess
import sys

import pytest

import desktop_icon
import start


def read_icon(folder):
    script = (
        "$f = (New-Object -ComObject Shell.Application).NameSpace($env:ICON_FOLDER);"
        "$l = $f.ParseName($env:ICON_NAME + '.lnk').GetLink; $p = '';"
        "$n = $l.GetIconLocation([ref]$p);"
        "[Console]::OutputEncoding = [Text.Encoding]::UTF8;"
        "$l.Path; $l.Arguments; $l.WorkingDirectory; $p"
    )
    names = {"ICON_FOLDER": str(folder), "ICON_NAME": desktop_icon.NAME}
    return subprocess.run(
        ["powershell", "-NoProfile", "-Command", script],
        env={**os.environ, **names}, capture_output=True, check=True, timeout=60,
    ).stdout.decode("utf-8").splitlines()


@pytest.mark.skipif(sys.platform != "win32", reason="Only Windows has this icon")
def test_desktop_icon_starts_this_app(tmp_path, monkeypatch, capsys):
    folder = tmp_path / "Папка デスク & 100%"
    folder.mkdir()
    (folder / "icon.ico").write_bytes(desktop_icon.ICON.read_bytes())
    monkeypatch.setattr(desktop_icon, "ROOT", folder)
    monkeypatch.setattr(desktop_icon, "ICON", folder / "icon.ico")

    assert desktop_icon.create(folder) == 0
    assert desktop_icon.create(folder) == 0  # A second time replaces the icon.

    target, arguments, work_folder, picture = read_icon(folder)
    assert target.lower().endswith("cmd.exe")
    assert arguments == f'/c ""{sys.executable}" start.py || pause"'
    assert work_folder == str(folder)
    assert picture == str(folder / "icon.ico")
    assert "Double-click" in capsys.readouterr().out


def test_desktop_icon_is_made_only_when_asked_for(monkeypatch):
    made = []
    monkeypatch.setattr(desktop_icon, "create", lambda: made.append(True) or 0)
    monkeypatch.setattr(start, "prepare_python", lambda _root: None)
    monkeypatch.setattr(start, "run_app", lambda open_browser: None)

    assert start.main(["--no-browser"]) == 0
    assert made == []
    assert start.main(["--icon"]) == 0
    assert made == [True]



def test_desktop_icon_explains_why_it_was_not_made(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(desktop_icon.sys, "platform", "linux")
    assert desktop_icon.create(tmp_path) == 1
    assert "only for Windows" in capsys.readouterr().err

    monkeypatch.setattr(desktop_icon.sys, "platform", "win32")
    monkeypatch.setattr(desktop_icon.subprocess, "run", lambda *_a, **_k: subprocess.CompletedProcess([], 1))
    assert desktop_icon.create(tmp_path) == 1
    assert "could not be created" in capsys.readouterr().err


def test_icon_file_is_a_windows_icon():
    assert desktop_icon.ICON.read_bytes()[:4] == b"\x00\x00\x01\x00"
