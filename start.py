"""Start DREAMEROL SYNC with one command: python start.py

Starts the sign-in service (Auth Broker) and the dashboard together, opens the
browser, and stops both with Ctrl+C. The first run also prepares .venv.
"""

import argparse
import asyncio
import importlib.util
import os
import shutil
import signal
import socket
import subprocess
import sys
import urllib.request
import webbrowser
from pathlib import Path

import desktop_icon

ROOT = Path(__file__).resolve().parent
HOST = "127.0.0.1"
BROKER_PORT = 8000
DASHBOARD_PORT = 8001
REQUIRED_MODULES = ("fastapi", "uvicorn", "dotenv", "requests", "keyring")
REQUIRED_SETTINGS = (
    "GITHUB_APP_CLIENT_ID",
    "GITHUB_APP_CLIENT_SECRET",
    "BROKER_CALLBACK_URL",
)


class StartError(Exception):
    """The app cannot start; the message tells the user what to do."""


def venv_python(root):
    """Return the Python program inside the project's virtual environment."""
    if os.name == "nt":
        return root / ".venv" / "Scripts" / "python.exe"
    return root / ".venv" / "bin" / "python"


def has_packages():
    return all(importlib.util.find_spec(name) for name in REQUIRED_MODULES)


def prepare_python(root):
    """Return the Python to continue with, or None to stay in this one."""
    python = venv_python(root)
    in_venv = Path(sys.prefix).resolve() == (root / ".venv").resolve()
    if not python.is_file():
        if has_packages():
            return None
        print("First start: creating the .venv folder...")
        _run([sys.executable, "-m", "venv", str(root / ".venv")])
    check = "import " + ", ".join(REQUIRED_MODULES)
    if subprocess.run([str(python), "-c", check], capture_output=True).returncode:
        print("Installing the required packages. This can take a few minutes...")
        _run([str(python), "-m", "pip", "install", "-r", str(root / "requirements.txt")])
    return None if in_venv else python


def _run(command):
    if subprocess.run(command).returncode:
        raise StartError("The setup step failed. See the message above.")


def check_settings(root):
    """Make sure .env has what the sign-in service needs, without showing values."""
    from dotenv import dotenv_values

    from auth_broker.config import BrokerConfig

    env_file = root / ".env"
    if not env_file.is_file():
        shutil.copyfile(root / ".env.example", env_file)
        print("Created .env from .env.example.")
    settings = {k: v or "" for k, v in dotenv_values(env_file).items()}
    settings.update(os.environ)
    missing = [
        name
        for name in REQUIRED_SETTINGS
        if not settings.get(name, "").strip() or settings[name].startswith("your_")
    ]
    if missing:
        raise StartError(
            "Fill in these values in the .env file, then run this command again:\n  "
            + "\n  ".join(missing)
        )
    try:
        BrokerConfig.from_env(settings)
    except ValueError as error:
        raise StartError(f"Check the .env file: {error}") from None


def _read(url):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=3) as response:
            return response.read().decode("utf-8", "replace")
    except (OSError, ValueError):
        return ""


def already_running():
    return '"ok"' in _read(f"http://{HOST}:{BROKER_PORT}/healthz") and "DREAMEROL" in _read(
        f"http://{HOST}:{DASHBOARD_PORT}/"
    )


def reserve_port(port):
    """Return a socket bound to the port, or raise when another program has it."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if os.name == "nt":
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    else:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind((HOST, port))
    except OSError:
        sock.close()
        raise StartError(
            f"Port {port} is used by another program. Close that program and try again."
        ) from None
    return sock


async def serve(apps, on_ready):
    """Run (app, socket) pairs together until one of them stops."""
    import uvicorn

    servers = [
        uvicorn.Server(
            uvicorn.Config(app, log_level="warning", timeout_graceful_shutdown=5)
        )
        for app, _ in apps
    ]

    def stop(*_):
        for server in servers:
            server.should_exit = True

    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), stop)

    # _serve is serve() without its own signal handling, which supports one server only.
    tasks = [
        asyncio.create_task(server._serve([sock]))
        for server, (_, sock) in zip(servers, apps)
    ]
    try:
        while not all(server.started for server in servers):
            if any(task.done() for task in tasks):
                raise StartError("The app could not start. See the message above.")
            await asyncio.sleep(0.05)
        on_ready(stop)
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        stop()
        await asyncio.gather(*tasks, return_exceptions=True)


def run_app(open_browser):
    from dotenv import load_dotenv

    url = f"http://{HOST}:{DASHBOARD_PORT}/"
    if already_running():
        print(f"DREAMEROL SYNC is already running: {url}")
        if open_browser:
            webbrowser.open(url)
        return

    check_settings(ROOT)
    broker_socket = reserve_port(BROKER_PORT)
    try:
        dashboard_socket = reserve_port(DASHBOARD_PORT)
    except StartError:
        broker_socket.close()
        raise

    # Personal use on this computer: keep the sign-in, unless .env says otherwise.
    load_dotenv(ROOT / ".env")
    os.environ.setdefault("REMEMBER_SIGN_IN", "true")

    from api.app import app as dashboard
    from auth_broker.app import create_app

    def ready(_stop):
        print(f"DREAMEROL SYNC is running: {url}")
        print("Keep this window open. Press Ctrl+C to stop.", flush=True)
        if open_browser:
            webbrowser.open(url)

    asyncio.run(serve([(create_app(), broker_socket), (dashboard, dashboard_socket)], ready))
    print("DREAMEROL SYNC has stopped.")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Start DREAMEROL SYNC.")
    parser.add_argument(
        "--no-browser", action="store_true", help="Do not open the browser."
    )
    parser.add_argument("--icon", action="store_true", help="Put an icon on the desktop (Windows).")
    args = parser.parse_args(argv)
    if args.icon:
        return desktop_icon.create()
    if sys.version_info < (3, 11):
        print("Python 3.11 or newer is required.", file=sys.stderr)
        return 1
    os.chdir(ROOT)
    try:
        python = prepare_python(ROOT)
        if python is not None:
            command = [str(python), str(ROOT / "start.py")]
            return _hand_over(command + (["--no-browser"] if args.no_browser else []))
        run_app(open_browser=not args.no_browser)
    except StartError as error:
        print(error, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 1
    return 0


def _hand_over(command):
    """Run the app in .venv; Ctrl+C reaches it directly, so only wait here."""
    process = subprocess.Popen(command)
    while True:
        try:
            return process.wait()
        except KeyboardInterrupt:
            continue


if __name__ == "__main__":
    raise SystemExit(main())
