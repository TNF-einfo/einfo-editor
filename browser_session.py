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
PROFILE_NAME = "環資編輯助手"   # the name the dedicated profile shows in Chrome and Edge, so colleagues recognize it at a glance as the tool's login window
# Which window the reply means when it says one closes by itself: the everyday browser may be open next to it (#124)
TOOL_WINDOW = "標題有「%s」的那個視窗" % PROFILE_NAME
# The command-line login command is documented in the README and not written here: a model would read it out to colleagues who never use a command line
HOW_TO_LOGIN = ("請執行 cms_login，在跳出的瀏覽器視窗（Chrome、Edge 或 Firefox）"
                "用 Google 登入後台，看到後台畫面後回來再試一次就好（Windows 的 Chrome、Edge 登入完成後，" + TOOL_WINDOW + "會自己關掉，"
                "其他瀏覽器視窗不受影響；Mac 的要回來說一聲才會關；Firefox 用你平常的視窗，不用關）。"
                "只在工具跳出的視窗登入才算，在 AI 程式內建的瀏覽器登入，工具讀不到。")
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


def login_url(gql_url):
    """Where the login window opens: the CMS's own Google sign-in start, the address its sign-in page's button goes to
    (public CMS source: packages/eic/admin/pages/signin.tsx; the handler seals its own state and needs nothing from the
    page). It saves the editor the click on that button at the daily re-login (#85)."""
    return site_url(gql_url) + "api/auth/google/start"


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


LAUNCH_GRACE = 20               # seconds after a launch during which another call opens nothing: Chrome and Edge show the profile as in use only about 0.3 s after starting, and Firefox is never checked


def _claim_launch(path, now=None, grace=LAUNCH_GRACE):
    """Whether this call may launch the login window: the first caller takes `path` (created exclusively, so two calls at the same instant cannot both
    win), and nobody else may launch until LAUNCH_GRACE seconds have passed. An older claim is taken over. Opening the window twice in that time
    (a host retrying, the assistant calling again, two calls at once) puts one more page into the same browser each time (#105).
    shortcut: two calls that both find an expired claim at the same instant can both launch; upgrade if that is ever seen."""
    now = now or time.time()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    try:
        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
        return True
    except FileExistsError:
        pass
    try:
        if now - os.path.getmtime(path) < grace:
            return False
        os.utime(path, (now, now))
    except OSError:
        pass
    return True


WATCH_LIMIT = 600               # seconds the login watcher lives; after that it gives up without closing anything
WATCH_CONFIRM = 2               # consecutive polls (about 1 s apart) that must show the signed-in page before the window is closed
GONE = "gone"                   # what the address-bar reader yields when the browser has exited
WATCH_START = 15                # seconds the watcher waits for the browser's main process to show up after the window was launched
DONE_NOTE = TOOL_WINDOW + "在登入完成後會自己關掉（其他瀏覽器視窗不受影響），不用再說一聲；沒關的話回來說一聲，工具會處理。"
ASK_NOTE = "看到後台畫面後回來說一聲，工具會關掉那個視窗。"
GAVE_UP = "上一個登入視窗等了 10 分鐘沒看到登入完成，所以沒有自動關；那個視窗不用了的話，請整個關掉。"

# Reads the address bar of the dedicated window through Windows' UI Automation (built into .NET Framework, nothing to install): the omnibox control is found by its
# class name, so the language of the browser does not matter. One line per second on stdout: "U<TAB>address<TAB>address..." (one per window), "N" (nothing readable), "GONE" (no listed process is left).
# It ends by itself after EINFO_WATCH_SECONDS or when the watcher (EINFO_WATCH_PARENT) is gone, and it only reads: it clicks and types nothing.
_PS_READER = r"""
$ErrorActionPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
$ids = @($env:EINFO_WATCH_PIDS -split ',' | ForEach-Object { [int]$_ })
$parent = [int]$env:EINFO_WATCH_PARENT
$end = (Get-Date).AddSeconds([int]$env:EINFO_WATCH_SECONDS)
$AE = [System.Windows.Automation.AutomationElement]
$TS = [System.Windows.Automation.TreeScope]
$bar = New-Object System.Windows.Automation.PropertyCondition($AE::ClassNameProperty, 'OmniboxViewViews')
while ((Get-Date) -lt $end) {
  if (-not (Get-Process -Id $ids)) { 'GONE'; break }
  if (-not (Get-Process -Id $parent)) { break }
  $seen = @()
  foreach ($p in $ids) {
    $wins = $AE::RootElement.FindAll($TS::Children, (New-Object System.Windows.Automation.PropertyCondition($AE::ProcessIdProperty, $p)))
    foreach ($w in $wins) {
      $e = $w.FindFirst($TS::Descendants, $bar)
      if ($e) { $v = $e.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).Current.Value; if ($v) { $seen += $v } }
    }
  }
  if ($seen) { 'U' + [char]9 + ($seen -join [char]9) } else { 'N' }
  Start-Sleep -Milliseconds 1000
}
"""


def _bar(text):
    """What the address bar shows -> 'host/path' in lower case: the scheme, the query string and the fragment are cut off (they can carry one-time sign-in codes and are never kept)."""
    t = text.strip().lower().split("?", 1)[0].split("#", 1)[0]     # the query first: it may itself contain "://"
    return t.split("://", 1)[-1]


def login_done(text, gql_url):
    """Whether this address-bar text is the signed-in CMS: the CMS's own host and a path that is not part of the sign-in flow.
    Observed on the test site (Chrome, 2026-12-21): cms-dev.e-info.org.tw/api/auth/google/start -> accounts.google.com/v3/signin/accountchooser -> .../challenge/pwd
    -> accounts.google.com.tw/accounts/SetSID -> cms-dev.e-info.org.tw (the home page; Chrome shows the root path as nothing)."""
    host, _, path = _bar(text).partition("/")
    return host == urlsplit(site_url(gql_url)).netloc.lower() and not path.startswith(("api/auth", "signin"))


def watch_login(profile, name, gql_url, samples, close=None, clock=time.monotonic, limit=WATCH_LIMIT):
    """The decision of the login watcher, with the system faked out for tests. samples yields what the reader saw each second: a list of address-bar texts (one per window),
    None (nothing readable) or GONE. Returns "closed" (signed in, the window was asked to quit and the profile released), "stuck" (asked, but the browser did not let go), "gone" (the person closed it first),
    "not-ours" (no recent .opened record: this tool did not open it, so nothing is touched), "timeout" (the limit passed without a signed-in page; nothing is closed)
    or "ended" (the reader stopped early, for example PowerShell would not run; nothing is closed)."""
    close = close or close_login_browser
    deadline, streak = clock() + limit, 0
    for sample in samples:
        if sample == GONE:
            return "gone"
        if clock() >= deadline:
            break
        streak = streak + 1 if sample and any(login_done(t, gql_url) for t in sample) else 0
        if streak >= WATCH_CONFIRM:
            if opened_ago(profile) > limit + 60:     # only a window this tool opened, and not long ago
                return "not-ours"
            return "closed" if close(profile, name) else "stuck"
    return "timeout" if clock() >= deadline else "ended"


def _sample(line):
    """One line of the reader's output -> a sample for watch_login."""
    if line == "GONE":
        return GONE
    return line.split("\t")[1:] if line.startswith("U\t") else None


def _reader_command():
    """The reader's command line: the script goes in with -Command like profile_processes does, never -EncodedCommand, -ExecutionPolicy or -WindowStyle (heuristics for endpoint protection);
    the script has no double quote, so Windows' argument quoting leaves it alone."""
    return [_sys32("WindowsPowerShell", "v1.0", "powershell.exe"), "-NoProfile", "-NonInteractive", "-Command", _PS_READER]


def _read_bars(pids, seconds):
    """Samples for watch_login, read from a PowerShell child running _PS_READER; ends when the child ends (deadline, browser gone, or this process gone)."""
    ps = _reader_command()
    env = dict(os.environ, EINFO_WATCH_PIDS=",".join(map(str, pids)), EINFO_WATCH_SECONDS=str(seconds), EINFO_WATCH_PARENT=str(os.getpid()))
    proc = subprocess.Popen(ps, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env, creationflags=0x08000000)   # CREATE_NO_WINDOW
    try:
        for raw in proc.stdout:
            yield _sample(raw.decode("utf-8", "replace").strip("\r\n"))
    finally:
        proc.kill()
        proc.wait()


def _autoclose_wanted(name):
    """Closing the window by itself: Windows, Chrome or Edge (the dedicated window), running from the sources and not from a PyInstaller binary; EINFO_NO_AUTOCLOSE=1 turns it off."""
    return sys.platform == "win32" and name != "Firefox" and not getattr(sys, "frozen", False) and os.environ.get("EINFO_NO_AUTOCLOSE") != "1"


def _watching(profile):
    """Whether a login watcher is alive for this profile: it keeps its claim file while it runs, and the claim only counts for as long as a watcher can live."""
    try:
        return time.time() - os.path.getmtime(profile.rstrip("/\\") + ".watching") < WATCH_LIMIT
    except OSError:
        return False


def _start_watcher(profile, name, gql_url):
    """Start the detached watcher (the same program again with --watch-login) and return whether it was started. Detached: it must outlive this call, which returns right after
    the window opens, and its standard streams go nowhere so the shell waiting for this process does not wait for it. It asks the host's job object to let it go if the job allows."""
    if not _autoclose_wanted(name):
        return False
    cmd = [sys.executable, "-B", "-X", "utf8", os.path.join(os.path.dirname(os.path.abspath(__file__)), "einfo_submit.py"), "--watch-login", profile, name, gql_url]
    for extra in (0x01000000, 0):    # CREATE_BREAKAWAY_FROM_JOB, then without it if the job refuses
        try:
            subprocess.Popen(cmd, creationflags=0x00000008 | 0x00000200 | extra, **_QUIET)   # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
            return True
        except OSError:
            continue
    return False


def _result_path(profile):
    return profile.rstrip("/\\") + ".autoclose"


def watch_main(profile, name, gql_url):
    """The body of `einfo_submit.py --watch-login <profile> <Chrome|Edge> <GraphQL URL>`: at most one watcher per profile, never longer than WATCH_LIMIT, and its outcome
    goes into a small file beside the profile (one word, no address) for the next cms_login to mention. Only a dedicated profile under the tool's own folder is ever acted on."""
    claim = profile.rstrip("/\\") + ".watching"
    if not _autoclose_wanted(name) or not _claim_launch(claim, grace=WATCH_LIMIT):
        return None
    result = "no-browser"
    try:
        deadline = time.time() + WATCH_START
        pids = []
        while not pids and time.time() < deadline:
            pids = [pid for pid, headless in profile_processes(profile) if not headless]
            if not pids:
                time.sleep(0.5)
        if pids:
            result = watch_login(profile, name, gql_url, _read_bars(pids, WATCH_LIMIT))
    finally:
        try:
            with open(_result_path(profile), "w") as f:
                f.write(result)
            os.remove(claim)
        except OSError:
            pass
    return result


def _gave_up_note(profile):
    """One sentence for the person if the last watcher gave up (and forget it); an empty string otherwise."""
    path = _result_path(profile)
    try:
        with open(path) as f:
            gave_up = f.read().strip() == "timeout"
        os.remove(path)
    except OSError:
        return ""
    return GAVE_UP if gave_up else ""


def open_login_window(gql_url):
    """Open the dedicated browser window on the CMS home page and return without waiting for the login (MCP tools time out). Returns the instructions for the person.
    On Windows, with Chrome or Edge, a detached watcher closes the window by itself once the sign-in is done (#113); elsewhere the window is closed by the next call that needs the login."""
    url = login_url(gql_url)
    name, exe, profile = browser()
    if name == "Firefox":          # the everyday Firefox: just open a tab, never close it and do not record the open time
        if not _claim_launch(os.path.join(os.path.dirname(profile_dir("x")), "firefox-login.launching")):
            return ("登入頁剛在你平常的 Firefox 開過了：請用那個分頁登入，不用再叫一次登入，也不會再多開頁面。")
        subprocess.Popen(_login_args(name, exe, profile, url), **_QUIET)
        return ("已在你平常的 Firefox 開啟環資後台。請用自己的 e-info 帳號登入，看到後台畫面後"
                "回來繼續就好，不用關視窗。登入一次約管一天。")
    gave_up = _gave_up_note(profile)
    if profile_in_use(profile, name):
        return gave_up + ("登入視窗已經開著了：請在那個 %s 視窗用 Google 登入後台，看到後台畫面後回來繼續就好。%s"
                          % (name, DONE_NOTE if _watching(profile) else ASK_NOTE))
    os.makedirs(profile, mode=0o700, exist_ok=True)
    if not _claim_launch(profile.rstrip("/\\") + ".launching"):
        return gave_up + ("登入視窗剛開好（%s）：請在那個視窗用 Google 登入後台，不用再叫一次登入，也不會再多開頁面。%s"
                          % (name, DONE_NOTE if _watching(profile) else ASK_NOTE))
    _name_profile(profile)         # confirmed above that it is not open, so the browser will not overwrite the rename
    subprocess.Popen(_login_args(name, exe, profile, url), **_QUIET)
    with open(_opened_marker(profile), "w") as f:
        f.write(str(time.time()))
    watching = _start_watcher(profile, name, gql_url)     # after the marker: the watcher only acts on a window this tool recorded opening
    # The reply carries no URL: with one, the model would open it itself and colleagues would click the link in the conversation, opening it in an AI app's built-in browser, where a login cannot be read by the tool
    return gave_up + ("已開登入視窗（%s），沒跳到最前面的話看一下工作列（Mac 看 Dock）。請在那個視窗選自己的 e-info 帳號"
                      "登入，看到後台畫面後回來繼續就好。%s"
                      "只在這個視窗登入才算，別點對話裡的連結，也別在 AI 程式內建的瀏覽器登入。"
                      "瀏覽器問要不要同步或匯入資料，選不要。登入一次約管一天。" % (name, DONE_NOTE if watching else ASK_NOTE))


def read_cookie(gql_url, done=False):
    """Returns (cookie value, expiry as epoch seconds); (None, None) if not logged in or expired. The value goes only to the caller; this module neither keeps nor prints it.
    done=True: the person says the login is finished, so a window opened less than JUST_OPENED seconds ago is closed and read too."""
    url = site_url(gql_url)
    name, exe, profile = browser()
    if not profile or not os.path.isdir(profile):
        return None, None
    if name == "Firefox":          # the everyday Firefox can be read while open (copy cookies.sqlite along with -wal), without closing the user's browser
        host = urlsplit(url).hostname
        return _pick(_firefox_cookies(profile, host, urlsplit(url).scheme == "https"), host)
    if profile_in_use(profile, name):
        if not done and opened_ago(profile) < JUST_OPENED:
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
    from tests.test_browser_session import _selftest as run   # spec 022: the selftests live in tests/
    run()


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
