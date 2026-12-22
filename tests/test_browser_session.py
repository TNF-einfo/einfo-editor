"""Selftests of browser_session.py, moved out of it (spec 022). The module is M; names it rebinds at run time are always
read and written as M.<name>, never imported by name."""
import json
import os
import sys
import time

import browser_session as M
from browser_session import (  # noqa: F401
    COOKIE,
    JUST_OPENED,
    NO_ANSWER,
    PROFILE_NAME,
    TEST_GQL,
    _firefox_cookies,
    _from_handlers,
    _from_progid,
    _login_args,
    _name_profile,
    _opened_marker,
    _pick,
    _reader_args,
    _rpc,
    _uses_profile,
    browser,
    close_login_browser,
    firefox_profile,
    login_url,
    open_login_window,
    opened_ago,
    profile_in_use,
    profile_processes,
    site_url,
)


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
    assert login_url(TEST_GQL) == "https://cms-dev.e-info.org.tw/api/auth/google/start"   # #85: straight to the Google sign-in start
    try:
        login_url("https://example.run.app/api/graphql")
        raise AssertionError("該擋沒擋")
    except RuntimeError:
        pass
    # the login window opens that address (Popen and the browser lookup are faked, no real browser); the reply carries no URL
    import subprocess
    import tempfile
    import browser_session as bs
    calls, saved = [], (subprocess.Popen, bs.browser, bs.profile_in_use, bs._name_profile, os.environ.get("EINFO_CHROME_PROFILE"))
    saved_off = os.environ.get("EINFO_NO_AUTOCLOSE")
    os.environ["EINFO_NO_AUTOCLOSE"] = "1"       # these checks are about the launch only; the watcher is covered by _selftest_watch
    try:
        with tempfile.TemporaryDirectory() as base:
            os.environ["EINFO_CHROME_PROFILE"] = os.path.join(base, "profile-x")     # the launch claims are kept beside the profile folder
            subprocess.Popen = lambda args, **kw: calls.append(args)
            bs.browser = lambda: ("Firefox", "exe", "P")
            assert "http" not in open_login_window(TEST_GQL) and calls[-1] == ["exe", login_url(TEST_GQL)], calls
            # #105: a second call within the grace time opens nothing more (Firefox is never "in use", so only the claim stops it)
            n = len(calls)
            assert "不會再多開" in open_login_window(TEST_GQL) and len(calls) == n, calls
            os.remove(os.path.join(base, "firefox-login.launching"))
            prof = os.path.join(base, "p")
            bs.browser, bs.profile_in_use, bs._name_profile = (lambda: ("Chrome", "exe", prof), lambda p, n: False, lambda p: None)
            assert "http" not in open_login_window(TEST_GQL) and calls[-1][-1] == login_url(TEST_GQL), calls
            assert "--user-data-dir=" + prof in calls[-1], calls
            # Chrome and Edge show the profile as in use only ~0.3 s after starting: two more calls in that gap must not launch again
            n = len(calls)
            assert "不會再多開" in open_login_window(TEST_GQL) and "不會再多開" in open_login_window(TEST_GQL) and len(calls) == n, calls
            claim = prof + ".launching"
            assert not bs._claim_launch(claim, os.path.getmtime(claim) + bs.LAUNCH_GRACE - 1)       # still inside the grace time
            assert bs._claim_launch(claim, os.path.getmtime(claim) + bs.LAUNCH_GRACE + 1)           # expired: taken over
            old = time.time() - bs.LAUNCH_GRACE - 5
            os.utime(claim, (old, old))
            assert "http" not in open_login_window(TEST_GQL) and len(calls) == n + 1, calls          # an old claim does not block a later login
    finally:
        subprocess.Popen, bs.browser, bs.profile_in_use, bs._name_profile = saved[:4]
        if saved_off is None:
            os.environ.pop("EINFO_NO_AUTOCLOSE", None)
        else:
            os.environ["EINFO_NO_AUTOCLOSE"] = saved_off
        if saved[4] is None:
            os.environ.pop("EINFO_CHROME_PROFILE", None)
        else:
            os.environ["EINFO_CHROME_PROFILE"] = saved[4]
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
    _selftest_watch()
    print("ok")


def _selftest_watch():
    """#113, the login watcher: the sign-in test on address-bar text, the decision loop with fake samples and a fake clock, one watcher per profile,
    the switch that turns it off, and the texts. No browser is started or closed, no PowerShell runs."""
    import itertools
    import subprocess
    import tempfile
    import browser_session as bs
    gql = TEST_GQL
    # the reader's command line: the script rides on -Command; none of the flags endpoint protection dislikes
    cmd = bs._reader_command()
    assert cmd[-2:] == ["-Command", bs._PS_READER] and cmd[1:3] == ["-NoProfile", "-NonInteractive"], cmd[:4]
    low = [a.lower() for a in cmd]
    assert not any(f in low for f in ("-encodedcommand", "-ec", "-executionpolicy", "-ep", "-windowstyle", "-w")), cmd[:4]
    assert '"' not in bs._PS_READER      # nothing for the argument quoting to escape
    # address-bar text: only the CMS host's own pages outside the sign-in flow count (the sequence seen on the test site is in login_done's docstring)
    for text in ("cms-dev.e-info.org.tw", "cms-dev.e-info.org.tw/", "https://cms-dev.e-info.org.tw/posts/1?a=b#c", "CMS-DEV.e-info.org.tw/admin"):
        assert bs.login_done(text, gql), text
    for text in ("", "chrome://newtab/", "cms-dev.e-info.org.tw/api/auth/google/start", "cms-dev.e-info.org.tw/api/auth/google/callback?code=X",
                 "cms-dev.e-info.org.tw/signin?from=%2F", "accounts.google.com/v3/signin/accountchooser", "accounts.google.com/v3/signin/challenge/pwd",
                 "accounts.google.com.tw/accounts/SetSID", "cms-dev.e-info.org.tw.evil.example/", "evil.example/cms-dev.e-info.org.tw",
                 "accounts.google.com/?continue=https://cms-dev.e-info.org.tw/"):
        assert not bs.login_done(text, gql), text
    assert "SECRET" not in bs._bar("https://cms-dev.e-info.org.tw/api/auth/google/callback?code=SECRET#SECRET") and "https" not in bs._bar("HTTPS://X/y")
    assert bs._sample("GONE") == bs.GONE and bs._sample("N") is None and bs._sample("U\ta/b\tc") == ["a/b", "c"] and bs._sample("garbage") is None

    flow = [None, ["cms-dev.e-info.org.tw/api/auth/google/start"], ["accounts.google.com/v3/signin/accountchooser"], ["accounts.google.com/v3/signin/challenge/pwd"],
            ["accounts.google.com.tw/accounts/SetSID"], ["cms-dev.e-info.org.tw"], ["cms-dev.e-info.org.tw"], ["cms-dev.e-info.org.tw"]]
    with tempfile.TemporaryDirectory() as base:
        prof = os.path.join(base, "einfo-cms-mcp", "chrome-profile")
        os.makedirs(os.path.dirname(prof))
        closed = []

        def run(samples, opened=0, clock=None, close_result=True):
            closed.clear()
            if opened is not None:
                with open(_opened_marker(prof), "w") as f:
                    f.write(str(time.time() - opened))
            elif os.path.exists(_opened_marker(prof)):
                os.remove(_opened_marker(prof))
            return bs.watch_login(prof, "Chrome", gql, iter(samples), close=lambda p, n: closed.append((p, n)) or close_result,
                                  **({"clock": clock} if clock else {}))
        assert run(flow) == "closed" and closed == [(prof, "Chrome")], closed
        n_used = []
        assert run(itertools.chain(flow[:5], (n_used.append(1) or s for s in flow[5:]))) == "closed" and len(n_used) == bs.WATCH_CONFIRM, "確認了兩次就關，不再往後讀"
        assert run(flow[:5] + [["cms-dev.e-info.org.tw"], ["cms-dev.e-info.org.tw/api/auth/google/callback"], ["cms-dev.e-info.org.tw"], ["cms-dev.e-info.org.tw/signin"]]) == "ended" and not closed, "只閃過一次不算"
        assert run([None, None, ["accounts.google.com/v3/signin/accountchooser"]] * 3) == "ended" and not closed
        assert run([["chrome://newtab/", "cms-dev.e-info.org.tw/posts"]] * 2) == "closed", "兩個視窗，只要有一個登入完成"
        assert run(flow[:3] + [bs.GONE]) == "gone" and not closed, "人自己先關了"
        assert run(flow, opened=None) == "not-ours" and not closed, "工具沒記錄開過的視窗不碰"
        assert run(flow, opened=bs.WATCH_LIMIT + 120) == "not-ours" and not closed, "記錄太舊也不碰"
        assert run(flow, close_result=False) == "stuck" and closed == [(prof, "Chrome")]
        ticks = itertools.count(0, 100)              # the fake clock jumps 100 s per look
        assert run(itertools.repeat(["cms-dev.e-info.org.tw/api/auth/google/start"]), clock=lambda: next(ticks)) == "timeout" and not closed, "到期不關"
        # a second watcher on the same profile backs off; the first leaves the outcome beside the profile and removes its claim
        saved = (bs._autoclose_wanted, bs.profile_processes, bs._read_bars, bs.close_login_browser)
        try:
            bs._autoclose_wanted = lambda name: True
            bs.profile_processes = lambda p: [(7, True), (5, False)]
            bs._read_bars = lambda pids, seconds: iter(flow) if pids == [5] else iter(())   # only the window process, not the headless reader
            bs.close_login_browser = lambda p, n: closed.append((p, n)) or True
            claim = prof + ".watching"
            os.makedirs(os.path.dirname(claim), exist_ok=True)
            open(claim, "w").close()
            closed.clear()
            assert bs.watch_main(prof, "Chrome", gql) is None and not closed, "已有監看的就退出"
            assert os.path.exists(claim), "別人的宣告檔不能刪"
            os.remove(claim)
            with open(_opened_marker(prof), "w") as f:
                f.write(str(time.time()))
            assert bs.watch_main(prof, "Chrome", gql) == "closed" and closed == [(prof, "Chrome")]
            assert not os.path.exists(claim) and bs._gave_up_note(prof) == "" and not os.path.exists(prof + ".autoclose"), "成功的不留話，結果檔讀完就刪"
            bs._read_bars = lambda pids, seconds: iter(())
            assert bs.watch_main(prof, "Chrome", gql) == "ended"
            bs.profile_processes = lambda p: []
            start = bs.WATCH_START
            try:
                bs.WATCH_START = 0                   # do not wait for a browser process that is not coming
                assert bs.watch_main(prof, "Chrome", gql) == "no-browser"
            finally:
                bs.WATCH_START = start
            with open(prof + ".autoclose", "w") as f:
                f.write("timeout")
            assert bs._gave_up_note(prof) == bs.GAVE_UP and bs._gave_up_note(prof) == "", "到期沒關的，下一次說一句，說完就忘"
        finally:
            bs._autoclose_wanted, bs.profile_processes, bs._read_bars, bs.close_login_browser = saved
        # the switch and the platform: only Windows, only the dedicated Chrome and Edge windows, never Firefox or a frozen binary
        off = os.environ.get("EINFO_NO_AUTOCLOSE")
        try:
            os.environ.pop("EINFO_NO_AUTOCLOSE", None)
            assert bs._autoclose_wanted("Chrome") == (sys.platform == "win32") and bs._autoclose_wanted("Edge") == (sys.platform == "win32")
            assert not bs._autoclose_wanted("Firefox")
            os.environ["EINFO_NO_AUTOCLOSE"] = "1"
            assert not bs._autoclose_wanted("Chrome") and not bs._autoclose_wanted("Edge")
            assert not bs._start_watcher(prof, "Chrome", gql), "關掉開關就不起監看"
        finally:
            if off is None:
                os.environ.pop("EINFO_NO_AUTOCLOSE", None)
            else:
                os.environ["EINFO_NO_AUTOCLOSE"] = off
        # starting it: detached, the same program with --watch-login, and a refused breakaway falls back to a plain detached start
        popen, wanted = subprocess.Popen, bs._autoclose_wanted
        keep = (bs._start_watcher, bs.browser, bs.profile_in_use, bs._name_profile, os.environ.get("EINFO_CHROME_PROFILE"))
        seen = []
        try:
            bs._autoclose_wanted = lambda name: True
            subprocess.Popen = lambda cmd, **kw: seen.append((cmd, kw["creationflags"]))
            assert bs._start_watcher(prof, "Chrome", gql)
            cmd, flags = seen[-1]
            assert cmd[-4:] == ["--watch-login", prof, "Chrome", gql] and os.path.basename(cmd[-5]) == "einfo_submit.py", cmd
            assert flags & 0x8 and flags & 0x200 and flags & 0x01000000, hex(flags)
            tries = []

            def refuse_breakaway(cmd, **kw):
                tries.append(kw["creationflags"])
                if kw["creationflags"] & 0x01000000:
                    raise OSError("job does not allow breakaway")
            subprocess.Popen = refuse_breakaway
            assert bs._start_watcher(prof, "Chrome", gql) and len(tries) == 2 and not tries[1] & 0x01000000 and tries[1] & 0x8, tries
            subprocess.Popen = lambda cmd, **kw: (_ for _ in ()).throw(OSError("no"))
            assert not bs._start_watcher(prof, "Chrome", gql)
            # the texts follow what is real: the watcher started -> it closes by itself; otherwise the person says so and the next call closes
            bs.browser, bs.profile_in_use, bs._name_profile = (lambda: ("Chrome", "exe", prof), lambda p, n: False, lambda p: None)
            subprocess.Popen = lambda cmd, **kw: seen.append((cmd, 0))
            os.environ["EINFO_CHROME_PROFILE"] = prof
            for ok, want, other in ((True, bs.DONE_NOTE, bs.ASK_NOTE), (False, bs.ASK_NOTE, bs.DONE_NOTE)):
                for f in (prof + ".launching", prof + ".watching"):
                    if os.path.exists(f):
                        os.remove(f)
                bs._start_watcher = lambda *a: ok
                reply = bs.open_login_window(gql)
                assert want in reply and other not in reply and "已開登入視窗" in reply and "http" not in reply, reply
            # a note that says a window closes by itself names which one (#124); the ask-to-come-back note promises no such thing
            assert all("標題有「%s」的那個視窗" % bs.PROFILE_NAME in t for t in (bs.DONE_NOTE, bs.HOW_TO_LOGIN)) and "自己關" not in bs.ASK_NOTE
            with open(prof + ".autoclose", "w") as f:
                f.write("timeout")
            os.remove(prof + ".launching")
            assert bs.open_login_window(gql).startswith(bs.GAVE_UP), "上次到期沒關的，開頭說一句"
        finally:
            subprocess.Popen, bs._autoclose_wanted = popen, wanted
            bs._start_watcher, bs.browser, bs.profile_in_use, bs._name_profile = keep[:4]
            if keep[4] is None:
                os.environ.pop("EINFO_CHROME_PROFILE", None)
            else:
                os.environ["EINFO_CHROME_PROFILE"] = keep[4]
