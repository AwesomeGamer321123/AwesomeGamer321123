"""Installs what the bot needs, asks for anything missing, then runs it.

Double-click START-WINDOWS.bat or START-MAC.command, or run: python start.py
"""

import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
VENV = HERE / ".venv"
PYTHON = VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def main() -> int:
    if sys.version_info < (3, 10):
        print("This Python is too old. Install the newest one from https://www.python.org/downloads/")
        return 1
    os.chdir(HERE)
    first_time = not (VENV / "installed").exists()
    print("Installing what the bot needs (a few minutes the first time)..." if first_time else "Checking for updates...")
    try:
        if first_time:
            subprocess.run([sys.executable, "-m", "venv", "--clear", str(VENV)], check=True)
        # Upgrading every time keeps up with YouTube's frequent changes.
        subprocess.run([str(PYTHON), "-m", "pip", "install", "-q", "--disable-pip-version-check",
                        "--upgrade", "-r", "requirements.txt"], check=True)
        (VENV / "installed").touch()
    except subprocess.CalledProcessError:
        if first_time:
            print("\nInstalling failed. Check your internet connection and start again.")
            return 1
        print("Couldn't update right now. Starting with what's already installed.")
    if sys.platform == "darwin" and "SSL_CERT_FILE" not in os.environ:
        # Python from python.org has no certificates on a Mac until you install them.
        os.environ["SSL_CERT_FILE"] = subprocess.check_output(
            [str(PYTHON), "-m", "certifi"], text=True).strip()
    code = subprocess.run([str(PYTHON), "setup_wizard.py"]).returncode
    return code or subprocess.run([str(PYTHON), "bot.py"]).returncode


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nBot stopped.")
