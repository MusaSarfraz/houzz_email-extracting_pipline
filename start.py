"""Start Lead Desk:   python start.py

The first run sets everything up in a private .venv folder next to this file
(packages, plus the Chromium browser the Houzz scraper uses). That takes a few
minutes. Later runs skip straight to opening the app in your browser.

Options:
    python start.py --no-browser     start without opening a browser tab

Uses only the Python standard library, so it works before anything is installed.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VENV = ROOT / ".venv"
VPY = VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
REQS = ROOT / "requirements.txt"
REQS_STAMP = VENV / ".installed-requirements"
CHROMIUM_STAMP = VENV / ".chromium-ok"


def fail(msg: str) -> None:
    print(f"\n{msg}\n", file=sys.stderr)
    if os.name == "nt" and sys.stdin and sys.stdin.isatty():
        input("Press Enter to close this window.")
    sys.exit(1)


def run(cmd: list[str], what: str) -> None:
    if subprocess.call(cmd, cwd=ROOT) != 0:
        fail(f"{what} failed. Check your internet connection and run start.py again.")


def main() -> None:
    if sys.version_info < (3, 10):
        fail("Lead Desk needs Python 3.10 or newer. Get it from https://www.python.org/downloads/")

    # 1. Private environment (first run only)
    if not VPY.exists():
        print("Setting up Lead Desk for the first time. This takes a few minutes...")
        if VENV.exists():                       # half-made by an interrupted run
            shutil.rmtree(VENV, ignore_errors=True)
        run([sys.executable, "-m", "venv", str(VENV)], "Creating the .venv folder")

    # 2. Packages: reinstall only when requirements.txt has changed
    reqs = REQS.read_bytes()
    if not REQS_STAMP.exists() or REQS_STAMP.read_bytes() != reqs:
        print("Installing packages...")
        pip = [str(VPY), "-m", "pip", "--disable-pip-version-check", "-q"]
        run(pip + ["install", "--upgrade", "pip"], "Updating pip")
        run(pip + ["install", "-r", str(REQS)], "Installing packages")
        REQS_STAMP.write_bytes(reqs)

    # 3. Chromium for the Houzz scraper (first run only)
    if not CHROMIUM_STAMP.exists():
        print("Downloading the Chromium browser used by the Houzz scraper...")
        cmd = [str(VPY), "-m", "playwright", "install", "chromium"]
        if sys.platform.startswith("linux"):
            # Also pulls the system libraries Chromium needs (may ask for sudo).
            if subprocess.call(cmd[:-1] + ["--with-deps", "chromium"], cwd=ROOT) == 0:
                CHROMIUM_STAMP.touch()
        if not CHROMIUM_STAMP.exists():
            run(cmd, "Downloading Chromium")
            CHROMIUM_STAMP.touch()

    # 4. Run the app inside the environment
    try:
        code = subprocess.call([str(VPY), "-m", "app", *sys.argv[1:]], cwd=ROOT)
    except KeyboardInterrupt:
        code = 0
    sys.exit(code)


if __name__ == "__main__":
    main()
