"""Put an icon on the desktop that starts the app: python start.py --icon"""

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
NAME = "DREAMEROL SYNC"
ICON = ROOT / "assets" / "icon.ico"
# The values come from the environment, so no name of a folder can change the script.
# Shell.Application is used because it also accepts names in any alphabet.
SCRIPT = """
$ErrorActionPreference = 'Stop'
$folder = $env:ICON_FOLDER
if (-not $folder) { $folder = [Environment]::GetFolderPath('Desktop') }
$file = Join-Path $folder ($env:ICON_NAME + '.lnk')
[IO.File]::WriteAllBytes($file, [byte[]]@())
$shell = New-Object -ComObject Shell.Application
$link = $shell.NameSpace($folder).ParseName($env:ICON_NAME + '.lnk').GetLink
$link.Path = Join-Path $env:SystemRoot 'System32\\cmd.exe'
$link.Arguments = '/c ""' + $env:ICON_PYTHON + '" start.py || pause"'
$link.WorkingDirectory = $env:ICON_ROOT
$link.Description = 'Start ' + $env:ICON_NAME
$link.SetIconLocation($env:ICON_PICTURE, 0)
$link.Save($file)
"""


def create(folder=""):
    """Create the icon, on the desktop or in another folder; return the exit code."""
    if sys.platform != "win32":
        print("The desktop icon is only for Windows. Start the app with: python start.py", file=sys.stderr)
        return 1
    values = {
        "ICON_FOLDER": str(folder),
        "ICON_NAME": NAME,
        "ICON_PICTURE": str(ICON),
        "ICON_PYTHON": sys.executable,
        "ICON_ROOT": str(ROOT),
    }
    command = ["powershell", "-NoProfile", "-NonInteractive", "-Command", SCRIPT]
    try:
        done = subprocess.run(
            command, env={**os.environ, **values}, capture_output=True, timeout=60
        ).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        done = False
    if not done:
        print("The icon could not be created. Start the app with: python start.py", file=sys.stderr)
        return 1
    print(f"The icon {NAME} is on your desktop. Double-click it to start the app.")
    print("If you move the project folder, run this command again.")
    return 0
