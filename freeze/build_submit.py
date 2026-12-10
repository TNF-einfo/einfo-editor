"""Freeze the submit pipeline (`einfo_submit.py`) into a single executable, released to einfo-dist.

    python freeze/build_submit.py          # produces the file for whichever platform it runs on (PyInstaller cannot cross-compile)

Output goes to `dist/` (for a release it is placed in `release/pipeline-v<version>/`; the shell downloads it itself and it does not go into `mcpb/bin/`):
    macOS   -> einfo-submit-macos-arm64 / einfo-submit-macos-x64 (depending on which CPU it runs on)
    Windows -> einfo-submit-windows-x64.exe (not released: Windows uses a zip of the official Python assembled by freeze/build_win_py.py instead)

The build always happens in a dedicated clean venv (`.venv-build/`, rebuilt every time) and installs only the versions pinned in `freeze/requirements-build.txt` (`--require-hashes`).
Windows locally and Mac CI both run this script, so all three platforms install the same packages (Windows used to build in the workspace's shared venv while Mac CI installed the latest versions).
To upgrade packages: edit `freeze/requirements-build.in` and regenerate the lock file with the command at the top of that file.

Why freeze instead of rewriting in Node: one implementation, same input and same output (the precedent is the data-shorts renderer).

The binary also carries `cms.py` (password or browser login) and `browser_session.py` (reads the cookie from the dedicated Chrome / Edge / Firefox profile):
the Node shell's tools call them through `--tool`. `--selfcheck` verifies all three together, so running it after a build also verifies they were bundled in.
"""
import pathlib
import platform
import subprocess
import sys
import venv

from build_win_py import SOURCES   # same folder: this script runs as `python freeze/build_submit.py`

ROOT = pathlib.Path(__file__).resolve().parent.parent
VENV = ROOT / ".venv-build"
LOCK = ROOT / "freeze" / "requirements-build.txt"


def target_name():
    if sys.platform == "win32":
        return "einfo-submit-windows-x64.exe"
    if sys.platform == "darwin":
        return "einfo-submit-macos-arm64" if platform.machine() == "arm64" else "einfo-submit-macos-x64"
    return "einfo-submit-linux-x64"


def build_python():
    """Rebuild the dedicated venv and install from the lock file (pip stops if a hash does not match or the lock file misses a package), and return its python.
    It is built with the python running this script: Mac CI's x64 runs this script under arch -x86_64, so the venv it builds is x86_64 too."""
    venv.create(VENV, clear=True, with_pip=True)
    py = VENV / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    cmd = [str(py), "-m", "pip", "install", "--disable-pip-version-check", "--require-hashes", "-r", str(LOCK)]
    print("[build] >>", " ".join(cmd))
    if subprocess.run(cmd, cwd=str(ROOT)).returncode:
        raise SystemExit("[build] installing from the lock file failed")
    return py


def main():
    name = target_name()
    py = build_python()
    sep = ";" if sys.platform == "win32" else ":"      # the --add-data separator depends on the platform
    cmd = [str(py), "-m", "PyInstaller", "--noconfirm", "--clean", "--onefile",
           "--name", name.removesuffix(".exe"),
           # The token for reading Google Docs is exchanged by the Node shell and passed in, so the binary does not ship cryptography (a clean venv does not have it installed anyway; this is insurance)
           "--exclude-module", "cryptography",
           # Pillow pulls in any numpy installed in the environment (10.2 MB grows to 29.5 MB), which image compression does not need; a clean venv has none anyway
           "--exclude-module", "numpy",
           # Bundle the template too: only then can the frozen binary run --selfcheck (the release smoke test)
           "--add-data", f"{ROOT / 'templates' / '交稿模板.docx'}{sep}templates",
           # The watermark logo (spec 025), where watermark.py looks for it
           "--add-data", f"{ROOT / 'assets' / 'eic-logo-white.png'}{sep}assets",
           # The selftests --selfcheck runs live in tests/: name exactly the ones the Windows build ships (one list), so the
           # tests of tools outside the submit program never get in
           *[x for s in SOURCES if s.startswith("tests/test_") for x in ("--hidden-import", s.removesuffix(".py").replace("/", "."))],
           str(ROOT / "einfo_submit.py")]
    print("[build] >>", " ".join(cmd))
    if subprocess.run(cmd, cwd=str(ROOT)).returncode:
        raise SystemExit("[build] PyInstaller failed")

    out = ROOT / "dist" / name
    print(f"[build] DONE -> {out}  ({out.stat().st_size / 1_048_576:.1f} MB)")
    # Smoke test: the frozen binary runs the golden test once (no network), then prints its version
    r = subprocess.run([str(out), "--selfcheck"], capture_output=True, text=True)
    print("[build] selfcheck:", (r.stdout or r.stderr).strip()[-300:])
    if r.returncode:
        raise SystemExit("[build] frozen binary selfcheck failed")
    v = subprocess.run([str(out), "--version"], capture_output=True, text=True)
    print("[build] version:", v.stdout.strip())


if __name__ == "__main__":
    main()
