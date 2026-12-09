"""Selftests of cms.py, moved out of it (spec 022). The module is M; names it rebinds at run time are always
read and written as M.<name>, never imported by name."""
import browser_session
import httpx
import json
import os
import time

import cms as M
from cms import (  # noqa: F401
    GQL,
    NOT_ORDERS,
    SPECS,
    TOOLS,
    VERBATIM,
    auth_headers,
    check_args,
    cms_login,
    gql,
    run_tool,
    tool_list,
)


def _selfcheck():
    """No network: the headers the browser login sends and the --tool tools (a fake httpx and browser) + the tool list for
    the shell and argument validation."""
    secret = "fake-cookie-v4lue"
    sent, reads = [], []
    fake = {"me": {"id": "1"}, "cookie": (secret, time.time() + 3600)}

    class Resp:
        def __init__(self, body):
            self.body = body

        def json(self):
            return self.body

    def post(url, json=None, headers=None, **kw):
        sent.append(headers)
        q = json["query"]
        assert "password" not in q.lower(), "不准再送帳密登入"
        return Resp({"data": {"authenticatedItem": fake["me"]} if "authenticatedItem" in q else {"ok": 1, "posts": ["p"]}})

    def read(url):
        reads.append(url)
        return fake["cookie"]

    def fails(want):
        M._token = None
        try:
            gql("{ ok }")
        except RuntimeError as e:
            assert want in str(e) and secret not in str(e) and M._token is None, str(e)
            return
        raise AssertionError("該報錯沒報錯：" + want)

    opened, in_use = [], [False]
    saved = (httpx.post, browser_session.read_cookie, browser_session.open_login_window, browser_session.browser,
             browser_session.profile_in_use, os.environ.get("CMS_PASSWORD"))
    httpx.post, browser_session.read_cookie = post, read
    browser_session.open_login_window = lambda url: opened.append(url) or "已開"
    browser_session.browser = lambda: ("Chrome", "exe", "P")
    browser_session.profile_in_use = lambda profile, name="Chrome": in_use[0]
    try:
        assert set(TOOLS) == set(SPECS) == {"cms_login", "list_posts", "get_post", "submit_gdoc", "get_ga4_report",
                                            "get_search_console_report"}, \
            "--tool 的白名單不能悄悄變多"
        listed = tool_list()                   # the tool list the shell reads: one line of JSON, all four with a description and an object-typed Schema
        assert [t["name"] for t in listed] == list(TOOLS) and all(
            t["description"] and t["inputSchema"]["type"] == "object" and isinstance(t["needs_gdoc_token"], bool)
            for t in listed), listed
        assert [t["name"] for t in listed if t["needs_gdoc_token"]] == ["submit_gdoc", "get_ga4_report", "get_search_console_report"]
        # Annotations: only the two draft viewers are read-only; none of them destroys an existing manuscript
        assert [t["name"] for t in listed if t["annotations"].get("readOnlyHint")] == ["list_posts", "get_post", "get_ga4_report",
                                                                                       "get_search_console_report"]
        assert {t["name"]: len(t["google_scopes"]) for t in listed} == {"cms_login": 0, "list_posts": 0, "get_post": 0,
                                                                       "submit_gdoc": 2, "get_ga4_report": 2,
                                                                       "get_search_console_report": 1}
        assert not any(t["annotations"].get("destructiveHint", True) and not t["annotations"].get("readOnlyHint") for t in listed)
        assert "\n" not in json.dumps(listed, ensure_ascii=False)
        # every tool that returns text written by others says it is not orders; only the login tool returns none
        assert [t["name"] for t in listed if NOT_ORDERS not in t["description"]] == ["cms_login"]
        # Argument validation: extras are dropped, missing or null ones get defaults, and only wrong types, out-of-range values and missing required arguments block
        assert check_args("list_posts", {"n": 5.0, "舊版的參數": 1}) == {"state": "draft", "n": 5}
        assert check_args("submit_gdoc", {"url": "u", "dry_run": None}) == {"url": "u", "dry_run": False, "doc_images": False}
        assert check_args("submit_gdoc", {"url": "u", "doc_images": True}) == {"url": "u", "dry_run": False, "doc_images": True}
        assert SPECS["submit_gdoc"]["inputSchema"]["properties"]["doc_images"]["default"] is False
        assert "doc_images" in SPECS["submit_gdoc"]["description"] and "照文件裡的圖上" in SPECS["submit_gdoc"]["description"]
        import submit_gdoc as pipeline, ga_report
        given, saved_submit = [], pipeline.submit
        pipeline.submit = lambda url, dry_run=False, doc_images=False: given.append((url, dry_run, doc_images)) or {}
        try:
            run_tool("submit_gdoc", '{"url": "u", "doc_images": true}')
            run_tool("submit_gdoc", '{"url": "u"}')
        finally:
            pipeline.submit = saved_submit
        assert given == [("u", False, True), ("u", False, False)], given
        # The two report tools: the host gives the text verbatim before any summary, so the description says so and the text ends with the line
        saved_ga = ga_report.ga4_tool, ga_report.sc_tool
        ga_report.ga4_tool, ga_report.sc_tool = (lambda *a: "GA 原文"), (lambda *a: "SC 原文")
        try:
            assert run_tool("get_ga4_report", "{}") == "GA 原文\n\n" + VERBATIM
            assert run_tool("get_search_console_report", "{}") == "SC 原文\n\n" + VERBATIM
        finally:
            ga_report.ga4_tool, ga_report.sc_tool = saved_ga
        assert VERBATIM == "（以上是工具原文，請原樣轉給使用者再摘要）"
        for name in ("get_ga4_report", "get_search_console_report"):
            assert "原樣放進程式碼區塊" in SPECS[name]["description"] and "再接你的摘要" in SPECS[name]["description"], name
        assert check_args("cms_login", {"多的": 1}) == {"done": False}
        for name, args, want in (("list_posts", {"n": 0}, "超出範圍"), ("list_posts", {"n": True}, "型別"),
                                 ("list_posts", {"n": 2.5}, "型別"), ("list_posts", {"state": 1}, "型別"),
                                 ("get_post", {}, "必填"), ("get_post", {"id": 7}, "型別"),
                                 ("submit_gdoc", {"url": "u", "dry_run": "yes"}, "型別"),
                                 ("delete_post", {}, "沒有這支工具"), ("list_posts", [1], "JSON 物件")):
            try:
                check_args(name, args)
                raise AssertionError("該擋沒擋：%s %r" % (name, args))
            except RuntimeError as e:
                assert want in str(e), (name, args, str(e))
        os.environ["CMS_PASSWORD"], M._token = "pw", None   # a password left in the environment changes nothing: Cookie only
        gql("{ ok }")
        gql("{ ok }")
        want = {"Cookie": "keystonejs-session=" + secret}
        assert sent[-1] == want and len(reads) == 1, len(reads)
        assert auth_headers() == want            # the multipart image upload uses this too
        assert TOOLS["list_posts"]() == ["p"] and sent[-1] == want
        assert run_tool("list_posts", '{"n": 3, "舊版的參數": 1}') == ["p"] and sent[-1] == want   # the --tool entry
        for name, raw, want in (("list_posts", "{", "不是 JSON"), ("delete_post", "{}", "沒有這支工具"), ("", "{}", "沒有這支工具")):
            try:
                run_tool(name, raw)
                raise AssertionError("該擋沒擋：%r %r" % (name, raw))
            except RuntimeError as e:
                assert want in str(e), str(e)
        M._expires = time.time() + 30            # near expiry: reread the profile
        gql("{ ok }")
        assert len(reads) == 2, reads
        fake["cookie"] = (None, None)          # not logged in or expired
        fails("還沒登入")
        fake["cookie"], fake["me"] = (secret, time.time() + 3600), None
        fails("不認得")                          # a cookie the CMS does not recognize: block it instead of returning an empty list
        M._token = "舊的"
        assert cms_login() == "已開" and opened == [GQL] and M._token is None   # after a fresh login the next call rereads
        # Still logged in returns the name and opens no window; only without a cookie does it open; while the login window is open the cookie is not read (reading would close a window the person is halfway through logging into)
        fake["me"] = {"id": "1", "name": "小編"}
        n = len(reads)
        assert cms_login().startswith("已經登入環資後台（小編）") and opened == [GQL] and len(reads) == n + 1
        fake["cookie"] = (None, None)
        assert cms_login() == "已開" and opened == [GQL, GQL]
        in_use[0], n = True, len(reads)
        assert cms_login() == "已開" and opened == [GQL, GQL, GQL] and len(reads) == n, "視窗開著時不該讀 cookie"
        # The person says the login is done: the window is closed and the login read (the fake read stands for close-and-read)
        fake["cookie"], fake["me"] = (secret, time.time() + 3600), {"id": "1", "name": "小編"}
        assert cms_login(done=True).startswith("已經登入環資後台（小編）") and len(reads) == n + 1 and opened == [GQL, GQL, GQL]
        fake["cookie"] = (None, None)                # said done but not logged in: open the window again (here still open: the same reply)
        assert cms_login(done=True) == "已開" and len(reads) == n + 2
        assert check_args("cms_login", {"done": True}) == {"done": True} and check_args("cms_login", {}) == {"done": False}
    finally:
        (httpx.post, browser_session.read_cookie, browser_session.open_login_window, browser_session.browser,
         browser_session.profile_in_use, pw) = saved
        if pw is None:
            os.environ.pop("CMS_PASSWORD", None)
        else:
            os.environ["CMS_PASSWORD"] = pw
        M._token, M._expires = None, 0
    print("ok")
