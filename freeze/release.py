"""Release the submit binary to the public einfo-dist.

    python freeze/release.py keygen [key file]                  # make the signing key (password-protected PEM) and print the public key to paste into the shell
    python freeze/release.py pack-check [shell folder]          # before `mcpb pack`: stop when node_modules or a local JSON file is missing
    python freeze/release.py preflight --mac-run <run id> [--mac-repo owner/repo]   # preflight: working tree, whether HEAD is pushed, the Mac CI headSha, push activity
                                                                       # (--mac-repo: the run is in the packaging repository; it must be private and writable by maintainers only)
    python freeze/release.py scan <file or folder...>           # secret scan: unpack PyInstaller archives and zips and scan every entry, printing only hit or no hit, never values
    python freeze/release.py manifest <release folder> --cms-site {test,prod} [--min-shell X] [--shell-latest X] [--disabled text]   # make latest.json (min_shell defaults to 0.10.0 and may not be lower; prod needs >= 0.11.0;
                                                                       # shell_latest defaults to the shell in mcpb/manifest.json; a lower one, not below min_shell, silences the reinstall reminder)
    python freeze/release.py sign <release folder> [--key key file]   # signed by the maintainer in person: terminal or SSH, passphrase typed on the keyboard
    python freeze/release.py upload <release folder> --notes one-line change [--draft] [--dry-run]   # only five files allowed; verify the signature, rescan, then gh release create (--draft: not published, for a check first)
    python freeze/release.py verify <version>                   # download from the public URL without GitHub credentials, verify signature and SHA-256, then run the shell with an empty cache;
                                                                # and reminds you (read through gh) when the public source repo does not match this release
    python freeze/release.py --selftest                         # no network

The release folder (e.g. `release/pipeline-v0.10.0/`, gitignored) holds only five files: two Mac binaries, the Windows zip, `latest.json` and `latest.json.sig`.
latest.json also has a `windows-x64` placeholder entry for old shells (OLD_SHELL_PLACEHOLDER), with no file and no upload.
keygen and sign run only in a terminal: the passphrase is typed on the keyboard only, never taken from command-line arguments or environment variables, and the commands refuse to run outside a terminal.
Run them in PowerShell or Windows Terminal; a Git Bash window does not count as a terminal. Needs `cryptography`; scanning the Mac binaries also needs PyInstaller.
"""
import argparse
import base64
import contextlib
import datetime
import hashlib
import io
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
REPO = "TNF-einfo/einfo-cms-mcp"
# The only repositories preflight reads a Mac build run from. The second is a private copy of REPO under the maintainer's own
# account, where build-macos-submit runs when the organization's Actions minutes are used up
MAC_REPOS = (REPO, "gassao1998/einfo-cms-mcp-macbuild")
DIST_REPO = "TNF-einfo/einfo-dist"
DIST_URL = "https://github.com/" + DIST_REPO
PUBLIC_REPO = "TNF-einfo/einfo-editor"        # the public source: each release's tracked files, exported as one commit
# Only these accounts are allowed in the push activity and as writers of the packaging repository (release step 0). An account without two-step verification that pushed also stops the release for a check
MAINTAINERS = {"gassao1998"}
WIN_ZIP = "einfo-submit-windows-x64-py.zip"   # official embeddable Python + packages + sources, assembled by freeze/build_win_py.py
# File names and keys must match the shell's assetName and platformKey (mcpb/submit/update.mjs; --selftest cross-checks with node)
PKEYS = {WIN_ZIP: "windows-x64-py", "einfo-submit-macos-arm64": "macos-arm64", "einfo-submit-macos-x64": "macos-x64"}
UPLOADS = tuple(PKEYS) + ("latest.json", "latest.json.sig")      # only these five files may be uploaded; anything else in the folder stops the release
# Placeholder for old shells: shells 0.9.1-0.9.3 look only at windows-x64 and require an .exe file name; on a mismatch they drop the whole latest.json and never receive min_shell.
# Keeping this entry lets old shells accept the document and then be stopped by min_shell without downloading. The values are copied from the 0.9.4 exe.
# It has no file and is not uploaded: the allowlist, the size and SHA-256 checks and verify's downloads all go through PKEYS and UPLOADS only, so none of them touch it
OLD_SHELL_PLACEHOLDER = {"windows-x64": {"name": "einfo-submit-windows-x64.exe", "size": 17730838,
                                         "sha256": "5c1dbdd9d5fca0e6cd1973099f094209dc06970ead359407935e3d48aad2d0c2"}}
DEFAULT_KEY = os.path.join(os.path.expanduser("~"), "secrets", "einfo-dist-signing.pem")
SHELL_UPDATE = ROOT / "mcpb" / "submit" / "update.mjs"           # the shell's hard-coded public key lives here (RELEASE_PUBKEY_X)
# Default value and floor for latest.json's min_shell: an older shell that is not stopped would download the placeholder's nonexistent exe. Raise it when the binary needs a newer shell
MIN_SHELL = "0.10.0"
CMS_SITES = ("test", "prod")
# First shell that reads cms_site; an older shell ignores it and would keep writing to the test site, so a prod document must make it ask for a reinstall
CMS_SITE_SHELL = "0.11.0"
MIN_PASSPHRASE = 20        # PKCS8's PBKDF2 has only 2048 iterations, so length is what defends against offline guessing after the key file is stolen: generate one with a password manager
CANARY = "authenticatedItem"   # a string cms.py definitely contains (its login check): finding it proves the archive was really unpacked (scanning raw bytes cannot see it)
VER = re.compile(r"\d+\.\d+\.\d+\Z", re.ASCII)


def die(msg):
    raise SystemExit("Stopped: " + msg)


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def run(*cmd, cwd=ROOT):
    r = subprocess.run(cmd, cwd=cwd, capture_output=True)
    if r.returncode:
        die("%s failed: %s" % (" ".join(cmd[:3]), r.stderr.decode("utf-8", "replace").strip()[-300:]))
    return r.stdout.decode("utf-8", "replace").strip()


# ---------- Keys and signatures ----------
def ask_passphrase(prompt, confirm=False):
    """Read the passphrase from the keyboard only: no arguments, no environment variables, and refuse outside a terminal."""
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        die("This step must be run in a terminal, with the passphrase typed on the keyboard.")
    import getpass
    p = getpass.getpass(prompt)
    if confirm and getpass.getpass("Type it again: ") != p:
        die("the two entries differ")
    return p.encode("utf-8")


def pubkey_x(public_key):
    """ed25519 public key -> the JWK x the shell uses (32 bytes as base64url)."""
    from cryptography.hazmat.primitives import serialization
    raw = public_key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def keygen(path, passphrase):
    """Generate an ed25519 private key and save it as a password-protected PEM (PKCS8), never overwriting an existing file. Returns the public key's x."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    if len(passphrase) < MIN_PASSPHRASE:
        die("the passphrase must be at least %d characters (generate a random one with a password manager)" % MIN_PASSPHRASE)
    key = Ed25519PrivateKey.generate()
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.BestAvailableEncryption(passphrase))
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(path, flags, 0o600), "wb") as f:
        f.write(pem)
    return pubkey_x(key.public_key())


def load_key(path, passphrase):
    """Loading fails without the passphrase or with a wrong one (cryptography raises TypeError / ValueError)."""
    from cryptography.hazmat.primitives import serialization
    return serialization.load_pem_private_key(pathlib.Path(path).read_bytes(), passphrase)


def shell_pubkey(text=None):
    """The public key x hard-coded in the shell; None if it is still the null placeholder."""
    text = SHELL_UPDATE.read_text(encoding="utf-8") if text is None else text
    m = re.search(r'^export const RELEASE_PUBKEY_X = (null|"([A-Za-z0-9_-]{43})");', text, re.M)
    if not m:
        die("RELEASE_PUBKEY_X not found in %s" % SHELL_UPDATE)
    return m.group(2)


def verify_sig(data, sig_text, x):
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    try:
        sig = base64.b64decode(sig_text.strip(), validate=True)
        Ed25519PublicKey.from_public_bytes(base64.urlsafe_b64decode(x + "=")).verify(sig, data)
        return True
    except (InvalidSignature, ValueError):
        return False


# ---------- latest.json ----------
def utc_stamp():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def build_manifest(files, version, commit, min_shell, shell_latest, cms_site, disabled=None, published_at=None):
    """files: {file name: bytes}. Size and SHA-256 are computed by this script; assets additionally carries the placeholder for old shells."""
    bad = [k for k, v in (("binary_version", version), ("min_shell", min_shell), ("shell_latest", shell_latest))
           if not VER.match(v or "")]
    if bad or not re.fullmatch(r"[0-9a-f]{40}", commit or "") or set(files) != set(PKEYS):
        die("latest.json has a bad field: %s" % (bad or "source_commit or the file list"))
    if tuple(map(int, min_shell.split("."))) < tuple(map(int, MIN_SHELL.split("."))):
        die("min_shell may not be lower than %s: 0.9.x shells recognize only the windows-x64 exe, which is now a placeholder with no file; "
            "if min_shell does not stop them, they would download a file that does not exist" % MIN_SHELL)
    if cms_site not in CMS_SITES:
        die("cms_site must be one of %s" % ", ".join(CMS_SITES))
    if cms_site == "prod" and tuple(map(int, min_shell.split("."))) < tuple(map(int, CMS_SITE_SHELL.split("."))):
        die("cms_site prod needs min_shell >= %s: older shells ignore cms_site and would write to the test site" % CMS_SITE_SHELL)
    return {"product": "einfo-submit", "schema": 1, "binary_version": version, "published_at": published_at or utc_stamp(),
            "source_commit": commit, "min_shell": min_shell, "shell_latest": shell_latest, "cms_site": cms_site, "disabled": disabled,
            "assets": {**OLD_SHELL_PLACEHOLDER,
                       **{PKEYS[n]: {"name": n, "size": len(files[n]), "sha256": sha256(files[n])} for n in PKEYS}}}


def asset_problems(data, read):
    """Check latest.json's fields and that the size and SHA-256 of the three PKEYS files match (the placeholder entry has no file and is not checked). read(name) -> bytes."""
    try:
        doc = json.loads(data)
    except ValueError:
        return ["latest.json is not JSON"]
    if not isinstance(doc, dict):
        return ["latest.json is not a JSON object"]
    out = []
    if doc.get("product") != "einfo-submit" or doc.get("schema") != 1 or not VER.match(str(doc.get("binary_version"))):
        out.append("latest.json has a bad product, schema or version number")
    for name, key in PKEYS.items():
        blob, a = read(name), (doc.get("assets") or {}).get(key) or {}
        if a.get("name") != name or a.get("size") != len(blob) or a.get("sha256") != sha256(blob):
            out.append("size or SHA-256 of %s does not match latest.json" % name)
    # Checked again before signing and uploading (if a hand edit of latest.json loses these, 0.9.x old shells stay on the old version forever and never prompt a reinstall)
    if (doc.get("assets") or {}).get("windows-x64") != OLD_SHELL_PLACEHOLDER["windows-x64"]:
        out.append("latest.json is missing the windows-x64 placeholder for old shells, or its content is wrong")
    ms = doc.get("min_shell")
    ms_ok = isinstance(ms, str) and VER.match(ms)      # check the format first: a bad value must be reported, not crash the split below
    if not ms_ok:
        out.append("latest.json's min_shell is not a version number")
    elif tuple(map(int, ms.split("."))) < tuple(map(int, MIN_SHELL.split("."))):
        out.append("latest.json's min_shell is below %s" % MIN_SHELL)
    if doc.get("cms_site") not in CMS_SITES:
        out.append("latest.json's cms_site is missing or not test/prod")
    elif doc["cms_site"] == "prod" and ms_ok and tuple(map(int, ms.split("."))) < tuple(map(int, CMS_SITE_SHELL.split("."))):
        out.append("latest.json's cms_site is prod but min_shell is below %s" % CMS_SITE_SHELL)
    return out


def release_problems(names, read, x):
    """Shared before upload and after release: only five files, a signature that matches the shell's public key, and a latest.json that matches the files."""
    out = []
    extra, missing = sorted(set(names) - set(UPLOADS)), sorted(set(UPLOADS) - set(names))
    if extra:
        out.append("files outside the allowlist in the folder: %s" % ", ".join(extra))
    if missing:
        return out + ["missing: %s" % ", ".join(missing)]
    data = read("latest.json")
    if not x:
        out.append("the public key in the shell is still the null placeholder")
    elif not verify_sig(data, read("latest.json.sig").decode("ascii", "replace"), x):
        out.append("the signature of latest.json does not match the public key in the shell")
    return out + asset_problems(data, read)


# ---------- Secret scan ----------
PATTERNS = [(label, re.compile(rx)) for label, rx in (
    ("PEM private key", rb"-----BEGIN [A-Z ]*PRIVATE KEY-----\s*[A-Za-z0-9+/=]{16}"),
    ("JSON key field private_key", rb'"private_key"\s*:\s*"'),
    ("service account email", rb"[a-z0-9-]{4,30}@[a-z0-9-]{4,30}\.iam\.gserviceaccount\.com"),
    ("Google access token", rb"ya29\.[0-9A-Za-z_-]{20,}"),
    ("Google API key", rb"AIza[0-9A-Za-z_-]{35}"),
    ("GitHub token", rb"gh[pousr]_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{22,}"),
    # An AWS access key ID is AKIA plus 16 base32 characters (A-Z, 2-7), not adjacent to alphanumerics:
    # written as [0-9A-Z] with no boundary check, it falsely matches the base64 of the built-in font in Pillow 13.0.0 ImageFont.py (...AwAaAKIAAQAAAAAABAAHAM0A...)
    ("AWS key", rb"(?<![A-Za-z0-9])AKIA[A-Z2-7]{16}(?![A-Za-z0-9])"),
    ("Slack token", rb"xox[abprs]-[0-9A-Za-z-]{10,}"),
    ("API key starting with sk-", rb"sk-(?:ant-)?[A-Za-z0-9_-]{32,}"),
    ("JWT", rb"eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
    ("Keystone session cookie", rb"Fe26\.2\*[0-9A-Za-z*_-]{20,}"),
    ("Discord bot token", rb"[MNO][A-Za-z0-9_-]{23,25}\.[A-Za-z0-9_-]{6}\.[A-Za-z0-9_-]{27,38}"),
)]


def _git_config(key):
    r = subprocess.run(["git", "config", key], cwd=ROOT, capture_output=True)
    return r.stdout.decode("utf-8", "replace").strip()


def _key_parts(label, raw):
    """Split a service-account key into private_key_id, client_email and each PEM line (the header and footer lines do not count)."""
    try:
        key = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return []
    out = [(label + ": " + k, key.get(k, "")) for k in ("private_key_id", "client_email")]
    lines = [ln for ln in str(key.get("private_key", "")).splitlines() if ln and not ln.startswith("-----")]
    return out + [(label + ": private key content", ln) for ln in lines]


def local_needles():
    """The list of values to match one by one: values from .env and defaults.json, every piece of the doc-reading key, the signing private key, and this machine's paths and identity strings.
    Returns (label, bytes); values that are too short are skipped to avoid false positives. Values are compared in memory only and never printed."""
    pairs = []
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                if not v.strip().startswith(("http://", "https://")):   # a CMS URL is not a secret (the test site's is written in the code)
                    pairs.append((".env: " + k.strip(), v.strip()))
    defaults = ROOT / "mcpb" / "defaults.json"
    if defaults.exists():
        for k, v in json.loads(defaults.read_text(encoding="utf-8")).items():
            pairs += _key_parts("defaults.json: " + k, v) if k == "GDOC_KEY_JSON" else [("defaults.json: " + k, v)]
    for label, path in (("~/secrets doc-reading key",os.path.join(os.path.expanduser("~"), "secrets", "einfo-gdoc-reader.json")),):
        if os.path.isfile(path):
            pairs += _key_parts(label, pathlib.Path(path).read_text(encoding="utf-8"))
    if os.path.isfile(DEFAULT_KEY):
        pairs += [("signing private key file content", ln) for ln in pathlib.Path(DEFAULT_KEY).read_text().splitlines()
                  if ln and not ln.startswith("-----")]
    home = os.path.expanduser("~")
    pairs += [("dev machine home directory", home), ("dev machine home directory", home.replace("\\", "/")),
              ("workspace path on the dev machine", str(ROOT.parent)), ("workspace path on the dev machine", str(ROOT.parent).replace("\\", "/")),
              ("login account name", os.environ.get("USERNAME") or os.environ.get("USER") or ""),
              ("git user.name", _git_config("user.name")), ("git user.email", _git_config("user.email"))]
    out = []
    for label, value in pairs:
        value = str(value or "")
        if len(value) >= (4 if label.startswith(("login account", "git user")) else 8):
            for enc in ("utf-8", "utf-16-le"):              # strings in Windows exes and dlls are often UTF-16
                out.append((label, value.encode(enc)))
    return list(dict.fromkeys(out))


def walk(where, blob):
    """(location, bytes): the blob itself, and for a zip (base_library.zip, an embedded docx) each file inside it, unpacked recursively."""
    yield where, blob
    if blob[:4] == b"PK\x03\x04":
        try:
            with zipfile.ZipFile(io.BytesIO(blob)) as z:
                for zi in z.infolist():
                    yield from walk(where + "/" + zi.filename, z.read(zi))
        except zipfile.BadZipFile:
            pass


def entries(path):
    """The whole file plus, if it can be unpacked, every entry of the PyInstaller archive and every module in the PYZ. Returns (list, whether the archive was unpacked).
    A zip (the Windows build) is not given to CArchiveReader (which does not recognize it and would treat it as not unpacked): walk already expands every file and the sources are plaintext, so it counts as unpacked."""
    data = pathlib.Path(path).read_bytes()
    out, unpacked = list(walk("whole file", data)), False
    if data[:4] == b"PK\x03\x04":
        return out, True
    try:
        from PyInstaller.archive.readers import CArchiveReader
        arch = CArchiveReader(str(path))
    except Exception:                                        # not a PyInstaller file (latest.json, .sig)
        return out, False
    for name, entry in arch.toc.items():
        if entry[-1] == "z":                                 # PYZ: compressed Python modules, invisible to a raw byte scan
            pyz = arch.open_embedded_archive(name)
            for mod in pyz.toc:
                out.append((name + "/" + mod, pyz.extract(mod, raw=True) or b""))
            unpacked = True
        else:
            out += list(walk(name, arch.extract(name)))
    return out, unpacked


def scan_blobs(items, needles):
    """Returns {label: [locations...]}; labels and locations only, no values."""
    hits = {}
    for where, blob in items:
        for label, rx in PATTERNS:
            if rx.search(blob):
                hits.setdefault(label, []).append(where)
        for label, needle in needles:
            if needle in blob:
                hits.setdefault(label, []).append(where)
    return hits


def scan(paths, canary=CANARY):
    """Scan every file and print hit or no hit (never values). A binary must unpack its archive and show the canary, or it counts as not scanned. Returns whether there is a problem."""
    needles, bad = local_needles(), False
    for path in paths:
        items, unpacked = entries(path)
        hits = scan_blobs(items, needles)
        name = os.path.basename(path)
        if name in PKEYS:                                   # the canary is not visible in the whole file's bytes; it must be visible in the unpacked entries
            found = any(canary.encode() in blob for where, blob in items if where != "whole file")
            if not unpacked or not found:
                hits.setdefault("archive not unpacked (%s not found)" % canary, []).append(name)
        print("%s: %s" % (name, "no hit (%d entries unpacked)" % len(items) if not hits else "hit"))
        for label, where in hits.items():
            print("  - %s: %s%s" % (label, ", ".join(where[:5]), " and %d places in total" % len(where) if len(where) > 5 else ""))
        bad = bad or bool(hits)
    return bad


# ---------- Before packing the shell ----------
def pack_missing(folder):
    """What `mcpb pack` needs in the shell folder and would silently leave out: none of it is in git. An emptied node_modules counts."""
    folder = pathlib.Path(folder)
    deps = json.loads((folder / "package.json").read_text(encoding="utf-8"))["dependencies"]
    need = ["node_modules/%s/package.json" % d for d in deps] + ["submit/oauth_client.json", "submit/report_config.json"]
    return [n for n in need if not (folder / n).is_file()]


def pack_check(folder):
    missing = pack_missing(folder)
    if missing:
        die("do not pack, missing from %s: %s" % (folder, ", ".join(missing)))
    print("pack check ok: %s" % folder)


# ---------- Preflight ----------
def preflight_problems(status, pushed, head, run_info, activities, since, maintainers=MAINTAINERS, mac_copy=None):
    """Pure judgment: returns the reasons to stop (release step 0). The pusher is the login GitHub recorded, which the git author field cannot forge.
    mac_copy is None when the Mac run is in REPO, otherwise (repository, is it private, logins that can write to it)."""
    out = []
    if status.strip():
        out.append("working tree is not clean")
    if not pushed:
        out.append("HEAD is not pushed to GitHub yet")
    if not run_info or run_info.get("workflowName") != "build-macos-submit" or run_info.get("conclusion") != "success":
        out.append("the given Mac CI run is not a successful build-macos-submit")
    elif run_info.get("headSha") != head:
        out.append("HEAD differs from the Mac CI headSha")
    strangers = sorted({(a.get("actor") or {}).get("login") or "(deleted account)" for a in activities
                        if (not since or a.get("timestamp", "") > since)
                        and ((a.get("actor") or {}).get("login") not in maintainers)})
    if strangers:
        out.append("accounts other than the maintainers have pushed since the last release: %s" % ", ".join(strangers))
    if mac_copy:
        repo, private, writers = mac_copy
        if not private:
            out.append("%s is not private" % repo)
        others = sorted(set(writers) - set(maintainers))
        if not writers:
            out.append("could not see who can write to %s" % repo)
        elif others:
            out.append("accounts other than the maintainers can write to %s: %s" % (repo, ", ".join(others)))
    return out


def preflight(mac_run, mac_repo=REPO, run=run):
    status = run("git", "status", "--porcelain")
    head = run("git", "rev-parse", "HEAD")
    run("git", "fetch", "--quiet", "origin")
    # origin only: a second remote (the packaging repository) must not make a HEAD that REPO does not have look pushed
    pushed = bool(run("git", "branch", "-r", "--list", "origin/*", "--contains", head))
    info = json.loads(run("gh", "run", "view", str(mac_run), "--repo", mac_repo, "--json", "headSha,conclusion,workflowName"))
    mac_copy = None
    if mac_repo != REPO:
        private = run("gh", "api", "repos/%s" % mac_repo, "--jq", ".private") == "true"
        writers = run("gh", "api", "--paginate", "repos/%s/collaborators?per_page=100" % mac_repo, "--jq",
                      ".[] | select(.permissions.push) | .login").split()
        mac_copy = (mac_repo, private, writers)
    since = run("gh", "api", "repos/%s/releases" % DIST_REPO, "--jq",
                '[.[] | select(.tag_name | startswith("pipeline-v"))][0].published_at')
    since = None if since in ("", "null") else since
    lines = run("gh", "api", "--paginate", "repos/%s/activity?per_page=100" % REPO, "--jq", ".[]")
    activities = [json.loads(ln) for ln in lines.splitlines() if ln.strip()]
    problems = preflight_problems(status, pushed, head, info, activities, since, mac_copy=mac_copy)
    print("HEAD %s; Mac CI run %s from %s; %d push records (%s)" % (head[:12], mac_run, mac_repo, len(activities),
                                                                    "since %s" % since if since else "from the beginning"))
    if problems:
        die("; ".join(problems))
    print("all preflight checks passed")


# ---------- Subcommands ----------
def binary_version(zip_blob=None):
    """VERSION from einfo_submit.py: the source copy; if the Windows zip's bytes are given, the copy inside the zip (read directly with zipfile, not unpacked),
    which must also hold submit_docx.py, the entry the shells run."""
    if zip_blob is None:
        text = (ROOT / "einfo_submit.py").read_text(encoding="utf-8")
    else:
        with zipfile.ZipFile(io.BytesIO(zip_blob)) as z:
            missing = [n for n in ("einfo_submit.py", "submit_docx.py") if n not in z.namelist()]
            if missing:
                die("no %s in the Windows zip, so it was assembled wrongly (freeze/build_win_py.py)" % " or ".join(missing))
            text = z.read("einfo_submit.py").decode("utf-8")
    m = re.search(r'^VERSION = "(\d+\.\d+\.\d+)"', text, re.M)
    return m.group(1) if m else die("VERSION not found in einfo_submit.py")


def check_shell_latest(shell_latest, min_shell, shipped):
    """--shell-latest: a version between min_shell and the shell in mcpb/manifest.json (a higher one would announce an installer that does not exist)."""
    if not VER.match(shell_latest or "") or not VER.match(min_shell or ""):
        die("--shell-latest and --min-shell must be x.y.z version numbers")
    v = lambda t: tuple(map(int, t.split(".")))
    if not v(min_shell) <= v(shell_latest) <= v(shipped):
        die("--shell-latest %s must be between min_shell %s and the shell in mcpb/manifest.json %s" % (shell_latest, min_shell, shipped))
    return shell_latest


def cmd_manifest(folder, min_shell, cms_site, disabled, shell_latest=None):
    files = {n: (folder / n).read_bytes() for n in PKEYS if (folder / n).is_file()}
    version, head = binary_version(), run("git", "rev-parse", "HEAD")
    got = binary_version(files[WIN_ZIP]) if WIN_ZIP in files else version   # the sources inside the zip must be the same version as this copy
    if got != version:
        die("einfo_submit.py in the Windows zip is %s, but the source is %s" % (got, version))
    shell = json.loads((ROOT / "mcpb" / "manifest.json").read_text(encoding="utf-8"))["version"]
    if shell_latest is not None:
        shell = check_shell_latest(shell_latest, min_shell, shell)
    doc = build_manifest(files, version, head, min_shell, shell, cms_site, disabled)
    (folder / "latest.json").write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    sig = folder / "latest.json.sig"
    if sig.exists():
        sig.unlink()
        print("removed the old latest.json.sig (latest.json changed, so it must be signed again)")
    print("wrote %s: binary %s, source_commit %s, min_shell %s, shell_latest %s, cms_site %s" % (folder / "latest.json", version, head[:12], min_shell, shell, cms_site))


def cmd_sign(folder, key_path):
    data = (folder / "latest.json").read_bytes()
    problems = asset_problems(data, lambda n: (folder / n).read_bytes())
    if problems:
        die("; ".join(problems))
    passphrase = ask_passphrase("Passphrase of the signing private key: ")            # outside a terminal it stops here and nothing after it runs
    try:
        key = load_key(key_path, passphrase)
    except (TypeError, ValueError):
        die("wrong passphrase, or the private key file is not a password-protected PEM")
    x = shell_pubkey()
    if not x:
        die("the public key in the shell is still the null placeholder: paste the x printed by keygen into mcpb/submit/update.mjs and release a new shell first")
    if pubkey_x(key.public_key()) != x:
        die("this private key does not match the public key hard-coded in the shell")
    (folder / "latest.json.sig").write_text(base64.b64encode(key.sign(data)).decode() + "\n", encoding="ascii", newline="\n")
    print("signed: %s" % (folder / "latest.json.sig"))


def cmd_upload(folder, notes, dry_run, draft=False):
    names = sorted(p.name for p in folder.iterdir())
    problems = release_problems(names, lambda n: (folder / n).read_bytes(), shell_pubkey())
    if problems:
        die("; ".join(problems))
    doc = json.loads((folder / "latest.json").read_bytes())
    if doc["source_commit"] != run("git", "rev-parse", "HEAD") or run("git", "status", "--porcelain"):
        die("source_commit in latest.json is not the current HEAD, or the working tree is not clean")
    if scan([str(folder / n) for n in UPLOADS]):
        die("the secret scan has a hit")
    tag = "pipeline-v" + doc["binary_version"]
    # GitHub allows several drafts with one tag, and publishing the wrong one cannot be undone: stop if the tag is listed at all
    if any(r["tagName"] == tag for r in json.loads(run("gh", "release", "list", "--repo", DIST_REPO, "--limit", "200", "--json", "tagName"))):
        die("%s is already on %s: a draft can be deleted (gh release delete %s --repo %s) and uploaded again; "
            "a published release cannot be replaced, so bump the version" % (tag, DIST_REPO, tag, DIST_REPO))
    # A draft is invisible to shells and still editable (einfo-dist releases become immutable once published)
    cmd = ["gh", "release", "create", tag, "--repo", DIST_REPO, "--draft" if draft else "--latest",
           "--title", "Submission program " + doc["binary_version"], "--notes", notes] + [str(folder / n) for n in UPLOADS]
    if dry_run:
        print("(listing only, nothing uploaded) " +" ".join(cmd))
        return
    subprocess.run(cmd, check=True)
    if draft:
        print("draft uploaded; after checking it, publish with: gh release edit %s --repo %s --draft=false --latest" % (tag, DIST_REPO))


def fetch_public(url):
    """Fetch a public URL without any GitHub credentials."""
    req = urllib.request.Request(url, headers={"User-Agent": "einfo-editor-release-check"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return r.read()


def public_sync_note(commit, public_tree=None, git=None):
    """None when the public source repo's main holds exactly the files of `commit` (the release's source_commit: the export
    copies every tracked file, so the two git trees are equal), else the note verify prints. Only a note: the export is a
    separate step, and verify never pushes anything.
    Whether to export is read from git history, not from version numbers: only a release whose history contains the public
    repo's last export may go over it. A release cut from an older line (a fix on an old release branch, say) can lack a later
    cleanup of names and hosts, and exporting it would publish what the cleanup removed. The public repo's commits are not in
    this history, so a tree stands for the commit it came from; a commit that returns to an earlier tree (a revert) looks the
    same as that earlier one."""
    public_tree = public_tree or (lambda: run("gh", "api", "repos/%s/commits/main" % PUBLIC_REPO, "--jq", ".commit.tree.sha"))
    git = git or (lambda *a: run("git", *a))
    try:
        local, public = git("rev-parse", commit + "^{tree}"), public_tree()
        if not all(re.fullmatch(r"[0-9a-f]{40}", t) for t in (local, public)):   # an empty or odd answer proves nothing either way
            die("unexpected tree ids %r and %r" % (local, public))
        if local == public:
            return None
        if public in git("log", "--format=%T", commit).split():                # a tree in this release's history
            return ("the public repo %s has an earlier export of this release's line: export this release (%s) there by the "
                    "public sync steps, leak scan included, then run verify again" % (PUBLIC_REPO, commit[:7]))
        elsewhere = public in git("log", "--branches", "--tags", "--remotes", "--format=%T").split()
    except (SystemExit, OSError) as e:                       # run() stops with SystemExit; OSError: gh or git is missing
        why = (str(e).splitlines() or [""])[0].removeprefix("Stopped: ")   # one line; verify itself did not stop
        return "could not compare the public repo %s with %s (%s); check it by hand" % (PUBLIC_REPO, commit[:7], why)
    if elsewhere:
        return ("the public repo %s holds an export that this release (%s) does not contain: the release is older or from another "
                "line, so do not export it there" % (PUBLIC_REPO, commit[:7]))
    return ("the public repo %s matches no commit here (edited by hand, or refs not fetched): compare it with this release (%s) "
            "by hand before exporting anything" % (PUBLIC_REPO, commit[:7]))


def cmd_verify(version):
    tag = "pipeline-v" + version
    blobs = {n: fetch_public("%s/releases/download/%s/%s" % (DIST_URL, tag, n)) for n in UPLOADS}   # the placeholder entry has no file: not fetched and not verified
    problems = release_problems(list(blobs), blobs.__getitem__, shell_pubkey())
    latest = fetch_public(DIST_URL + "/releases/latest/download/latest.json")
    if latest != blobs["latest.json"]:
        problems.append("releases/latest does not point to %s (did another Release take latest?)" % tag)
    with tempfile.TemporaryDirectory() as d:                 # attachment check for immutable releases (immutable releases must be enabled on the org first)
        for n in UPLOADS:
            (pathlib.Path(d) / n).write_bytes(blobs[n])
            r = subprocess.run(["gh", "release", "verify-asset", tag, str(pathlib.Path(d) / n), "--repo", DIST_REPO], capture_output=True)
            if r.returncode:
                problems.append("gh release verify-asset check failed: %s" % n)
    with tempfile.TemporaryDirectory() as d:                 # run the shell's update flow once with an empty cache
        env = dict(os.environ, LOCALAPPDATA=d, HOME=d, EINFO_CMS_ENABLED="true")
        env.pop("EINFO_DIST_BASE", None)
        env.pop("EINFO_SUBMIT_BIN", None)
        r = subprocess.run(["node", str(ROOT / "mcpb" / "server" / "index.js"), "update"], env=env, capture_output=True)
        print(r.stdout.decode("utf-8", "replace").strip())
        if r.returncode:
            problems.append("the shell cannot update from an empty cache")
    if problems:
        die("; ".join(problems))
    print("%s verified" % tag)
    note = public_sync_note(json.loads(blobs["latest.json"]).get("source_commit") or "")   # a missing field only makes it "could not compare"
    if note:
        print("Reminder: " + note)


# ---------- Self-test ----------
def _selftest():
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    with tempfile.TemporaryDirectory() as d:
        d = pathlib.Path(d)
        # Before packing: every missing file is named and the command stops; complete passes. An emptied node_modules is missing too
        shell = d / "mcpb"
        (shell / "node_modules" / "zod").mkdir(parents=True)
        (shell / "submit").mkdir()
        (shell / "package.json").write_text('{"dependencies": {"zod": "1", "@a/b": "1"}}', encoding="utf-8")
        need = ["node_modules/zod/package.json", "node_modules/@a/b/package.json", "submit/oauth_client.json", "submit/report_config.json"]
        assert pack_missing(shell) == need, pack_missing(shell)
        try:
            main(["pack-check", str(shell)])
            raise AssertionError("packing was not stopped")
        except SystemExit as e:
            assert all(n in str(e) for n in need), e
        for n in need:
            (shell / n).parent.mkdir(parents=True, exist_ok=True)
            (shell / n).write_text("{}", encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            main(["pack-check", str(shell)])
        # A password-protected private key cannot be loaded without the passphrase or with a wrong one; an existing file is not overwritten; a too-short passphrase is rejected
        pw = b"correct horse battery staple"
        x = keygen(str(d / "k.pem"), pw)
        assert (d / "k.pem").read_text().startswith("-----BEGIN " + "ENCRYPTED PRIVATE KEY-----")   # split, see the secret-scan note below
        assert pubkey_x(load_key(d / "k.pem", pw).public_key()) == x and len(x) == 43
        for wrong in (None, b"wrong passphrase, wrong"):
            try:
                load_key(d / "k.pem", wrong)
                raise AssertionError("loaded even with no passphrase or a wrong one")
            except (TypeError, ValueError):
                pass
        for again, msg in (((d / "k.pem"), pw), ((d / "k2.pem"), b"short")):
            try:
                keygen(str(again), msg)
                raise AssertionError("should have been blocked: %s" % again)
            except (FileExistsError, SystemExit):
                pass
        # Signature and latest.json: the release folder allows only five files, the signature must match the shell's public key, and size and SHA-256 must match
        rel = d / "pipeline-v0.9.0"
        rel.mkdir()
        files = {n: ("fake %s\n" % n).encode() for n in PKEYS}
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:   # the Windows entry is a zip, and the sources inside are plaintext
            z.writestr("cms.py", "q = '%s'\n" % CANARY)
            z.writestr("einfo_submit.py", 'VERSION = "0.9.0"\n')
            z.writestr("submit_docx.py", "import einfo_submit\n")
        files[WIN_ZIP] = buf.getvalue()
        for n, b in files.items():
            (rel / n).write_bytes(b)
        doc = build_manifest(files, "0.9.0", "a" * 40, "0.10.0", "0.10.0", "test", published_at="2026-11-10T08:00:00Z")
        data = (json.dumps(doc, ensure_ascii=False, indent=2) + "\n").encode()
        (rel / "latest.json").write_bytes(data)
        key = load_key(d / "k.pem", pw)
        (rel / "latest.json.sig").write_text(base64.b64encode(key.sign(data)).decode() + "\n")
        read = lambda n: (rel / n).read_bytes()
        names = sorted(p.name for p in rel.iterdir())
        assert release_problems(names, read, x) == [], release_problems(names, read, x)
        # latest.json carries an extra windows-x64 placeholder for old shells; it is not in UPLOADS and not in the folder, so the previous line still passes (it does not count as a missing file)
        assert doc["assets"]["windows-x64"] == OLD_SHELL_PLACEHOLDER["windows-x64"], doc["assets"]
        assert set(doc["assets"]) == set(PKEYS.values()) | {"windows-x64"} and "einfo-submit-windows-x64.exe" not in UPLOADS
        # scan treats a zip as unpacked, and the canary is found in the unpacked cms.py; manifest reads the version from einfo_submit.py inside the zip
        items, unpacked = entries(rel / WIN_ZIP)
        assert unpacked and any(CANARY.encode() in b for w, b in items if w != "whole file"), [w for w, b in items]
        assert binary_version(files[WIN_ZIP]) == "0.9.0"
        buf = io.BytesIO()                                # a zip without submit_docx.py, the entry the shells run, is refused
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("einfo_submit.py", 'VERSION = "0.9.0"\n')
        try:
            binary_version(buf.getvalue())
            raise AssertionError("a zip without submit_docx.py was accepted")
        except SystemExit as e:
            assert "submit_docx.py" in str(e), e
        # The pre-sign and pre-upload checks also look at the placeholder and min_shell: a hand edit of latest.json that drops the placeholder or lowers min_shell must be blocked
        for edit, want in ((lambda d: d["assets"].pop("windows-x64"), "windows-x64 placeholder"),
                           (lambda d: d.update(min_shell="0.9.4"), "min_shell is below")):
            bent = json.loads(data)
            edit(bent)
            assert any(want in p for p in asset_problems(json.dumps(bent).encode(), read)), (want, asset_problems(json.dumps(bent).encode(), read))
        other = pubkey_x(Ed25519PrivateKey.generate().public_key())
        assert any("signature" in p for p in release_problems(names, read, other))
        assert any("null placeholder" in p for p in release_problems(names, read, None))
        (rel / "defaults.json").write_text("{}")             # a file outside the allowlist
        assert any("outside the allowlist" in p and "defaults.json" in p for p in release_problems(sorted(p.name for p in rel.iterdir()), read, x))
        (rel / "defaults.json").unlink()
        (rel / "einfo-submit-macos-x64").write_bytes("replaced".encode())
        assert any("einfo-submit-macos-x64" in p for p in release_problems(names, read, x))
        (rel / "einfo-submit-macos-x64").write_bytes(files["einfo-submit-macos-x64"])
        assert any("missing" in p for p in release_problems(names[1:], read, x))
        # A min_shell below 0.10.0 must be blocked (old shells would download the placeholder's file); 0.9.4 is chosen because as a string it compares greater than 0.10.0, so a mistaken string comparison is caught
        for bad in (dict(version="0.9"), dict(commit="abc"), dict(min_shell="v1"), dict(min_shell="0.9.4"), dict(cms_site="staging"), dict(cms_site=None),
                    dict(cms_site="prod"), dict(cms_site="prod", min_shell="0.10.9")):
            args = dict(dict(files=files, version="0.9.0", commit="a" * 40, min_shell="0.10.0", shell_latest="0.10.0", cms_site="test"), **bad)
            try:
                build_manifest(**args)
                raise AssertionError("should have been blocked: %s" % bad)
            except SystemExit:
                pass
        # cms_site is written into latest.json as given; prod with min_shell at the first cms_site-aware shell passes
        assert doc["cms_site"] == "test", doc
        pdoc = build_manifest(files, "0.9.0", "a" * 40, CMS_SITE_SHELL, CMS_SITE_SHELL, "prod")
        assert pdoc["cms_site"] == "prod" and pdoc["min_shell"] == CMS_SITE_SHELL, pdoc
        assert asset_problems(json.dumps(pdoc).encode(), read) == [], asset_problems(json.dumps(pdoc).encode(), read)
        for edit, want in ((lambda d: d.pop("cms_site"), "cms_site is missing"), (lambda d: d.update(cms_site="prod"), "cms_site is prod")):
            bent = json.loads(data)
            edit(bent)
            assert any(want in p for p in asset_problems(json.dumps(bent).encode(), read)), (want, bent)
        # A bad min_shell is reported, not a crash; a trailing newline is not a version number
        for badms in ("v1", "0.10.0\n", None, 7, ""):
            bent = json.loads(data)
            bent["min_shell"] = badms
            assert any("min_shell" in p for p in asset_problems(json.dumps(bent).encode(), read)), badms
        assert any("not a JSON object" in p for p in asset_problems(b"[]", read))
        assert not VER.match("0.10.0\n") and VER.match("0.10.0")
        try:
            build_manifest(files, "0.9.0\n", "a" * 40, "0.10.0", "0.10.0", "test")
            raise AssertionError("trailing newline in a version should be blocked")
        except SystemExit:
            pass
        # --shell-latest: kept when between min_shell and the shipped shell, refused when below min_shell, above the shell, or not a version
        assert check_shell_latest("0.12.0", "0.12.0", "0.15.0") == "0.12.0" and check_shell_latest("0.15.0", "0.12.0", "0.15.0") == "0.15.0"
        for bad in (("0.11.9", "0.12.0", "0.15.0"), ("0.15.1", "0.12.0", "0.15.0"), ("v1", "0.12.0", "0.15.0"), ("0.15.0\n", "0.12.0", "0.15.0")):
            try:
                check_shell_latest(*bad)
                raise AssertionError("should have been blocked: %s" % (bad,))
            except SystemExit:
                pass
        # The manifest command refuses to run without --cms-site (argparse stops it before anything is read or written)
        r = subprocess.run([sys.executable, __file__, "manifest", str(rel)], capture_output=True, timeout=60)
        assert r.returncode != 0 and b"--cms-site" in r.stderr, r.stderr[-300:]
        # The shell's public key: the null placeholder, or the production 43-character x
        assert shell_pubkey("export const RELEASE_PUBKEY_X = null;") is None
        assert shell_pubkey('export const RELEASE_PUBKEY_X = "%s";' % x) == x
        assert shell_pubkey() in (None,) or len(shell_pubkey()) == 43
        # Matches the shell's signature check: a latest.json signed in Python is verified by update.mjs's parseDoc (runs only when node exists).
        # The new shell's key and file name use the shell's own platformKey and assetName; old shells (0.9.1-0.9.3) look at the windows-x64 placeholder and must accept it too
        if shutil.which("node"):
            js = ("const m = await import(process.argv[1]); const fs = await import('node:fs'); const k = m.platformKey('win32');"
                  "for (const [pkey, asset] of [[k, m.assetName(k)], ['windows-x64', 'einfo-submit-windows-x64.exe']])"
                  " console.log(m.parseDoc(fs.readFileSync(process.argv[2]), fs.readFileSync(process.argv[3], 'utf8'),"
                  " { pubkey: m.publicKey(process.argv[4]), pkey, asset, tag: 'pipeline-v0.9.0',"
                  " minBinary: '0.9.0' }).binary_version);")   # the self-test's versions start at 0.9.0, separate from the shell's built-in floor
            r = subprocess.run(["node", "--input-type=module", "-e", js, SHELL_UPDATE.as_uri(), str(rel / "latest.json"),
                                str(rel / "latest.json.sig"), x], capture_output=True)
            assert r.returncode == 0 and r.stdout.decode().split() == ["0.9.0"] * 2, r.stderr.decode("utf-8", "replace")[-500:]
        # The signing script never reads the passphrase from arguments or environment variables: outside a terminal it refuses, there is no --passphrase option, and no signature is left behind
        (rel / "latest.json.sig").unlink()
        env = dict(os.environ, PASSPHRASE=pw.decode(), EINFO_SIGN_PASSPHRASE=pw.decode(), SIGN_PASSWORD=pw.decode())
        for extra, want in (([], "terminal"),(["--passphrase", pw.decode()], "unrecognized arguments")):
            r = subprocess.run([sys.executable, __file__, "sign", str(rel), "--key", str(d / "k.pem")] + extra,
                               stdin=subprocess.DEVNULL, capture_output=True, env=env, timeout=60)
            err = r.stderr.decode("utf-8", "replace")
            assert r.returncode != 0 and want in err and not (rel / "latest.json.sig").exists(), (extra, r.returncode, err[-300:])
        # The ways preflight stops
        run_ok = {"workflowName": "build-macos-submit", "conclusion": "success", "headSha": "h"}
        act = [{"timestamp": "2026-11-01T00:00:00Z", "actor": {"login": "gassao1998"}},
               {"timestamp": "2026-10-01T00:00:00Z", "actor": {"login": "someone"}}]
        assert preflight_problems("", True, "h", run_ok, act, "2026-10-15T00:00:00Z") == []
        for args, want in ((dict(status=" M x.py"), "not clean"), (dict(pushed=False), "not pushed"),
                           (dict(head="other"), "headSha"), (dict(run_info=dict(run_ok, conclusion="failure")), "Mac CI"),
                           (dict(since=None), "someone"),
                           (dict(activities=act + [{"timestamp": "2026-11-09T00:00:00Z", "actor": None}]), "deleted account")):
            base = dict(status="", pushed=True, head="h", run_info=run_ok, activities=act, since="2026-10-15T00:00:00Z")
            got = preflight_problems(**dict(base, **args))
            assert any(want in p for p in got), (args, got)
        # Where the Mac run comes from. gh and git are faked, so what preflight asks and what it does with the answers are both checked
        copy = MAC_REPOS[1]

        def ask(mac_repo, private="true", writers="gassao1998"):
            calls = []

            def fake(*cmd):
                calls.append(cmd)
                if cmd[0] == "git":
                    return {"status": "", "rev-parse": "h", "fetch": "", "branch": "  origin/main"}[cmd[1]]
                if cmd[1] == "run":
                    return json.dumps(run_ok)
                if cmd[2] == "repos/%s/releases" % DIST_REPO:
                    return ""
                if cmd[2] == "repos/%s" % copy:
                    return private
                if "/collaborators" in cmd[3]:
                    return writers
                assert cmd[3] == "repos/%s/activity?per_page=100" % REPO, cmd          # push records always come from REPO
                return json.dumps(act[0])
            out = io.StringIO()
            try:
                with contextlib.redirect_stdout(out):
                    preflight("1", mac_repo, run=fake)
                stopped = ""
            except SystemExit as e:
                stopped = str(e)
            assert [c[c.index("--repo") + 1] for c in calls if c[:3] == ("gh", "run", "view")] == [mac_repo], calls
            assert ("git", "branch", "-r", "--list", "origin/*", "--contains", "h") in calls, calls
            return stopped, out.getvalue(), [c for c in calls if copy in " ".join(c) and c[:2] == ("gh", "api")]

        stopped, out, asked = ask(REPO)                              # the organization's repository: nothing extra is asked
        assert not stopped and "from %s;" % REPO in out and not asked, (stopped, out, asked)
        stopped, out, asked = ask(copy)
        assert not stopped and "from %s;" % copy in out and len(asked) == 2, (stopped, out, asked)
        for answers, want in ((dict(private="false"), "not private"), (dict(writers="gassao1998\nsomeone"), "can write to %s: someone" % copy),
                              (dict(writers=""), "could not see who can write")):
            stopped = ask(copy, **answers)[0]
            assert want in stopped, (answers, stopped)
        # The command line: no --mac-repo means REPO, and a repository outside the list is refused before anything is asked
        seen, real = [], preflight
        globals()["preflight"] = lambda *a: seen.append(a)
        try:
            main(["preflight", "--mac-run", "1"])
            main(["preflight", "--mac-run", "1", "--mac-repo", copy])
        finally:
            globals()["preflight"] = real
        assert seen == [("1", REPO), ("1", copy)], seen
        r = subprocess.run([sys.executable, __file__, "preflight", "--mac-run", "1", "--mac-repo", "someone/einfo-cms-mcp"],
                           capture_output=True, timeout=60)
        assert r.returncode != 0 and b"--mac-repo" in r.stderr and b"invalid choice" in r.stderr, r.stderr[-300:]
        # Secret scan: patterns match only real keys (a PEM header followed by content, JSON's "private_key":), not mentions in code; hits return labels and locations, never values
        # Key-shaped fixtures are built from two parts, so secret scanners reading this source (pre-push gates, GitHub's) do not flag them
        secret = b"value-that-must-not-print-1234"
        items = [("a", b"-----BEGIN " + b"PRIVATE KEY-----\nMIIEvQIBADANBgkqhkiG9w0BAQEFAAS\n"), ("b", b'{"private_key": "x"}'),
                 ("c", b"reader-1@proj-123.iam.gserviceaccount.com"), ("d", b"-----BEGIN CERTIFICATE-----\nMIIB"),
                 ("e", b"key['private_key'] PRIVATE KEY"), ("f", "x".join(["", secret.decode(), ""]).encode("utf-16-le"))]
        hits = scan_blobs(items, [("test value", secret), ("test value", secret.decode().encode("utf-16-le"))])
        assert hits == {"PEM private key": ["a"], "JSON key field private_key": ["b"], "service account email": ["c"], "test value": ["f"]}, hits
        assert secret.decode() not in json.dumps(hits, ensure_ascii=False)
        # AWS key: the example from the AWS docs must match; the base64 of the built-in font in Pillow 13.0.0 ImageFont.py must not (caught by a real scan of the zip)
        aws = [("g", b"aws_access_key_id = AKIA" + b"IOSFODNN7EXAMPLE\n"), ("h", b"...AwAaAKIAAQAAAAAABAAHAM0AAQA...")]
        assert scan_blobs(aws, []) == {"AWS key": ["g"]}, scan_blobs(aws, [])
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:   # zips inside (base_library.zip, docx) must be unpacked and scanned
            z.writestr("word/document.xml", b"<w:t>ya29." + b"a0AfH6SMBq7Lk2Zt9WcVb3Np1Hd8Xr</w:t>")
        got = scan_blobs(list(walk("x.docx", buf.getvalue())), [])
        assert "x.docx/word/document.xml" in got.get("Google access token", []), got
    # verify's note about the public source repo, never a failure: the same tree is no note; a tree from this release's history
    # means export it; a tree from elsewhere means do not; a tree found nowhere, or a repo that cannot be read, means check by hand
    commit, t_rel, t_old, t_side, t_none = "a" * 40, "1" * 40, "2" * 40, "3" * 40, "4" * 40

    def git(*a):                                          # answers only the calls expected for this release commit
        answers = {("rev-parse", commit + "^{tree}"): t_rel, ("log", "--format=%T", commit): t_rel + "\n" + t_old,
                   ("log", "--branches", "--tags", "--remotes", "--format=%T"): "\n".join((t_rel, t_old, t_side))}
        return answers[a]

    def no_commit(*a):                                    # the release commit is not in this clone
        die("git rev-parse failed: fatal: ambiguous argument")
    assert public_sync_note(commit, lambda: t_rel, git) is None
    assert "export this release (aaaaaaa) there" in public_sync_note(commit, lambda: t_old, git)
    assert "do not export it" in public_sync_note(commit, lambda: t_side, git)
    assert "by hand before exporting" in public_sync_note(commit, lambda: t_none, git)
    assert "could not compare" in public_sync_note(commit, lambda: "", git)       # gh answered without a tree id
    assert "could not compare" in public_sync_note(commit, lambda: t_rel, no_commit)

    def unreadable():
        die("gh api failed: HTTP 404\nsecond line")

    def missing():
        raise FileNotFoundError("gh")
    got = public_sync_note(commit, unreadable, git)
    assert "could not compare" in got and "HTTP 404" in got and "\n" not in got and "Stopped" not in got, got
    assert "could not compare" in public_sync_note(commit, missing, git)
    print("ok")


def main(argv=None):
    p = argparse.ArgumentParser(description="Release the submit binary to einfo-dist")
    p.add_argument("--selftest", action="store_true")
    sub = p.add_subparsers(dest="cmd")
    s = sub.add_parser("keygen")
    s.add_argument("path", nargs="?", default=DEFAULT_KEY)
    s = sub.add_parser("pack-check")
    s.add_argument("folder", nargs="?", default=ROOT / "mcpb", type=pathlib.Path)
    s = sub.add_parser("preflight")
    s.add_argument("--mac-run", required=True)
    s.add_argument("--mac-repo", default=REPO, choices=MAC_REPOS, help="repository the Mac run is in (default: %(default)s)")
    s = sub.add_parser("scan")
    s.add_argument("paths", nargs="+")
    s.add_argument("--canary", default=CANARY)
    s = sub.add_parser("manifest")
    s.add_argument("folder", type=pathlib.Path)
    s.add_argument("--cms-site", required=True, choices=CMS_SITES)
    s.add_argument("--min-shell", default=MIN_SHELL)
    s.add_argument("--shell-latest", default=None)
    s.add_argument("--disabled", default=None)
    s = sub.add_parser("sign")
    s.add_argument("folder", type=pathlib.Path)
    s.add_argument("--key", default=DEFAULT_KEY)
    s = sub.add_parser("upload")
    s.add_argument("folder", type=pathlib.Path)
    s.add_argument("--notes", required=True)
    s.add_argument("--draft", action="store_true")
    s.add_argument("--dry-run", action="store_true")
    s = sub.add_parser("verify")
    s.add_argument("version")
    a = p.parse_args(argv)
    if a.selftest:
        return _selftest()
    if a.cmd == "keygen":
        x = keygen(a.path, ask_passphrase("New passphrase (at least %d characters, store it in a password manager): " % MIN_PASSPHRASE, confirm=True))
        print("Private key: %s\nPublic key x (paste into RELEASE_PUBKEY_X in mcpb/submit/update.mjs; a new shell must be released): %s" % (a.path, x))
    elif a.cmd == "pack-check":
        pack_check(a.folder)
    elif a.cmd == "preflight":
        preflight(a.mac_run, a.mac_repo)
    elif a.cmd == "scan":
        paths = [str(f) for x in a.paths for f in (sorted(pathlib.Path(x).iterdir()) if os.path.isdir(x) else [pathlib.Path(x)])
                 if f.is_file()]
        if scan(paths, a.canary):
            raise SystemExit(1)
    elif a.cmd == "manifest":
        cmd_manifest(a.folder, a.min_shell, a.cms_site, a.disabled, a.shell_latest)
    elif a.cmd == "sign":
        cmd_sign(a.folder, a.key)
    elif a.cmd == "upload":
        cmd_upload(a.folder, a.notes, a.dry_run, a.draft)
    elif a.cmd == "verify":
        cmd_verify(a.version)
    else:
        p.print_help()


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    main()
