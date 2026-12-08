"""Borrow the browser's Google login to sign in to the CMS: a dedicated browser window lets the person log in, then the session cookie the CMS issued is read from that profile.

It is split in two because Google blocks browsers driven by a program (navigator.webdriver is true when debugging flags are passed), so the login window carries no debugging or automation flags at all.
The browser is looked up in the order Chrome, Edge, Firefox and the first one found is used (colleagues may normally use a different browser), and each of the three keeps its profile in its own folder:
- Chrome: to read the cookie, start a headless Chrome on the same profile and speak the DevTools protocol over a pipe, opening no port.
  Since Chrome 136 the default profile does not accept remote debugging, so it must be a dedicated profile.
- Edge: the same flags as Chrome.
- Firefox: cookies are unencrypted and stored in the profile's cookies.sqlite; copy it and read it with sqlite3, with no need to start a headless browser.
Safari is not supported: its cookies are readable only if the tool is given "Full Disk Access", which is not recommended.

The cookie value goes only back to the caller (`cms.py`) and stays in memory: this module never prints it, writes it to a file or a log, and error messages never carry it. Standard library only, bundled into the submit binary together with `cms.py`.

    python browser_session.py login [GraphQL URL]   # open the login window (defaults to the test site)
    python browser_session.py check [GraphQL URL]   # who the CMS recognizes and when the login expires (never prints the cookie value)
    python browser_session.py --selftest            # pure-logic self-test, no browser, no network
"""
import json
import os
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit

COOKIE = "keystonejs-session"   # the name hard-coded by Keystone 6 statelessSessions (@keystone-6/core 5.2.0), unchanged in the CMS
TEST_GQL = "https://cms-dev.e-info.org.tw/api/graphql"   # the CLI defaults to the test site (development always targets the test site)
TIMEOUT = 30                    # upper limit for a whole headless Chrome run (about 0.5 s locally)

# When a user says they are done, the window is often still open. On Mac the browser keeps running after its window is closed, so the profile stays held and the whole program must quit.
# When reading the login state, the tool itself asks the dedicated login browser to quit (close_login_browser), and only if that fails does it ask the person to close it by hand
CLOSE = "把整個視窗關掉（Windows 按右上角 X；Mac 要按 Command+Q 結束，只關視窗不算）"
# The command-line login command is documented in the README and not written here: a model would read it out to colleagues who never use a command line
HOW_TO_LOGIN = ("請執行 cms_login，在跳出的瀏覽器視窗（Chrome、Edge 或 Firefox）"
                "用 Google 登入後台，看到後台畫面後回來再試一次就好（Chrome、Edge 的登入視窗工具會自己關掉；"
                "Firefox 用你平常的視窗，不用關）。只在工具跳出的視窗登入才算，在 AI 程式內建的瀏覽器登入，工具讀不到。")
NOT_LOGGED_IN = "還沒登入環資後台，或登入已過期（登入一次約管一天）。" + HOW_TO_LOGIN
NOT_RECOGNIZED = ("CMS 不認得這次登入（可能過期、帳號被刪，或登入的不是這個站）。" + HOW_TO_LOGIN
                  + "重新登入還是這樣，請找負責的同事（CMS 的登入機制可能改了）。")
IN_USE = ("登入用的瀏覽器還開著，工具請它結束但它沒關（可能跳出了詢問視窗）：登入完成後請" + CLOSE
          + "，再試一次。一直這樣請找負責的同事。")
CLOSE_WAIT = 15                 # upper limit (seconds) to wait for the profile to be released after asking the login browser to quit
# A just-opened login window is not closed: a model may open the window and call the tool right away, before the person has logged in. On Mac a just-started Chrome also takes a while to exit on SIGTERM
JUST_OPENED = 20
JUST_OPENED_MSG = "登入視窗剛開：請先在那個視窗用 Google 登入後台，看到後台畫面後再回來繼續。"
NO_ANSWER = "讀不到登入狀態：無頭瀏覽器沒回應就結束了（逾時，或被防毒擋下）。請再試一次；一直這樣請找負責的同事。"
NO_BROWSER = ("找不到 Chrome、Edge 或 Firefox。平常用什麼瀏覽器都可以，但登入環資後台要借其中一個（Safari 不支援）："
              "請安裝 Chrome，或在環境變數 EINFO_CHROME 寫 Chrome 執行檔的完整路徑。")
BAD_DB = "讀不到 Firefox 的登入狀態（設定檔裡的 cookie 資料庫打不開）。" + HOW_TO_LOGIN + "一直這樣請找負責的同事。"

CHROME_PATHS = (
    r"%ProgramFiles%\Google\Chrome\Application\chrome.exe",
    r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe",
    r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe",            # installed for the current user only
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",     # running this file directly is what starts a separate browser (not via open)
    "~/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
)
EDGE_PATHS = (                  # built into Windows 11
    r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe",
    r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
)
FIREFOX_PATHS = (
    r"%ProgramFiles%\Mozilla Firefox\firefox.exe",
    r"%ProgramFiles(x86)%\Mozilla Firefox\firefox.exe",
    "/Applications/Firefox.app/Contents/MacOS/firefox",
)
# stdout is the MCP channel, so not a single character of browser output may leak into it
_QUIET = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _from_progid(progid):
    """Windows default browser ProgId -> name (ChromeHTML, MSEdgeHTM, FirefoxURL-...); anything else returns None."""
    p = (progid or "").lower()
    return "Chrome" if p.startswith("chromehtml") else "Edge" if p.startswith("msedgehtm") else \
        "Firefox" if p.startswith("firefoxurl") else None


def _from_handlers(handlers):
    """macOS LaunchServices LSHandlers -> the default https browser's name; Safari and others return None."""
    ids = {"com.google.chrome": "Chrome", "com.microsoft.edgemac": "Edge", "org.mozilla.firefox": "Firefox"}
    for h in handlers or []:
        if str(h.get("LSHandlerURLScheme", "")).lower() == "https":
            return ids.get(str(h.get("LSHandlerRoleAll", "")).lower())
    return None


def default_browser():
    """If the user's default browser is Chrome, Edge or Firefox, return its name; otherwise (Safari, unreadable) return None.
    The login window opens in whichever browser the user prefers. Only the kind of browser is read; login still uses the tool's dedicated profile and never touches the everyday one."""
    try:
        if sys.platform == "win32":
            import winreg
            key = r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\https\UserChoice"
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
                return _from_progid(winreg.QueryValueEx(k, "ProgId")[0])
        if sys.platform == "darwin":
            import plistlib
            p = os.path.expanduser("~/Library/Preferences/com.apple.LaunchServices/com.apple.launchservices.secure.plist")
            with open(p, "rb") as f:
                return _from_handlers(plistlib.load(f).get("LSHandlers"))
    except (OSError, ValueError):          # plistlib.InvalidFileException is a subclass of ValueError
        pass
    return None


def browser(candidates=None, default=None):
    """Returns (name, executable, dedicated profile): if the user's default browser is one of Chrome, Edge or Firefox it is used first,
    then the first found in the order Chrome (EINFO_CHROME can name it) -> Edge -> Firefox. default="" means ignore the default (for self-tests).
    Each browser keeps its profile in its own folder so two browsers never fight over one. Both login and reading go through here, so the one picked is always the same."""
    cands = candidates or (("Chrome", (os.environ.get("EINFO_CHROME", ""),) + CHROME_PATHS),
                           ("Edge", EDGE_PATHS), ("Firefox", FIREFOX_PATHS))
    if default is None:                    # EINFO_CHROME explicitly names which Chrome to use (development and self-tests rely on it too), overriding the system default
        default = "Chrome" if os.environ.get("EINFO_CHROME") else default_browser()
    pref = default
    for name, paths in sorted(cands, key=lambda c: c[0] != pref):   # stable sort: the default goes first and the rest keep their order
        for p in paths:
            p = os.path.expanduser(os.path.expandvars(p))
            if p and os.path.isfile(p):
                if name == "Firefox":      # Firefox is not isolated: it uses the user's everyday profile (None if there is none)
                    return name, p, firefox_profile()
                return name, p, profile_dir(name.lower() + "-profile")
    raise RuntimeError(NO_BROWSER)


def firefox_base():
    if sys.platform == "win32":
        return os.path.join(os.environ.get("APPDATA", ""), "Mozilla", "Firefox")
    if sys.platform == "darwin":
        return os.path.expanduser("~/Library/Application Support/Firefox")
    return os.path.expanduser("~/.mozilla/firefox")


def firefox_profile(base=None):
    """The Firefox profile the user normally uses (not isolated: Firefox cookies are unencrypted, and a program running as the user can read them anyway).
    Following profiles.ini: first the Default of [Install...] (the profile this installation opens by default), then the [Profile...] with Default=1,
    and failing that the first [Profile...]. Returns None if none is found (Firefox never opened)."""
    import configparser
    base = base or firefox_base()
    ini = configparser.ConfigParser(strict=False, interpolation=None)
    ini.optionxform = str
    try:
        ini.read(os.path.join(base, "profiles.ini"), encoding="utf-8")
    except (OSError, configparser.Error):
        return None
    paths = [ini[s]["Default"] for s in ini.sections() if s.startswith("Install") and ini[s].get("Default")]
    profiles = [ini[s] for s in ini.sections() if s.startswith("Profile") and ini[s].get("Path")]
    paths += [p["Path"] for p in profiles if p.get("Default") == "1"] + [p["Path"] for p in profiles]
    for rel in paths:
        p = rel if os.path.isabs(rel) else os.path.join(base, *rel.replace("\\", "/").split("/"))
        if os.path.isdir(p):
            return os.path.normpath(p)
    return None


def profile_dir(sub="chrome-profile"):
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~/Library/Application Support")
    return os.environ.get("EINFO_CHROME_PROFILE") or os.path.join(base, "einfo-cms-mcp", sub)


def site_url(gql_url):
    """GraphQL URL -> CMS home page. The Google login callback is bound to the CMS's own domain, so a run.app URL cannot log in."""
    u = urlsplit(gql_url or "")
    if not u.hostname:
        raise RuntimeError("CMS 網址看不懂：%s" % gql_url)
    if u.hostname.endswith(".run.app"):
        raise RuntimeError("瀏覽器登入要用 CMS 自己的網域（測試站 %s），Cloud Run 的 run.app 網址登不進 Google。"
                           "請把 CMS_GRAPHQL_URL 改成 CMS 自己的網域（0.9.2 起安裝檔不再有網址欄，只有命令列與開發時會設到它）。"
                           % TEST_GQL)
    return "%s://%s/" % (u.scheme, u.netloc)


def profile_in_use(profile, name="Chrome"):
    """Whether a browser has this profile open (the login window not yet closed). Starting another while it is open merges into that window, and Firefox's cookies may not have been written back yet."""
    if sys.platform == "win32":    # while open it holds an exclusive lock file (deleted on close) that other programs cannot open: lockfile for Chrome and Edge, parent.lock for Firefox
        try:
            open(os.path.join(profile, "parent.lock" if name == "Firefox" else "lockfile"), "rb").close()
        except FileNotFoundError:
            return False
        except PermissionError:
            return True
        return False
    if name == "Firefox":          # macOS: while Firefox is open it holds an fcntl lock on .parentlock, so being able to take the lock means nobody has it open
        import fcntl
        try:
            fd = os.open(os.path.join(profile, ".parentlock"), os.O_RDWR)
        except OSError:
            return False
        try:
            fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return True
        finally:
            os.close(fd)           # closing the file releases the lock just taken
        return False
    try:                           # macOS: the SingletonLock of Chrome and Edge is a symlink pointing at "hostname-pid"
        os.kill(int(os.readlink(os.path.join(profile, "SingletonLock")).rsplit("-", 1)[1]), 0)
    except (OSError, ValueError, IndexError):
        return False
    return True


def _sys32(*parts):
    """Full path of a Windows system program. Bare names are not used: a bare name is resolved via PATH (even the working directory) and could run a same-named file someone planted."""
    return os.path.join(os.environ.get("SystemRoot") or r"C:\Windows", "System32", *parts)


def _uses_profile(cmdline, profile):
    """Whether the command line uses this dedicated profile: the path must be followed by a quote, a space or the end, so chrome-profile2 does not count; case-insensitive on Windows."""
    hay, needle = (cmdline.lower(), profile.lower()) if sys.platform == "win32" else (cmdline, profile)
    i = hay.find(needle)
    while i >= 0:
        rest = hay[i + len(needle):i + len(needle) + 1]
        if rest in ("", '"', "'", " "):
            return True
        i = hay.find(needle, i + 1)
    return False


def profile_processes(profile, listing=None):
    """The browser main processes using this dedicated profile: [(pid, is_headless)]. Only the command line is looked at; child processes (--type=, -contentproc) do not count.
    listing is [(pid, command line)], for self-tests; if not given, the system is asked (Windows queries Win32_Process through PowerShell, other platforms use ps)."""
    if listing is None:
        listing = []
        try:
            if sys.platform == "win32":
                ps = ("Get-CimInstance Win32_Process -Filter \"Name='chrome.exe' or Name='msedge.exe' or Name='firefox.exe'\""
                      " | ForEach-Object { [string]$_.ProcessId + [char]9 + $_.CommandLine }")
                out = subprocess.run([_sys32("WindowsPowerShell", "v1.0", "powershell.exe"), "-NoProfile", "-NonInteractive",
                                      "-Command", ps], capture_output=True, stdin=subprocess.DEVNULL, timeout=20,
                                     creationflags=0x08000000).stdout   # CREATE_NO_WINDOW
                lines = out.decode("utf-8", "replace").splitlines()
                listing = [(int(p), c) for p, _, c in (ln.partition("\t") for ln in lines) if p.strip().isdigit()]
            else:
                out = subprocess.run(["/bin/ps", "-axo", "pid=,command="], capture_output=True, stdin=subprocess.DEVNULL,
                                     timeout=10).stdout.decode("utf-8", "replace")
                listing = [(int(p), c) for p, _, c in (ln.strip().partition(" ") for ln in out.splitlines()) if p.isdigit()]
        except (OSError, subprocess.SubprocessError):
            return []
    return [(pid, "--headless" in c) for pid, c in listing      # Firefox child processes (tabs, GPU) all carry -parentBuildID
            if _uses_profile(c, profile) and not any(k in c for k in ("--type=", "-contentproc", "-parentBuildID"))]


def _opened_marker(profile):
    return profile.rstrip("/\\") + ".opened"   # beside the profile (not inside it), recording when the login window was opened


def opened_ago(profile, now=None):
    """How many seconds the login window has been open; with no record, treat it as long ago."""
    try:
        with open(_opened_marker(profile)) as f:
            return (now or time.time()) - float(f.read().strip())
    except (OSError, ValueError):
        return float("inf")


def close_login_browser(profile, name="Chrome", wait=CLOSE_WAIT):
    """Ask the browser holding the dedicated profile to quit, the same as a person pressing Command+Q or the top-right X, so the login state is saved first: Mac sends SIGTERM;
    Windows uses taskkill (without /F) to ask it to close its window. Only processes whose command line carries this profile are touched, and the everyday browser is left alone.
    A headless process with no window to close (an interrupted earlier read) is simply ended. Returns whether the profile was released."""
    ours = {os.path.normcase(os.path.dirname(profile_dir("x"))), os.path.normcase(os.environ.get("EINFO_CHROME_PROFILE", ""))}
    ours.discard("")               # when EINFO_CHROME_PROFILE is unset, do not leave an empty string in the set
    p = os.path.normcase(os.path.normpath(profile))
    if os.path.dirname(p) not in ours and p not in ours:
        return False               # only close browsers opened on the tool's own profile (under einfo-cms-mcp or explicitly named); the user's everyday ones are never touched
    procs = profile_processes(profile)
    for pid, headless in procs:
        try:
            if sys.platform == "win32":
                subprocess.run([_sys32("taskkill.exe"), "/PID", str(pid)] + (["/F"] if headless else []), timeout=15, **_QUIET)
            else:
                import signal
                os.kill(pid, signal.SIGTERM)
        except (OSError, subprocess.SubprocessError):
            pass
    deadline = time.time() + (wait if procs else 0)
    while profile_in_use(profile, name):
        if time.time() >= deadline:
            return False
        time.sleep(0.5)
    return True


def _login_args(name, exe, profile, url):
    # No debugging or automation flags: with them navigator.webdriver would be true and Google would block the login
    if name == "Firefox":          # Firefox is not isolated: open a tab in the user's everyday Firefox (merged into it if already open)
        return [exe, url]
    return [exe, "--user-data-dir=" + profile, "--no-first-run", "--no-default-browser-check", url]


PROFILE_NAME = "環資編輯助手"   # the name the dedicated profile shows in Chrome and Edge, so colleagues recognize it at a glance as the tool's login window


def _name_profile(profile, title=PROFILE_NAME):
    """Rename the dedicated profile's displayed name to title (Local State and Default\\Preferences). Only profiles still on the browser's default name are changed; a name a person set is left alone.
    This must happen while the browser does not have this profile open: Chrome and Edge write their in-memory values back to Local State on close. If it fails, so be it; login is not blocked."""
    try:
        for rel, keys in (("Local State", ("profile", "info_cache", "Default")), (os.path.join("Default", "Preferences"), ("profile",))):
            path = os.path.join(profile, rel)
            data = {}
            if os.path.exists(path):
                with open(path, encoding="utf-8") as f:
                    data = json.load(f)
            node = data
            for k in keys:
                node = node.setdefault(k, {})
            if rel == "Local State":
                if node.get("is_using_default_name", True) is False and node.get("name"):
                    return                           # a person changed the name: leave both files alone
                node["is_using_default_name"] = False
            node["name"] = title
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path + ".tmp", "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
            os.replace(path + ".tmp", path)
    except (OSError, ValueError, AttributeError):
        pass


def _reader_args(exe, profile):
    return [exe, "--headless", "--remote-debugging-pipe", "--user-data-dir=" + profile,
            "--no-first-run", "--no-default-browser-check", "about:blank"]


def open_login_window(gql_url):
    """Open the dedicated browser window on the CMS home page and return without waiting for the login (MCP tools time out). Returns the instructions for the person."""
    url = site_url(gql_url)
    name, exe, profile = browser()
    if name == "Firefox":          # the everyday Firefox: just open a tab, never close it and do not record the open time
        subprocess.Popen(_login_args(name, exe, profile, url), **_QUIET)
        return ("已在你平常的 Firefox 開啟環資後台。請用 Google 登入，用自己的 e-info 帳號，看到後台畫面後"
                "回來繼續就好，不用關視窗。登入一次約管一天。")
    if profile_in_use(profile, name):
        return ("登入視窗已經開著了：請在那個 %s 視窗用 Google 登入後台，看到後台畫面後回來繼續就好，"
                "工具會自己關掉那個視窗。" % name)
    os.makedirs(profile, mode=0o700, exist_ok=True)
    _name_profile(profile)         # confirmed above that it is not open, so the browser will not overwrite the rename
    subprocess.Popen(_login_args(name, exe, profile, url), **_QUIET)
    with open(_opened_marker(profile), "w") as f:
        f.write(str(time.time()))
    # The reply carries no URL: with one, the model would open it itself and colleagues would click the link in the conversation, opening it in an AI app's built-in browser, where a login cannot be read by the tool
    return ("已開登入視窗（%s），沒跳到最前面的話看一下工作列（Mac 看 Dock）。請在那個視窗按 Google 登入、"
            "用自己的 e-info 帳號登入，看到後台畫面後回來繼續就好，工具會自己關掉那個視窗。"
            "只在這個視窗登入才算，別點對話裡的連結，也別在 AI 程式內建的瀏覽器登入。"
            "瀏覽器問要不要同步或匯入資料，選不要。登入一次約管一天。" % name)


def read_cookie(gql_url):
    """Returns (cookie value, expiry as epoch seconds); (None, None) if not logged in or expired. The value goes only to the caller; this module neither keeps nor prints it."""
    url = site_url(gql_url)
    name, exe, profile = browser()
    if not profile or not os.path.isdir(profile):
        return None, None
    if name == "Firefox":          # the everyday Firefox can be read while open (copy cookies.sqlite along with -wal), without closing the user's browser
        host = urlsplit(url).hostname
        return _pick(_firefox_cookies(profile, host, urlsplit(url).scheme == "https"), host)
    if profile_in_use(profile, name):
        if opened_ago(profile) < JUST_OPENED:
            raise RuntimeError(JUST_OPENED_MSG)
        if not close_login_browser(profile, name):
            raise RuntimeError(IN_USE)
    host = urlsplit(url).hostname
    return _pick(_get_cookies(exe, profile, url), host)


def _pick(cookies, host):
    """Take only the session cookie of the CMS host itself; parent domains, other hosts and other names are all rejected."""
    for c in cookies:
        if c.get("name") == COOKIE and c.get("domain") == host and c.get("value"):
            return c["value"], c.get("expires")
    return None, None


def _firefox_cookies(profile, host, secure):
    """Firefox keeps cookies in the profile's cookies.sqlite (WAL mode). Copy it with -wal into a temp folder and read from there, leaving the profile itself untouched;
    only the CMS host's session cookie is queried, and the temp folder is deleted entirely afterwards. Older versions store expiry in seconds and newer ones in milliseconds; both are accepted.
    secure (an https CMS): only a cookie flagged Secure, as the CMS sets it over https. One without the flag was set over plain http, possibly
    planted on an open network, and would put the user's drafts under someone else's session. A local http dev site sets no Secure cookies."""
    import shutil
    import sqlite3
    import tempfile
    src = os.path.join(profile, "cookies.sqlite")
    if not os.path.isfile(src):
        return []
    with tempfile.TemporaryDirectory() as d:
        for tail in ("", "-wal"):   # what has not been written back to the main file is in -wal
            if os.path.isfile(src + tail):
                shutil.copyfile(src + tail, os.path.join(d, "cookies.sqlite" + tail))
        try:
            db = sqlite3.connect(os.path.join(d, "cookies.sqlite"))
            try:
                rows = db.execute("SELECT name, value, host, expiry FROM moz_cookies WHERE host = ? AND name = ?"
                                  + (" AND isSecure = 1" if secure else ""), (host, COOKIE)).fetchall()
            finally:
                db.close()          # close first, or the temp folder cannot be deleted (Windows)
        except sqlite3.Error:
            raise RuntimeError(BAD_DB) from None
    jar = [{"name": n, "value": v, "domain": h, "expires": e / 1000 if e > 1e11 else e} for n, v, h, e in rows]
    return [c for c in jar if c["expires"] > time.time()]     # Chrome does not return expired cookies, so filter them here


def _rpc(write, read):
    """The DevTools protocol over a pipe: each message is a piece of JSON ending in \\0. Returns call(method, params, session) -> result."""
    n, buf = 0, b""

    def call(method, params=None, session=None):
        nonlocal n, buf
        n += 1
        msg = {"id": n, "method": method, "params": params or {}}
        if session:
            msg["sessionId"] = session
        write(json.dumps(msg).encode() + b"\0")
        while True:
            while b"\0" not in buf:
                chunk = read()
                if not chunk:
                    raise RuntimeError(NO_ANSWER)
                buf += chunk
            raw, buf = buf.split(b"\0", 1)
            reply = json.loads(raw)
            if reply.get("id") == n:          # anything else is an event or someone else's reply; skip it
                if "error" in reply:
                    raise RuntimeError("讀登入狀態失敗（DevTools：%s）" % reply["error"].get("message", ""))
                return reply["result"]
    return call


def _get_cookies(exe, profile, url):
    """Start a headless Chrome (or Edge) on the same profile and, over a pipe, ask only for the cookies this URL would carry (never those of Google or other sites)."""
    args = _reader_args(exe, profile)
    to_r, to_w = os.pipe()          # we write -> Chrome reads
    from_r, from_w = os.pipe()      # Chrome writes -> we read
    if sys.platform == "win32":     # Windows cannot pass fd 3 and 4: hand Chrome the two handles and say which they are through arguments
        import msvcrt
        hs = [msvcrt.get_osfhandle(to_r), msvcrt.get_osfhandle(from_w)]
        for h in hs:
            os.set_handle_inheritable(h, True)
        si = subprocess.STARTUPINFO()
        si.lpAttributeList = {"handle_list": hs}
        proc = subprocess.Popen(args + ["--remote-debugging-io-pipes=%d,%d" % tuple(hs)], startupinfo=si, **_QUIET)
    else:                           # macOS: Chrome always reads fd 3 and writes fd 4, so use sh to attach the pipes to those two numbers
        proc = subprocess.Popen(["/bin/sh", "-c", 'exec "$0" "$@" 3<&%d 4>&%d' % (to_r, from_w)] + args,
                                pass_fds=(to_r, from_w), **_QUIET)
    os.close(to_r)
    os.close(from_w)
    timer = threading.Timer(TIMEOUT, proc.kill)    # kill it if stuck; once killed the pipe disconnects and the read gets EOF and raises an error
    timer.start()
    try:
        call = _rpc(lambda b: os.write(to_w, b), lambda: os.read(from_r, 65536))
        target = call("Target.createTarget", {"url": "about:blank"})["targetId"]
        session = call("Target.attachToTarget", {"targetId": target, "flatten": True})["sessionId"]
        return call("Network.getCookies", {"urls": [url]}, session)["cookies"]
    except (OSError, ValueError):   # pipe broken or reply not JSON: treat both as no answer and never put raw content into the message
        raise RuntimeError(NO_ANSWER) from None
    finally:
        try:                        # only a normal close tidies the profile; a hang is handled by the timer
            os.write(to_w, b'{"id":0,"method":"Browser.close"}\0')
        except OSError:
            proc.kill()
        proc.wait()
        timer.cancel()
        os.close(to_w)
        os.close(from_r)


def _selftest():
    """Pure logic, no browser, no network: URLs, picking only the CMS host's cookie, splitting pipe messages, each browser's flags,
    the order of picking a browser, and reading Firefox's cookie file (a fake cookies.sqlite)."""
    assert site_url(TEST_GQL) == "https://cms-dev.e-info.org.tw/"
    for bad in ("https://example.run.app/api/graphql", "不是網址", None):
        try:
            site_url(bad)
            raise AssertionError("該擋沒擋：%r" % bad)
        except RuntimeError:
            pass
    host = "cms-dev.e-info.org.tw"
    jar = [{"name": COOKIE, "domain": ".e-info.org.tw", "value": "上層網域"},
           {"name": "other", "domain": host, "value": "別的名字"},
           {"name": COOKIE, "domain": "cms.e-info.org.tw", "value": "別的主機"},
           {"name": COOKIE, "domain": host, "value": "V", "expires": 123.0}]
    assert _pick(jar, host) == ("V", 123.0)
    assert _pick(jar[:3], host) == (None, None)
    # pipe: one reply split into two chunks with an event ahead of it; only its own id counts; error replies and disconnects must both raise
    sent = []
    chunks = [b'{"method":"Target.attachedToTarget","params":{}}\0{"id":1,"res', b'ult":{"ok":1}}\0',
              b'{"id":2,"error":{"message":"boom"}}\0']
    call = _rpc(sent.append, lambda: chunks.pop(0) if chunks else b"")
    assert call("A") == {"ok": 1} and json.loads(sent[0][:-1]) == {"id": 1, "method": "A", "params": {}}
    for args, want in ((("B", {}, "S"), "boom"), (("C",), NO_ANSWER)):
        try:
            call(*args)
            raise AssertionError("該報錯沒報錯：%s" % args[0])
        except RuntimeError as e:
            assert want in str(e), str(e)
    assert json.loads(sent[1][:-1])["sessionId"] == "S"
    # The login window carries no debugging or automation flags; reading goes through the pipe only and opens no port
    for name in ("Chrome", "Edge", "Firefox"):
        login = " ".join(_login_args(name, "exe", "P", "https://x/"))
        assert not any(f in login for f in ("remote-debugging", "headless", "automation", "marionette")), login
    assert _login_args("Firefox", "exe", "P", "u") == ["exe", "u"], "Firefox 不隔開：在平常的 Firefox 開分頁"
    reader = " ".join(_reader_args("chrome", "P"))
    assert "--remote-debugging-pipe" in reader and "--remote-debugging-port" not in reader, reader
    # Auto-closing the login browser: only main processes whose command line carries this profile are picked, headless ones are flagged separately; child processes, other folders with the same name prefix, and the everyday browser do not count
    prof = os.path.join("C:\\x" if sys.platform == "win32" else "/x", "einfo-cms-mcp", "chrome-profile")
    fox = prof.replace("chrome", "firefox")
    listing = [(11, 'chrome --user-data-dir="%s" --no-first-run https://cms-dev.e-info.org.tw/' % prof),
               (12, "chrome --type=renderer --user-data-dir=%s" % prof),
               (13, "chrome --headless --remote-debugging-pipe --user-data-dir=%s --no-first-run about:blank" % prof),
               (14, "chrome --user-data-dir=%s2 https://x/" % prof),
               (15, "chrome"),
               (16, "firefox -profile %s -no-remote -new-instance https://x/" % fox),
               (17, "firefox -contentproc -profile %s" % fox),
               (18, "Firefox GPU Helper -parentBuildID 1 -profile %s" % fox)]
    assert profile_processes(prof, listing) == [(11, False), (13, True)], profile_processes(prof, listing)
    assert profile_processes(fox, listing) == [(16, False)], profile_processes(fox, listing)
    assert _uses_profile("x --user-data-dir=%s" % prof, prof) and not _uses_profile("x %s-old" % prof, prof)
    if sys.platform == "win32":
        assert _uses_profile(listing[0][1].upper(), prof), "Windows 的路徑不分大小寫"
    import tempfile as _tf
    with _tf.TemporaryDirectory() as td:
        p = os.path.join(td, "chrome-profile")
        assert opened_ago(p) == float("inf"), "沒開過就當很久以前"
        with open(_opened_marker(p), "w") as f:
            f.write("1000")
        assert opened_ago(p, now=1005) == 5 and opened_ago(p, now=1005) < JUST_OPENED
        assert _opened_marker(p + os.sep).endswith("chrome-profile.opened")

    def _json(*parts):
        with open(os.path.join(*parts), encoding="utf-8") as f:
            return json.load(f)
    with _tf.TemporaryDirectory() as td:   # the dedicated profile's name: a brand-new one, one still on the default name, one a person renamed
        fresh = os.path.join(td, "fresh")
        _name_profile(fresh)
        c = _json(fresh, "Local State")["profile"]["info_cache"]["Default"]
        assert c["name"] == PROFILE_NAME and c["is_using_default_name"] is False
        assert _json(fresh, "Default", "Preferences")["profile"]["name"] == PROFILE_NAME
        old = os.path.join(td, "old")
        os.makedirs(old)
        with open(os.path.join(old, "Local State"), "w", encoding="utf-8") as f:
            json.dump({"profile": {"info_cache": {"Default": {"name": "你的 Chrome", "is_using_default_name": True,
                                                               "avatar_icon": "x"}}}, "browser": {"k": 1}}, f)
        _name_profile(old)
        j = _json(old, "Local State")
        assert j["profile"]["info_cache"]["Default"]["name"] == PROFILE_NAME, "預設名要改掉"
        assert j["profile"]["info_cache"]["Default"]["avatar_icon"] == "x" and j["browser"] == {"k": 1}, "其他設定要留著"
        mine = os.path.join(td, "mine")
        os.makedirs(mine)
        with open(os.path.join(mine, "Local State"), "w", encoding="utf-8") as f:
            json.dump({"profile": {"info_cache": {"Default": {"name": "我的", "is_using_default_name": False}}}}, f)
        _name_profile(mine)
        assert _json(mine, "Local State")["profile"]["info_cache"]["Default"]["name"] == "我的", "人改過的不動"
        assert not os.path.exists(os.path.join(mine, "Default", "Preferences"))

    import sqlite3
    import tempfile
    saved = os.environ.pop("EINFO_CHROME_PROFILE", None)     # the code below checks the default profile folder name
    try:
        with tempfile.TemporaryDirectory() as d:
            assert not profile_in_use(d) and not profile_in_use(d, "Firefox")
            # Picking a browser: Chrome -> Edge -> Firefox, each profile in its own folder; with none of the three, ask the person to install Chrome
            exe, missing = os.path.join(d, "browser.exe"), os.path.join(d, "沒有這個檔")
            open(exe, "w").close()

            def pick(*have, default=""):
                return browser(tuple((n, (exe if n in have else missing,)) for n in ("Chrome", "Edge", "Firefox")),
                               default=default)
            assert pick("Chrome", "Edge", "Firefox")[0] == "Chrome"
            # The default browser goes first (only if installed), otherwise the original order; Safari and others do not matter
            assert pick("Chrome", "Edge", "Firefox", default="Edge")[0] == "Edge"
            assert pick("Chrome", "Firefox", default="Edge")[0] == "Chrome"
            assert [_from_progid(p) for p in ("ChromeHTML", "MSEdgeHTM", "FirefoxURL-308046B0AF4A39CB", "IE.HTTPS")] \
                == ["Chrome", "Edge", "Firefox", None]
            assert _from_handlers([{"LSHandlerURLScheme": "mailto", "LSHandlerRoleAll": "com.google.chrome"},
                                   {"LSHandlerURLScheme": "https", "LSHandlerRoleAll": "org.mozilla.firefox"}]) == "Firefox"
            assert _from_handlers([{"LSHandlerURLScheme": "https", "LSHandlerRoleAll": "com.apple.safari"}]) is None
            name, path, prof = pick("Edge", "Firefox")
            assert (name, path) == ("Edge", exe) and prof.endswith("edge-profile"), prof
            assert pick("Firefox")[2] == firefox_profile(), "Firefox 用平常的設定檔"
            # The everyday Firefox profile: the Default of [Install...] first, then Default=1, with paths relative to the folder holding profiles.ini
            fb = os.path.join(d, "ff")
            for sub in ("Profiles/a.default", "Profiles/b.default-release"):
                os.makedirs(os.path.join(fb, *sub.split("/")))
            ini = ("[Profile1]\nName=default\nIsRelative=1\nPath=Profiles/a.default\nDefault=1\n\n"
                   "[Profile0]\nName=default-release\nIsRelative=1\nPath=Profiles/b.default-release\n\n"
                   "[Install308046B0AF4A39CB]\nDefault=Profiles/b.default-release\nLocked=1\n")
            with open(os.path.join(fb, "profiles.ini"), "w", encoding="utf-8") as f:
                f.write(ini)
            assert firefox_profile(fb).endswith("b.default-release"), firefox_profile(fb)
            with open(os.path.join(fb, "profiles.ini"), "w", encoding="utf-8") as f:
                f.write(ini.split("[Install")[0])
            assert firefox_profile(fb).endswith("a.default"), firefox_profile(fb)
            assert firefox_profile(os.path.join(d, "沒有 Firefox")) is None
            # The tool closes only browsers on its own profile: the everyday Firefox profile is not under einfo-cms-mcp, so it is refused outright without looking at processes
            assert close_login_browser(os.path.join(fb, "Profiles", "b.default-release"), "Firefox", wait=0) is False
            try:
                pick()
                raise AssertionError("三個都沒有該報錯")
            except RuntimeError as e:
                assert "請安裝 Chrome" in str(e), str(e)
            # Firefox: copying -wal along is what makes data not yet written back to the main file readable; only the CMS host's unexpired entry is taken; milliseconds and seconds are both accepted
            db = sqlite3.connect(os.path.join(d, "cookies.sqlite"))
            later = int(time.time()) + 3600
            try:
                db.execute("PRAGMA journal_mode=WAL")
                db.execute("CREATE TABLE moz_cookies (name TEXT, value TEXT, host TEXT, expiry INTEGER, isSecure INTEGER)")
                db.executemany("INSERT INTO moz_cookies VALUES (?, ?, ?, ?, 1)", [
                    (COOKIE, "上層網域", ".e-info.org.tw", later), ("other", "別的名字", host, later),
                    (COOKIE, "別的主機", "cms.e-info.org.tw", later), (COOKIE, "V", host, later * 1000)])
                db.commit()            # leave the connection open, so the data is still in -wal
                assert _pick(_firefox_cookies(d, host, True), host) == ("V", later), "Firefox 的 cookie 讀錯了"
                # An https site takes only a Secure cookie (one set over plain http may be planted); a local http dev site has no Secure ones
                db.execute("UPDATE moz_cookies SET isSecure = 0 WHERE value = 'V'")
                db.commit()
                assert _pick(_firefox_cookies(d, host, True), host) == (None, None), "https 站點不能拿沒標 Secure 的 cookie"
                assert _pick(_firefox_cookies(d, host, False), host) == ("V", later), "http 開發站照舊讀得到"
                db.execute("UPDATE moz_cookies SET expiry = ? WHERE value = 'V'", (int(time.time()) - 60,))
                db.commit()
                assert _pick(_firefox_cookies(d, host, False), host) == (None, None), "過期的不能拿"
            finally:
                db.close()
            assert _firefox_cookies(os.path.join(d, "沒登入過"), host, True) == []
            os.makedirs(os.path.join(d, "壞"))
            with open(os.path.join(d, "壞", "cookies.sqlite"), "wb") as f:
                f.write(b"not a database" * 100)
            try:
                _firefox_cookies(os.path.join(d, "壞"), host, True)
                raise AssertionError("壞掉的 cookie 檔該報錯")
            except RuntimeError as e:
                assert "Firefox" in str(e), str(e)
    finally:
        if saved is not None:
            os.environ["EINFO_CHROME_PROFILE"] = saved
    print("ok")


if __name__ == "__main__":
    cmd, *rest = sys.argv[1:] or ["--help"]
    gql_url = rest[0] if rest else os.environ.get("CMS_GRAPHQL_URL", TEST_GQL)
    if cmd == "--selftest":
        _selftest()
    elif cmd == "login":
        print(open_login_window(gql_url))
    elif cmd == "check":
        os.environ.update(CMS_GRAPHQL_URL=gql_url)   # cms reads the URL at import time
        import cms
        try:
            me = cms.gql(cms.WHOAMI)["authenticatedItem"]
        except RuntimeError as e:
            sys.exit(str(e))
        name, _, profile = browser()
        print("CMS 認得：User %s（%s）\n登入到期：%s\n瀏覽器：%s（設定檔 %s）" % (
            me["id"], me["name"], time.strftime("%Y-%m-%d %H:%M", time.localtime(cms._expires)), name, profile))
    else:
        print(__doc__)
