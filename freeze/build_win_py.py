"""Assemble the Windows build of the submit program: the official embeddable Python + the runtime packages' wheels + the sources, packed into one zip.

    python freeze/build_win_py.py        # produces dist/einfo-submit-windows-x64-py.zip, then unpacks it into another folder for a smoke test

Smart App Control blocks unsigned PyInstaller exes; the official Python is signed by the Python Software Foundation and PyPI's Pillow has cloud reputation, so neither is blocked in practice.
The embeddable's URL and SHA-256 are pinned here; wheels follow the hashes in freeze/requirements-runtime-win.txt and are unpacked directly after downloading from PyPI (no pip install,
which would produce .pyc files and direct_url.json). Everything goes in one folder: the embeddable's default ._pth contains the "." line, so imports work. Standard library only.
"""
import ast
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
SOURCES = ("einfo_submit.py", "submit_gdoc.py", "cms.py", "browser_session.py", "ga_report.py", "style_check.py", "gdoc_originals.py",
           "watermark.py", "weekly.py", "proofread.py",
           "submit_docx.py",         # the entry the shells run (py/submit_docx.py); it runs einfo_submit.py
           # the selftests ship too: --selfcheck runs them, after every update on the editors' machines and in the smoke test
           "tests/__init__.py", "tests/test_einfo_submit.py", "tests/test_submit_gdoc.py", "tests/test_cms.py",
           "tests/test_browser_session.py", "tests/test_ga_report.py", "tests/test_style_check.py", "tests/test_gdoc_originals.py",
           "tests/test_watermark.py", "tests/test_weekly.py", "tests/test_proofread.py")
LOGO = ROOT / "assets" / "eic-logo-white.png"      # spec 025: watermark.py reads it from assets/ next to itself
TEMPLATE = ROOT / "templates" / "交稿模板.docx"
# The zip holds it under an ASCII name, like everything else in it: the shells unpack with tar.exe, which on a Windows set to
# the UTF-8 code page (65001) skips a CJK file name and then fails the whole unpack. tests/test_einfo_submit.py looks for it.
ZIP_TEMPLATE = "templates/submission-template.docx"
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


def non_ascii(stage):
    """Paths under the stage folder that are not plain ASCII; the zip must have none (see ZIP_TEMPLATE)."""
    return sorted(p.relative_to(stage).as_posix() for p in stage.rglob("*") if not p.relative_to(stage).as_posix().isascii())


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
    """Unpack into another folder and run the self-check with the python.exe inside through submit_docx.py, the entry the
    shells run; both entries must print the source's VERSION."""
    check = td / "check"
    with zipfile.ZipFile(out) as z:
        z.extractall(check)
    py = check / "python.exe"
    run = lambda entry, *a: subprocess.run([str(py), "-B", "-X", "utf8", str(check / entry), *a],
                                           capture_output=True, cwd=check, timeout=300)
    sc = run("submit_docx.py", "--selfcheck")
    if sc.returncode != 0:
        sys.exit("smoke test: --selfcheck failed\n" + sc.stderr.decode("utf-8", "replace")[-2000:])
    want = re.search(r'^VERSION = "([^"]+)"', (ROOT / "einfo_submit.py").read_text(encoding="utf-8"), re.M).group(1)
    for entry in ("submit_docx.py", "einfo_submit.py"):
        ver = run(entry, "--version").stdout.decode().strip()
        if ver != want:
            sys.exit(f"smoke test: {entry} --version printed {ver!r}, but the source says {want}")
    return want


def local_modules(entry="submit_docx"):
    """The repo's own modules the submit program can import, from any import statement (function bodies too). Each must be in
    SOURCES: the Windows build has no others, so a missing one fails only at the line that needs it (cms.tag_page once
    needed cc_images, and related posts silently never attached on Windows)."""
    def file_of(name):                                     # a module file, or a package's __init__.py, or None for others
        base = ROOT / name.replace(".", "/")
        return next((p for p in (base.with_suffix(".py"), base / "__init__.py") if p.is_file()), None)

    seen, todo = set(), [entry]
    while todo:
        name = todo.pop()
        parts = name.split(".")
        todo += [".".join(parts[:i]) for i in range(1, len(parts))]   # importing tests.test_x runs tests/__init__.py first
        path = file_of(name)
        if name in seen or path is None:
            continue
        seen.add(name)
        for n in ast.walk(ast.parse(path.read_bytes())):     # bytes: the parser handles a BOM or coding line, as Python does
            if isinstance(n, ast.Import):
                todo += [a.name for a in n.names]
            elif isinstance(n, ast.ImportFrom) and n.module and not n.level:
                todo += [n.module] + ["%s.%s" % (n.module, a.name) for a in n.names]   # from pkg import submodule
    return {file_of(name).relative_to(ROOT).as_posix() for name in seen}


def main():
    missing = local_modules() - set(SOURCES)
    if missing:
        sys.exit("SOURCES lacks modules the submit program imports: %s" % ", ".join(sorted(missing)))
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
        if (stage / "tests").exists():                   # the selftests' package would mix with a wheel's own top-level tests/
            sys.exit("a runtime wheel ships a top-level tests/ package, which would collide with the selftests")
        for s in SOURCES:
            (stage / s).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / s, stage / s)
        (stage / "templates").mkdir()
        shutil.copy2(TEMPLATE, stage / ZIP_TEMPLATE)
        (stage / "assets").mkdir()
        shutil.copy2(LOGO, stage / "assets" / LOGO.name)
        bad = [p.relative_to(stage).as_posix() for p in stage.rglob("*") if p.name in (".env", "__pycache__")]
        if bad:
            sys.exit(f"files that must not be in the package: {bad}")
        if non_ascii(stage):
            sys.exit(f"file names tar.exe cannot unpack on a UTF-8 code page: {non_ascii(stage)}")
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
    assert local_modules() == set(SOURCES), "SOURCES and the modules the submit program imports differ: missing %s, unused %s" % (
        sorted(local_modules() - set(SOURCES)), sorted(set(SOURCES) - local_modules()))
    with tempfile.TemporaryDirectory() as d:                 # the zip may hold only ASCII names
        (Path(d) / "templates").mkdir()
        for name in ("einfo_submit.py", ZIP_TEMPLATE, "templates/交稿模板.docx"):
            (Path(d) / name).write_bytes(b"")
        assert non_ascii(Path(d)) == ["templates/交稿模板.docx"], non_ascii(Path(d))
    assert ZIP_TEMPLATE.isascii()
    print("build_win_py selftest ok")


if __name__ == "__main__":
    _selftest() if "--selftest" in sys.argv else main()
