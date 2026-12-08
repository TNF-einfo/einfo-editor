"""Assemble the Windows build of the submit program: the official embeddable Python + the runtime packages' wheels + the sources, packed into one zip.

    python freeze/build_win_py.py        # produces dist/einfo-submit-windows-x64-py.zip, then unpacks it into another folder for a smoke test

Smart App Control blocks unsigned PyInstaller exes; the official Python is signed by the Python Software Foundation and PyPI's Pillow has cloud reputation, so neither is blocked in practice.
The embeddable's URL and SHA-256 are pinned here; wheels follow the hashes in freeze/requirements-runtime-win.txt and are unpacked directly after downloading from PyPI (no pip install,
which would produce .pyc files and direct_url.json). Everything goes in one folder: the embeddable's default ._pth contains the "." line, so imports work. Standard library only.
"""
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY_URL = "https://www.python.org/ftp/python/3.14.10/python-3.14.10-embed-amd64.zip"
# Checked after download: the .exe, .dll and .pyd files inside all carry valid Python Software Foundation or Microsoft signatures
PY_SHA256 = "90905e64a840557d8c1bc4f5b74db3d7ee85e3ffb217611cac1c7813acea4159"
WHEEL_TAGS = ("-cp314-cp314-win_amd64.whl", "-py3-none-any.whl", "-py2.py3-none-any.whl")
LOCK = ROOT / "freeze" / "requirements-runtime-win.txt"
SOURCES = ("submit_docx.py", "submit_gdoc.py", "cms.py", "browser_session.py", "ga_report.py", "style_check.py", "gdoc_originals.py")
TEMPLATE = ROOT / "templates" / "交稿模板.docx"
OUT = ROOT / "dist" / "einfo-submit-windows-x64-py.zip"
STAMP = (1980, 1, 1, 0, 0, 0)        # fixed timestamps inside the zip, so the same sources produce the same hash


def sha256(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def fetch(url, dest, want):
    with urllib.request.urlopen(url, timeout=120) as r, open(dest, "wb") as f:
        shutil.copyfileobj(r, f)
    if sha256(dest) != want:
        sys.exit(f"hash mismatch, stopping: {url}")


def locked(text):
    """Lock file -> {package: (version, {sha256, ...})}."""
    out, name = {}, None
    for line in text.splitlines():
        m = re.match(r"^([A-Za-z0-9_.-]+)==([^\s;\\]+)", line)
        if m:
            name = m.group(1).lower()
            out[name] = (m.group(2), set())
        for h in re.findall(r"--hash=sha256:([0-9a-f]{64})", line):
            out[name][1].add(h)
    return out


def pick_wheel(files, hashes):
    """From the files PyPI lists, pick the wheel whose hash is in the lock file and whose tag fits Windows 3.14; a cp314-specific one is preferred over a generic one."""
    ok = [f for f in files if f["packagetype"] == "bdist_wheel" and f["digests"]["sha256"] in hashes
          and f["filename"].endswith(WHEEL_TAGS)]
    ok.sort(key=lambda f: not f["filename"].endswith(WHEEL_TAGS[0]))
    return ok[0] if ok else None


def write_zip(stage, out):
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for p in sorted(stage.rglob("*")):
            if p.is_file():
                info = zipfile.ZipInfo(p.relative_to(stage).as_posix(), STAMP)
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o644 << 16
                z.writestr(info, p.read_bytes())


def smoke(out, td):
    """Unpack into another folder, run the self-check and version with the python.exe inside, and compare against the source's VERSION."""
    check = td / "check"
    with zipfile.ZipFile(out) as z:
        z.extractall(check)
    py = check / "python.exe"
    run = lambda *a: subprocess.run([str(py), "-B", "-X", "utf8", str(check / "submit_docx.py"), *a],
                                    capture_output=True, cwd=check, timeout=300)
    sc = run("--selfcheck")
    if sc.returncode != 0:
        sys.exit("smoke test: --selfcheck failed\n" + sc.stderr.decode("utf-8", "replace")[-2000:])
    ver = run("--version").stdout.decode().strip()
    want = re.search(r'^VERSION = "([^"]+)"', (ROOT / "submit_docx.py").read_text(encoding="utf-8"), re.M).group(1)
    if ver != want:
        sys.exit(f"smoke test: --version printed {ver!r}, but the source says {want}")
    return ver


def main():
    lock = locked(LOCK.read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory() as tmp:
        td = Path(tmp)
        stage = td / "stage"
        emb = td / "embed.zip"
        fetch(PY_URL, emb, PY_SHA256)
        with zipfile.ZipFile(emb) as z:
            z.extractall(stage)
        for name, (ver, hashes) in sorted(lock.items()):
            with urllib.request.urlopen(f"https://pypi.org/pypi/{name}/{ver}/json", timeout=60) as r:
                w = pick_wheel(json.load(r)["urls"], hashes)
            if not w:
                sys.exit(f"{name}=={ver}: no wheel for Windows 3.14 whose hash is in the lock file")
            whl = td / w["filename"]
            fetch(w["url"], whl, w["digests"]["sha256"])
            with zipfile.ZipFile(whl) as z:
                z.extractall(stage)
        for s in SOURCES:
            shutil.copy2(ROOT / s, stage / s)
        (stage / "templates").mkdir()
        shutil.copy2(TEMPLATE, stage / "templates" / TEMPLATE.name)
        bad = [p.relative_to(stage).as_posix() for p in stage.rglob("*") if p.name in (".env", "__pycache__")]
        if bad:
            sys.exit(f"files that must not be in the package: {bad}")
        write_zip(stage, OUT)
        ver = smoke(OUT, td)
    print(f"{OUT} ({OUT.stat().st_size:,} bytes, SHA-256 {sha256(OUT)}), smoke test passed, submit program {ver}")


def _selftest():
    lock = locked("anyio==4.16.0 \\\n    --hash=sha256:" + "a" * 64 + " \\\n    --hash=sha256:" + "b" * 64 + "\n    # via httpx\n")
    assert lock == {"anyio": ("4.16.0", {"a" * 64, "b" * 64})}, lock
    f = lambda n, h, t="bdist_wheel": {"filename": n, "digests": {"sha256": h}, "packagetype": t}
    files = [f("p-1-py3-none-any.whl", "a" * 64), f("p-1-cp314-cp314-win_amd64.whl", "b" * 64),
             f("p-1-cp314-cp314-macosx_11_0_arm64.whl", "c" * 64), f("p-1.tar.gz", "d" * 64, "sdist")]
    assert pick_wheel(files, {"a" * 64, "b" * 64})["filename"].endswith("win_amd64.whl"), "a cp314-specific wheel is picked first"
    assert pick_wheel(files, {"a" * 64})["filename"].endswith("none-any.whl")
    assert pick_wheel(files, {"c" * 64, "d" * 64}) is None, "Mac wheels and source distributions are rejected"
    assert pick_wheel(files, set()) is None, "hashes missing from the lock file are rejected"
    print("build_win_py selftest ok")


if __name__ == "__main__":
    _selftest() if "--selftest" in sys.argv else main()
