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
