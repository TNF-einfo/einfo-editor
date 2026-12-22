"""Selftests of einfo_submit.py, moved out of it (spec 022). The module is M; names it rebinds at run time are always
read and written as M.<name>, never imported by name."""
from collections import Counter
import datetime
import json
import os
import re
import sys
import time
import zipfile

import einfo_submit as M
from einfo_submit import (  # noqa: F401
    CREDIT,
    MAX_BYTES,
    RELATED_BUDGET,
    RELATED_TIMEOUT,
    TAG_BUDGET,
    VERSION,
    W,
    _attached_fields,
    _dupe_lines,
    check_duplicates,
    _heading_levels,
    _orphan_captions,
    _pair_images,
    _part_lines,
    _resume_hint,
    _upload_retry,
    _user_dirs,
    attach_byline,
    attach_related,
    attach_tags,
    build_content,
    image_type,
    is_dev_endpoint,
    parse_docx,
    rank_related,
    resolve_path,
    resolve_photos,
    shrink,
    submit,
    upload_workers,
)


def _selfcheck_tags():
    """spec 018: only existing tags, at most 5, featured first, new ones dropped, tags.connect only, failures never raise."""
    import cms

    def ex(i, featured=False):
        return {"kind": "featured-existing" if featured else "existing", "suggestedName": "t%d" % i,
                "existingTag": {"id": str(i), "name": "t%d" % i, "isFeatured": featured}}
    cands = [ex(1), ex(2), ex(3, True), ex(4), ex(5), ex(6), ex(1),
             {"kind": "new", "suggestedName": "新詞"}, {"kind": "existing", "suggestedName": "沒有 id"}]

    def make(fail=()):
        sent = []

        def q(query, v=None):
            sent.append((query, v))
            name = next(k for k in ("suggestPostTagsWithAi", "tagsCount", "tags(", "updatePost") if k in query)
            if name in fail:
                raise RuntimeError([{"message": name + " 壞了"}])
            if name == "suggestPostTagsWithAi":
                return {"suggestPostTagsWithAi": {"candidates": cands}}
            if name == "tagsCount":
                return {"tagsCount": 3}
            if name == "tags(":
                return {"tags": [{"id": "7", "name": "合作 社", "isFeatured": False}, {"id": "8", "name": "農業", "isFeatured": True},
                                 {"id": "9", "name": "海", "isFeatured": False}]}
            return {"updatePost": {"tags": [{"id": c["id"], "name": "n" + c["id"]} for c in v["c"]]}}
        return q, sent

    def connects(sent):
        return [s for s in sent if "updatePost" in s[0]]
    M.CALL_START = time.monotonic()
    q, sent = make()
    r = attach_tags(q, "42", "文字", cms)
    up = connects(sent)
    assert len(up) == 1 and up[0][1]["id"] == "42" and [c["id"] for c in up[0][1]["c"]] == ["3", "1", "2", "4", "5"], up
    assert "connect" in up[0][0] and "create" not in up[0][0], up[0][0]
    assert r == {"attached": ["n3", "n1", "n2", "n4", "n5"], "dropped_new": ["新詞"], "source": "後台 AI 建議", "note": None}, r
    q, sent = make(fail=("suggestPostTagsWithAi",))      # AI suggestion fails: name matching, no AI, one-letter names ignored
    r = attach_tags(q, "42", "農業合作社的農業，臺灣海", cms)
    assert [c["id"] for c in connects(sent)[0][1]["c"]] == ["8", "7"] and r["source"].startswith("名稱比對"), (r, sent)
    assert "suggestPostTagsWithAi 壞了" in r["note"], r
    q, sent = make(fail=("updatePost",))                 # attaching fails: reported, the draft stands
    r = attach_tags(q, "42", "x", cms)
    assert r["attached"] == [] and "掛標籤失敗" in r["note"], r
    M.CALL_START = time.monotonic() - TAG_BUDGET - 1       # over the time budget: nothing is sent
    q, sent = make()
    r = attach_tags(q, "42", "x", cms)
    assert sent == [] and "沒掛標籤" in r["note"], r
    M.CALL_START = time.monotonic()
    print("tags selfcheck ok")


def _selfcheck_byline():
    """spec 019: connect only, one query for every author, each connected to its own field; an author the CMS has zero or several
    times is skipped and goes on the editor's list; failures never raise, a dry run sends nothing."""
    import cms
    plan = {"section": "時事新聞", "categories": ["台灣新聞"], "people": [("reporters", "小明")], "notes": []}

    def make(authors=(("5", "王小明"),), fail=()):
        sent = []

        def q(query, v=None):
            sent.append((query, v))
            name = next(k for k in ("sections(", "categories(", "authors(", "updatePost") if k in query)
            if name in fail:
                raise RuntimeError([{"message": name + " 壞了"}])
            if name == "updatePost":
                return {"updatePost": {"id": v["id"]}}
            if name == "authors(":                        # what the CMS answers: the OR of endsWith filters, one page of 50
                ends = tuple(w["name"]["endsWith"] for w in v["w"].get("OR", [v["w"]]))
                return {"authors": [{"id": i, "name": n} for i, n in authors if n.endswith(ends)][:50]}
            key = name[:-1]
            return {key: [{"id": i, "name": n} for i, n in {"sections": [("1", "時事新聞")], "categories": [("2", "台灣新聞")]}[key]]}
        return q, sent
    q, sent = make()
    r = attach_byline(q, "42", plan, cms)
    up = [s for s in sent if "updatePost" in s[0]]
    assert len(up) == 1 and up[0][1] == {"id": "42", "d": {"section": {"connect": {"id": "1"}}, "categories": {"connect": [{"id": "2"}]},
                                                           "reporters": {"connect": [{"id": "5"}]}}}, up
    assert not any(w in s[0] for s in sent for w in ("create", "set:", "disconnect")), sent
    assert r == {"attached": ["大分類：時事新聞", "中分類：台灣新聞", "記者：王小明"], "skipped": []}, r
    for authors, want in (((), "找不到名字以「小明」結尾的作者"), ((("5", "王小明"), ("6", "李小明")), "名字以「小明」結尾的作者有 2 位，沒有接")):
        q, sent = make(authors)
        r = attach_byline(q, "42", plan, cms)
        d = [s for s in sent if "updatePost" in s[0]][0][1]["d"]
        assert "reporters" not in d and "section" in d and r["skipped"] == [want], (r, d)
        assert r["attached"] == ["大分類：時事新聞", "中分類：台灣新聞"], r
        assert r["todo"] == ["作者沒掛上（後台找不到或同名不只一位），請到後台確認：記者 小明"], r
    # several people from a body byline: one authors query, each to its field; one person may sit in two fields
    people = [("translators", "王小明"), ("reviewers", "林小芬"), ("translators", "林小芬"), ("sources", "Mongabay"), ("writers", "無此人")]
    q, sent = make((("5", "王小明"), ("7", "林小芬"), ("8", "Mongabay"), ("9", "陳大明")))
    r = attach_byline(q, "42", dict(plan, people=people, notes=["「整理：某某」後台沒有對應的作者欄位，沒有掛"]), cms)
    assert sum("authors(" in s[0] for s in sent) == 1 and not any("endsWith: $n" in s[0] for s in sent), sent
    d = [s for s in sent if "updatePost" in s[0]][0][1]["d"]
    assert (d["translators"], d["reviewers"], d["sources"]) == ({"connect": [{"id": "5"}, {"id": "7"}]}, {"connect": [{"id": "7"}]},
                                                               {"connect": [{"id": "8"}]}) and "writers" not in d, d
    assert r == {"attached": ["大分類：時事新聞", "中分類：台灣新聞", "編譯：王小明", "審校：林小芬", "編譯：林小芬", "稿源：Mongabay"],
                 "skipped": ["「整理：某某」後台沒有對應的作者欄位，沒有掛", "找不到名字以「無此人」結尾的作者"],
                 "todo": ["作者沒掛上（後台找不到或同名不只一位），請到後台確認：文 無此人"]}, r
    # a full page of 50 may have cut a namesake off: then each name is asked on its own
    many = [(str(100 + k), "甲乙丙丁戊己庚辛壬癸"[k % 10] + "子丑寅卯辰"[k // 10] + "阿林") for k in range(50)]
    q, sent = make(many + [("5", "王小明")])
    r = attach_byline(q, "42", dict(plan, people=[("reporters", "王小明"), ("writers", "阿林")]), cms)
    assert sum("authors(" in s[0] for s in sent) == 3, sent
    assert "記者：王小明" in r["attached"] and "名字以「阿林」結尾的作者有 50 位，沒有接" in r["skipped"], r
    q, sent = make(fail=("updatePost",))
    r = attach_byline(q, "42", plan, cms)
    assert r["attached"] == [] and "掛分類與作者失敗：updatePost 壞了" in r["skipped"], r
    q, sent = make(fail=("sections(",))
    assert attach_byline(q, "42", plan, cms)["skipped"] == ["掛分類與作者失敗：sections( 壞了"]
    q, sent = make()
    r = attach_byline(q, "42", dict(plan, people=[("reporters", "小明"), ("reviewers", "大華")]), cms, dry_run=True)
    assert sent == [] and r == {"planned": ["大分類：時事新聞", "中分類：台灣新聞", "記者：名字以「小明」結尾的作者", "審校：名字以「大華」結尾的作者",
                                            "正式上稿時才對到後台"]}, r
    q, sent = make()                                      # no byline planned: nothing asked about authors
    attach_byline(q, "42", dict(plan, people=[]), cms)
    assert not any("authors(" in s[0] for s in sent), sent
    print("byline selfcheck ok")


def _selfcheck_related():
    """spec 020: relatedPosts.connect only, on the new draft, at most 3, rare tags first, common tags and old posts left out,
    failures never raise, no tags means no network."""
    import cms
    page = ('<html><script id="__NEXT_DATA__" type="application/json" nonce="n">{"props": {"pageProps": {"totalPages": %d, "posts": %s}}}'
            '</script></html>')
    n, posts = cms.parse_tag_page(page % (1, json.dumps([{"id": "post-12", "title": "甲‮乙​", "date": "2026年11月29日", "tags": ["稀有"]},
                                                         {"id": "post-x", "title": "壞"}, {"id": "13", "tags": [{"name": "稀有"}]}])))
    assert n == 2 and [p["id"] for p in posts] == ["12", "13"] and posts[0]["title"] == "甲乙" and posts[1]["tags"] == ["稀有"], (n, posts)
    assert cms.parse_tag_page(page % (40, json.dumps([{"id": "1"}] * 12)))[0] == 480
    assert cms.SITES.get(cms.httpx.URL("https://cms-dev.e-info.org.tw/api/graphql").host) == "https://dev.e-info.org.tw"

    def post(i, tags, days=30):
        d = datetime.date.today() - datetime.timedelta(days=days)
        return {"id": str(i), "title": "t%d" % i, "date": "%d年%d月%d日" % (d.year, d.month, d.day), "tags": tags}
    # 系列 10.1, 中 4.8, 次 4.1 points; 大 is under the floor; 6 is six years old; 42 is the draft itself
    pages = {"系列": (5, [post(1, ["系列", "大"], 20), post(2, ["系列"], 10), post(42, ["系列"]), post(6, ["系列"], 6 * 366)]),
             "中": (1000, [post(3, ["中", "次"]), post(4, ["中"])]),
             "次": (2000, [post(3, ["中", "次"])]),
             "大": (25000, [post(5, ["大"]), post(1, ["系列", "大"], 20)])}
    got = rank_related(["系列", "中", "次", "大"], pages, "42")
    assert [(p["id"], s) for p, s in got] == [("2", ["系列"]), ("1", ["系列"]), ("3", ["中", "次"])], got

    def make(fail=()):
        sent = []

        def q(query, v=None):
            sent.append((query, v))
            if "updatePost" in fail:
                raise RuntimeError([{"message": "updatePost 壞了"}])
            return {"updatePost": {"id": v["id"]}}
        return q, sent

    def fake_page(t, timeout=None):
        assert timeout == RELATED_TIMEOUT, timeout
        if t == "壞":
            raise RuntimeError("連不上")
        return pages[t]
    real, cms.tag_page = cms.tag_page, fake_page
    try:
        M.CALL_START = time.monotonic()
        q, sent = make()
        r = attach_related(q, "42", ["系列", "中", "次", "大", "壞"], cms)
        assert len(sent) == 1 and sent[0][1] == {"id": "42", "c": [{"id": "2"}, {"id": "1"}, {"id": "3"}]}, sent
        assert "relatedPosts: { connect" in sent[0][0] and not any(w in sent[0][0] for w in ("create", "set:", "disconnect")), sent
        assert r["attached"][0] == "t2（2）：共用標籤 系列" and "標籤「壞」的前台頁讀不到" in r["note"], r
        q, sent = make(fail=("updatePost",))
        r = attach_related(q, "42", ["系列"], cms)
        assert r["attached"] == [] and len(r["suggested"]) == 2 and "接相關文章失敗" in r["note"], r
        q, sent = make()
        assert attach_related(q, "42", ["大", "中"], cms) == {"attached": [], "note": "沒有共用夠少見標籤的已刊文章，沒有接"} and not sent
        M.CALL_START = time.monotonic() - TAG_BUDGET - 1        # past the tags' budget, still inside this one
        assert attach_related(q, "42", ["系列"], cms)["attached"] and len(sent) == 1, sent
        q, sent = make()
        cms.tag_page = None                                   # no tags, or over the time budget: nothing fetched, nothing sent
        assert attach_related(q, "42", [], cms)["note"] == "沒掛上標籤，沒有找相關文章" and not sent
        M.CALL_START = time.monotonic() - RELATED_BUDGET - 1
        assert "沒找相關文章" in attach_related(q, "42", ["系列"], cms)["note"] and not sent
    finally:
        cms.tag_page, M.CALL_START = real, time.monotonic()
    rep = {"tags": {"attached": ["甲", "乙"]}, "byline": {"attached": ["大分類：時事新聞", "記者：某某"], "skipped": []},
           "related": {"attached": [], "note": "上稿已花 50 秒"}}
    assert _attached_fields(rep) == {"標籤", "分類", "記者"}, _attached_fields(rep)
    assert _attached_fields({"byline": {"attached": ["中分類：台灣新聞"]}, "tags": {"attached": []}}) == {"分類"}
    assert _attached_fields({"byline": {"attached": ["特約記者：某某"]}}) == {"記者"} and _attached_fields({}) == set()
    assert _attached_fields({"byline": {"attached": ["大分類：時事新聞", "稿源：Mongabay"]}}) == {"分類"}      # an outlet is not the author
    assert _part_lines(rep) == ["標籤：甲、乙", "大分類：時事新聞", "記者：某某", "相關文章：上稿已花 50 秒"], _part_lines(rep)
    print("related selfcheck ok")


def _selfcheck():
    """Golden test: the parsed structure of the template docx stays fixed (no network). A regression makes it fail."""
    assert re.fullmatch(r"\d+\.\d+\.\d+", VERSION), "版本號格式不對，殼會整份丟掉：" + VERSION
    here = os.path.dirname(os.path.abspath(M.__file__))
    tpl = os.path.join(here, "templates", "交稿模板.docx")
    if not os.path.exists(tpl):                  # the Windows zip holds it under an ASCII name (freeze/build_win_py.py ZIP_TEMPLATE)
        tpl = os.path.join(here, "templates", "submission-template.docx")
    p = parse_docx(tpl)
    assert p["title"] and p["title"].startswith("主標寫在這一行"), p["title"]
    assert set(p["meta"]) == {"記者", "攝影", "分類", "標籤", "前言"}, p["meta"]
    assert len(p["pairs"]) == 2, p["pairs"]
    assert all(any(c in x["caption"] for c in CREDIT) for x in p["pairs"]), "模板圖說要有出處範例"
    got = dict(Counter(b["type"] for b in build_content(p["items"], {})["blocks"]))
    assert got == {"unstyled": 6, "header-three": 3, "unordered-list-item": 3}, got
    # Image bytes never enter the report or any context
    dry = submit(tpl, dry_run=True)
    assert "base64" not in json.dumps(dry, ensure_ascii=False)
    assert list(dry["timings"]) == ["讀文件"], dry["timings"]       # the .docx path times its read too; a dry run ran nothing else
    # Rule from real manuscripts: pair only when marker count equals image count
    assert _pair_images([("p", "【圖片】a"), ("p", "【圖說】攝影：x")], [])[0]["media"] is None
    # Heading level: when the styleId is not Heading2 it must be recognized by style name;
    # the character style Heading2Char must not be mistaken for a heading
    import io
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("word/styles.xml",
                    '<?xml version="1.0"?><w:styles xmlns:w="%s">'
                    '<w:style w:styleId="afb"><w:name w:val="標題 2"/></w:style>'
                    '<w:style w:styleId="Heading3"><w:name w:val="heading 3"/></w:style>'
                    '<w:style w:styleId="Heading2Char"><w:name w:val="Heading 2 Char"/></w:style>'
                    '</w:styles>' % W.strip("{}"))
    assert _heading_levels(zipfile.ZipFile(buf)) == {"afb": "2", "Heading3": "3"}, "標題樣式判定壞了"
    assert p["styles_seen"] and "Heading2" in p["styles_seen"], p["styles_seen"]
    # User folders must resolve to real paths: after a OneDrive move, a hard-coded ~/Desktop is an empty old folder.
    # Check once against the registry, so the winreg part cannot fail silently unnoticed.
    dirs = _user_dirs()
    assert dirs and all(os.path.isabs(d) for d in dirs), dirs
    if sys.platform == "win32":
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Explorer\Shell Folders") as k:
            real = winreg.QueryValueEx(k, "Desktop")[0]
        assert real in dirs, ("註冊表的桌面路徑沒被收進來", real, dirs)
    # File location: a bare file name must be found; several matches or none must be reported rather than picked arbitrarily
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        for name in ("202609_某某交稿區.docx", "202608_某某交稿區.docx", "別人的稿.docx", "~$暫存.docx"):
            open(os.path.join(d, name), "w").close()
        assert resolve_path("別人的稿", [d]) == os.path.join(d, "別人的稿.docx")
        assert resolve_path("202609_某某交稿區.docx", [d]).endswith("202609_某某交稿區.docx")
        for bad, want in (("某某", "不猜"), ("不存在的稿", "找不到")):
            try:
                resolve_path(bad, [d])
                raise AssertionError("該擋沒擋：" + bad)
            except RuntimeError as e:
                assert want in str(e), (bad, str(e))
                assert "~$暫存" not in str(e), "Word 暫存檔不該列進候選"
    # Production guard: dev/test/localhost count as dev, the rest as production (a wrong call would add or omit the [TEST] prefix wrongly)
    assert is_dev_endpoint("https://cms-dev.e-info.org.tw/api/graphql")
    assert not is_dev_endpoint("https://cms.e-info.org.tw/api/graphql")
    # Similar-image report: three states, matched / none found / not computed yet (pure strings, no network)
    lines = _dupe_lines([{"photo_id": "1", "name": "a", "phash": "h", "status": "success",
                          "duplicates": ["9", "8"]},
                         {"photo_id": "2", "name": "b", "phash": None, "status": "pending",
                          "duplicates": []},
                         {"photo_id": "3", "name": "c", "phash": "h3", "status": "success",
                          "duplicates": []}])
    assert lines[0].startswith("⚠️") and "Photo 9、8" in lines[0], lines
    assert "尚未算完" in lines[1] and "查無相似圖" in lines[2], lines
    assert lines[3].endswith("--dupes 2"), lines
    assert _dupe_lines([]) == []
    calls = []
    fake_gql = lambda q, v: calls.append(v) or {"photos": [
        {"id": "1", "name": "a", "phash": "", "imageVectorStatus": "", "possibleDuplicates": []},
        {"id": "2", "name": "b", "phash": "h", "imageVectorStatus": "success", "possibleDuplicates": []},
        {"id": "3", "name": "c", "phash": "h", "imageVectorStatus": "success", "possibleDuplicates": [{"id": "9"}, {"id": "8"}]},
        {"id": "4", "name": "d", "phash": "", "imageVectorStatus": "error", "possibleDuplicates": []}]}
    notes = [r["note"] for r in check_duplicates(fake_gql, [1, 2, 3, 4])]
    assert calls == [{"w": {"id": {"in": ["1", "2", "3", "4"]}}}] and check_duplicates(fake_gql, []) == [], calls
    assert "還在算" in notes[0] and notes[1] == "站方比對過，沒有相似圖" and "2 張疑似重複（Photo 9、8）" in notes[2], notes
    assert "狀態是 error" in notes[3] and "還在算" not in notes[3], notes
    # An image that failed to upload: the caption stays in the placeholder text and does not vanish from the draft; the caption item does not become a separate paragraph
    ph = build_content([("p", "【圖片】a"), ("p", "【圖說】甲。攝影：乙"), ("p", "正文")], {})["blocks"]
    assert [b["text"] for b in ph] == ["[圖片待處理] 【圖片】a｜圖說：甲。攝影：乙", "正文"], ph
    assert not _orphan_captions({"blocks": ph})
    # An image at the start, two images in a row and an image at the end each get an empty paragraph next to them; an image between text does not
    pic = {"id": "1"}
    adj = build_content([("p", "【圖片】a"), ("p", "【圖片】b"), ("p", "正文"), ("p", "【圖片】c")],
                        {0: (pic, ""), 1: (pic, ""), 3: (pic, "")})["blocks"]
    types = [b["type"] for b in adj]
    assert types == ["unstyled", "atomic", "unstyled", "atomic", "unstyled", "atomic", "unstyled"], types
    assert [b["text"] for b in adj if b["type"] == "unstyled"] == ["", "", "正文", ""], adj
    assert len({b["key"] for b in adj}) == len(adj), adj
    mid = [b["type"] for b in build_content([("p", "前"), ("p", "【圖片】a"), ("p", "後")], {1: (pic, "")})["blocks"]]
    assert mid == ["unstyled", "atomic", "unstyled"], mid
    # The editor's Image Caption box reads captionRichText: one block per caption line, joined by "\n" it equals desc; no caption, no block
    em = build_content([("p", "【圖片】a"), ("p", "【圖片】b")], {0: (pic, "甲。\v攝影：乙"), 1: (pic, "")})["entityMap"]
    cap = em["0"]["data"]["captionRichText"]
    assert [b["text"] for b in cap["blocks"]] == ["甲。", "攝影：乙"] and em["0"]["data"]["desc"] == "甲。\n攝影：乙", em["0"]
    assert all(b["type"] == "unstyled" and b["entityRanges"] == [] for b in cap["blocks"]) and cap["entityMap"] == {}
    assert len({b["key"] for b in cap["blocks"]}) == 2 and em["1"]["data"]["captionRichText"] == {"blocks": [], "entityMap": {}}
    # #107: the image link is the editor's image hyperlink (entity data url) and is also set on the source name in the caption; desc stays plain text
    em = build_content([("p", "【圖片】a"), ("p", "【圖片】b"), ("p", "【圖片】c")],
                       {0: (pic, "說明。\v圖片來源：某某臉書。", "https://example.com/s"), 1: (pic, "說明。", "https://example.com/t"),
                        2: (pic, "來源：https://example.com/u", "https://example.com/v")})["entityMap"]
    d0, d1, d2 = (em[k]["data"] for k in "012")
    c0 = d0["captionRichText"]
    assert d0["url"] == "https://example.com/s" and d0["desc"] == "說明。\n圖片來源：某某臉書。", d0
    assert [b["entityRanges"] for b in c0["blocks"]] == [[], [{"key": 0, "offset": 5, "length": 4}]], c0
    assert c0["blocks"][1]["text"][5:9] == "某某臉書" and c0["entityMap"] == {"0": {"type": "LINK", "mutability": "MUTABLE", "data": {"url": "https://example.com/s"}}}
    assert d1["url"] == "https://example.com/t" and d1["captionRichText"]["entityMap"] == {}, d1
    assert d2["url"] == "https://example.com/v" and d2["captionRichText"]["entityMap"] == {}, d2      # a source that is itself an address: not guessed
    assert "url" not in build_content([("p", "【圖片】a")], {0: (pic, "甲")})["entityMap"]["0"]["data"]       # no link: the entity is as before
    assert [M.source_span(x) for x in ("資料來源：甲乙。", "來源:甲", "圖片來源：", "沒有")] == [(5, 2), (3, 1), None, None]
    # A caption with no image before it stays in the body as written and is reported
    orphan = build_content([("p", "正文"), ("p", "【圖說】孤兒。攝影：丙")], {})
    assert [b["text"] for b in orphan["blocks"]] == ["正文", "【圖說】孤兒。攝影：丙"], orphan
    assert _orphan_captions(orphan) == ["1 則「【圖說】」對不到圖，照原文留在正文，請核對"], _orphan_captions(orphan)
    # Images over 2 MB are compressed first: a noise image barely compresses, forcing it to the downscaling step; a transparent PNG stays PNG; small files are untouched
    from PIL import Image
    for mode, side, want in (("RGB", 1600, ".jpg"), ("RGBA", 900, ".png")):
        raw = io.BytesIO()
        Image.frombytes(mode, (side, side), os.urandom(side * side * len(mode))).save(raw, "PNG")
        assert len(raw.getvalue()) > MAX_BYTES, (mode, len(raw.getvalue()))
        small, ext = shrink(raw.getvalue())
        assert ext == want and len(small) <= MAX_BYTES, (mode, ext, len(small))
    assert shrink(b"x" * 10) == (b"x" * 10, None)
    # It must stay close to the limit and not be compressed too small. A photo-like gradient plus noise, with the original PNG over 2 MB; after compression it must be above 1.6 MB
    side = 2400
    grad = Image.linear_gradient("L").resize((side, side)).convert("RGB")
    noise = Image.frombytes("RGB", (side, side), os.urandom(side * side * 3))
    photo = Image.blend(grad, noise, 0.12)
    raw = io.BytesIO()
    photo.save(raw, "PNG")
    small, ext = shrink(raw.getvalue())
    assert ext == ".jpg" and 1_600_000 <= len(small) <= MAX_BYTES, (len(raw.getvalue()), len(small))
    # Only what Pillow reads as JPEG, PNG, GIF or WebP is uploaded, named and typed by that format; SVG, HTML, BMP, a renamed or empty file are refused
    for fmt, want in (("JPEG", ".jpg"), ("MPO", ".jpg"), ("PNG", ".png"), ("GIF", ".gif"), ("WEBP", ".webp"), ("BMP", None)):
        raw = io.BytesIO()
        Image.new("RGB", (4, 4)).save(raw, fmt, **({"save_all": True, "append_images": [Image.new("RGB", (2, 2))]} if fmt == "MPO" else {}))
        assert (image_type(raw.getvalue()) or (None,))[0] == want, (fmt, image_type(raw.getvalue()))
    for bad in (b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>', b"<html><script>x</script></html>", b"x", b""):
        assert image_type(bad) is None, bad
    _selfcheck_resume()
    _selfcheck_parallel()
    _selfcheck_same_photo()
    _selfcheck_same_picture()
    print("ok")


def _selfcheck_parallel():
    """Parallel upload (no network; fake lookup and upload, with Barrier and Event so parallelism is proven, not timed): the result matches one at a time,
    the shared headers are used, a repeated name is never sent from two threads, a failure, a login failure or an interrupt stops what has not started,
    EINFO_UPLOAD_WORKERS=1 behaves exactly like the old one-at-a-time loop, and the login check, the zip read and the lookup are covered."""
    import threading
    import time
    import types
    import cms
    import httpx
    saved, env = (M._upload_photo, M._find_photo, M._same_photo, M._same_named), os.environ.get("EINFO_UPLOAD_WORKERS")
    site, calls, heads = {}, [], []
    lock = threading.Lock()
    H = {"Cookie": "fake"}
    plan = {}                                       # name -> exception to raise after the hook
    hooks = {}                                      # name -> function run inside the upload (waits on a Barrier or Event)

    def upload(z, media, name, desc, headers=None):
        with lock:
            calls.append(name)
            heads.append(headers)
        z.read(media)
        if name in hooks:
            hooks[name]()
        if name in plan:
            raise plan[name]
        site[name] = {"id": "N-" + name}
        return site[name], None

    def reset(workers):
        site.clear(), calls.clear(), heads.clear(), plan.clear(), hooks.clear()
        os.environ["EINFO_UPLOAD_WORKERS"] = str(workers)

    from io import BytesIO
    from PIL import Image
    png = BytesIO()
    Image.new("RGB", (2, 2)).save(png, "PNG")

    class Zip:                                      # a zip whose read must never overlap another read; it holds a real PNG, which the real upload checks
        busy = 0
        data = png.getvalue()

        def read(self, media):
            assert Zip.busy == 0, "兩條執行緒同時讀同一個 zip"
            Zip.busy += 1
            time.sleep(0.002)
            Zip.busy -= 1
            return self.data

    def late(evt, grace=0.2):                       # open `gate` a little after `evt`, so the stop flag is set before the held uploads finish
        gate = threading.Event()
        threading.Thread(target=lambda: (evt.wait(5), time.sleep(grace), gate.set()), daemon=True).start()
        return gate
    mk = lambda names, media="m": {"pairs": [{"idx": 10 + i, "name": n, "caption": "攝影：x", "media": media} for i, n in enumerate(names)],
                                   "body_media": ["m"] * len(names), "zip": Zip()}
    names = ["n%d" % i for i in range(6)]
    want = ({10 + i: ({"id": "N-n%d" % i}, "攝影：x") for i in range(6)},
            [{"name": "n%d" % i, "photo_id": "N-n%d" % i, "action": "新上傳"} for i in range(6)], [])

    def old_loop(parsed):                           # the one-at-a-time loop as it was before parallel upload: the reference for EINFO_UPLOAD_WORKERS=1
        photos, actions, uploaded = {}, [], 0
        for n, pair in enumerate(parsed["pairs"], 1):
            try:
                photo = M._find_photo(None, pair["name"])
                action = "既有"
                if photo is None and pair["media"] is not None:
                    photo, _ = _upload_retry(None, parsed["zip"], pair["media"], pair["name"], pair["caption"])
                    uploaded += 1
                    action = "新上傳"
            except Exception as e:
                if not uploaded:
                    raise
                raise RuntimeError("上稿到第 %d／%d 張圖時失敗" % (n, len(parsed["pairs"])) + _resume_hint(e, uploaded)) from e
            if photo is None:
                actions.append({"name": pair["name"], "action": "留佔位（無法配對圖檔）"})
                continue
            photos[pair["idx"]] = (photo, pair["caption"])
            actions.append({"name": pair["name"], "photo_id": photo["id"], "action": action})
        return photos, actions

    def outcome(fn, parsed):
        try:
            return ("ok", fn(parsed))
        except BaseException as e:
            return (type(e).__name__, str(e))
    M._upload_photo, M._find_photo, M._same_photo = upload, (lambda gql, name: site.get(name)), (lambda gql, z, media, ph: (None, None))
    M._same_named = lambda gql, z, media, name, ph=None: (site.get(name), site.get(name), None)     # here a Photo found by name keeps the same file
    try:
        for bad in ("", "0", "-2", "abc", "2.5"):
            os.environ["EINFO_UPLOAD_WORKERS"] = bad
            assert upload_workers() == 3, bad
        os.environ["EINFO_UPLOAD_WORKERS"] = "5"
        assert upload_workers() == 5
        # Three uploads are really in flight together (the Barrier would time out otherwise); the first image finishes last; the result is the same as one at a time
        reset(3)
        bar, done2 = threading.Barrier(3, timeout=5), threading.Event()
        hooks.update({"n0": lambda: (bar.wait(), done2.wait(5)), "n1": lambda: (bar.wait(), done2.wait(5)), "n2": lambda: (bar.wait(), done2.set())})
        assert resolve_photos(mk(names), None, H) == want, "並行結果的順序或內容跟逐張不一致"
        assert all(h is H for h in heads) and len(heads) == 6, heads
        reset(1)
        assert resolve_photos(mk(names), None, H) == want and calls == names
        # Repeated names: a group runs in document order inside one task, so each image sees what the one before it left behind
        for w in (1, 3):
            reset(w)
            got = resolve_photos(mk(["a", "b", "a"]), None, H)
            assert sorted(calls) == ["a", "b"] and [a["action"] for a in got[1]] == ["新上傳", "新上傳", "既有"], (w, calls, got)
            reset(w)                                # first one has no image file, a later one has: the placeholder stays, the later one uploads, the count is right
            pm = mk(["a", "b", "a"])
            pm["pairs"][0]["media"] = None
            got = resolve_photos(pm, None, H)
            assert calls == ["b", "a"] or calls == ["a", "b"], calls
            assert [a["action"] for a in got[1]] == ["留佔位（無法配對圖檔）", "新上傳", "新上傳"] and sorted(got[0]) == [11, 12], (w, got)
        # A failure: the three in flight finish, nothing else starts, the earliest failed image is reported with the count already uploaded
        reset(3)
        bar, failed_evt = threading.Barrier(3, timeout=5), threading.Event()
        gate = late(failed_evt)
        hooks.update({"n0": lambda: (bar.wait(), gate.wait(5)), "n1": lambda: (bar.wait(), gate.wait(5)), "n2": lambda: (bar.wait(), failed_evt.set())})
        plan["n2"] = RuntimeError("boom")
        r = outcome(lambda p: resolve_photos(p, None, H), mk(names))
        assert r[0] == "RuntimeError" and "第 3／6 張" in r[1] and "boom" in r[1] and "2 張圖不會重傳" in r[1], r
        assert sorted(calls) == ["n0", "n1", "n2"], calls
        # A login failure outranks an earlier ordinary failure, keeps its type, and still reports the uploads done; nothing else starts
        reset(3)
        bar, failed_evt = threading.Barrier(3, timeout=5), threading.Event()
        gate = late(failed_evt)
        hooks.update({"n0": lambda: (bar.wait(), failed_evt.set()), "n1": lambda: (bar.wait(), gate.wait(5)), "n2": lambda: (bar.wait(), failed_evt.set())})
        plan.update({"n0": RuntimeError("plain"), "n2": cms.LoginExpired(cms.LOGIN_EXPIRED)})
        r = outcome(lambda p: resolve_photos(p, None, H), mk(names))
        assert r[0] == "LoginExpired" and "第 3／6 張" in r[1] and "1 張圖不會重傳" in r[1] and "登入失效" in r[1] and "plain" not in r[1], r
        assert sorted(calls) == ["n0", "n1", "n2"] and all(h is H for h in heads), (calls, heads)
        reset(3)                                    # a login failure before anything was uploaded: the original error
        bar = threading.Barrier(3, timeout=5)
        hooks.update({n: bar.wait for n in names[:3]})
        plan.update({n: cms.LoginExpired(cms.LOGIN_EXPIRED) for n in names[:3]})
        r = outcome(lambda p: resolve_photos(p, None, H), mk(names))
        assert r == ("LoginExpired", cms.LOGIN_EXPIRED) and sorted(calls) == ["n0", "n1", "n2"], (r, calls)
        # An interrupt (KeyboardInterrupt, a timeout) stops what has not started and is raised again as it was
        reset(3)
        bar, failed_evt = threading.Barrier(3, timeout=5), threading.Event()
        gate = late(failed_evt)

        def boom():
            bar.wait()
            failed_evt.set()
            raise KeyboardInterrupt
        hooks.update({"n0": boom, "n1": lambda: (bar.wait(), gate.wait(5)), "n2": lambda: (bar.wait(), gate.wait(5))})
        assert outcome(lambda p: resolve_photos(p, None, H), mk(names))[0] == "KeyboardInterrupt"
        assert sorted(calls) == ["n0", "n1", "n2"], calls
        # EINFO_UPLOAD_WORKERS=1 matches the old loop (same result or same error, same calls): success, a failure after two uploads,
        # a dropped connection at the first image (retried once), an interrupt in the middle (raised as it was)
        for fail_at, err in ((None, None), ("n2", RuntimeError("boom")), ("n0", httpx.ReadError("cut")), ("n1", KeyboardInterrupt())):
            outs = []
            for fn in (old_loop, lambda p: resolve_photos(p, None, H)[:2]):
                reset(1)
                if err:
                    plan[fail_at] = err
                outs.append((outcome(fn, mk(names)), list(calls)))
            assert outs[0] == outs[1], (fail_at, outs)
        assert outs[0][0][0] == "KeyboardInterrupt" and outs[0][1] == ["n0", "n1"], outs[0]
        # Several threads reading one zip never overlap (the fake Zip asserts it)
        reset(3)
        assert resolve_photos(mk(names), None, H) == want
        # Login failure judgement, shared by the lookup (cms.gql_with) and the upload: HTTP 401 (even without a JSON body), or HTTP 200 whose errors
        # are access-denied; an ordinary error stays an ordinary error; the identity headers given are sent as they are and never read again
        old_post, old_auth = httpx.post, cms.auth_headers
        sent, reply, files = [], None, []

        def fake_post(url, **kw):
            sent.append(kw["headers"])
            files.append(kw.get("files"))
            def js():
                if reply[1] is None:
                    raise ValueError("no json")
                return reply[1]
            return types.SimpleNamespace(status_code=reply[0], json=js)

        def kind(fn):
            try:
                fn()
                return "ok"
            except cms.LoginExpired as e:
                assert "登入失效" in str(e), str(e)
                return "login"
            except RuntimeError:
                return "plain"
        cms.auth_headers = lambda: (_ for _ in ()).throw(AssertionError("不該重讀登入"))
        httpx.post = fake_post
        try:
            denied = {"errors": [{"message": "x", "extensions": {"code": "KS_ACCESS_DENIED"}}]}
            okbody = {"data": {"ok": 1, "createPhoto": {"id": "1"}}}
            for reply, want_kind in (((401, None), "login"), ((401, {"errors": []}), "login"), ((200, denied), "login"),
                                     ((200, {"errors": [{"message": "You do not have access to this resource"}]}), "login"),
                                     ((200, {"errors": [{"message": "名稱重複"}]}), "plain"), ((200, okbody), "ok")):
                assert kind(lambda: cms.gql_with(H)("query{x}")) == want_kind, ("gql", reply)
                assert kind(lambda: saved[0](Zip(), "m", "n", "d", headers=H)) == want_kind, ("upload", reply)
            assert sent and all(h is H or h.get("Cookie") == "fake" for h in sent), sent
            # The upload names and types the file by what Pillow reads (the media name "m" has no extension); a non-image is refused before anything is sent
            assert files[-1]["0"][0] == "m.png" and files[-1]["0"][2] == "image/png", files[-1]["0"][0::2]
            svg, n = Zip(), len(sent)
            svg.data = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
            assert kind(lambda: saved[0](svg, "m.png", "n", "d", headers=H)) == "plain" and len(sent) == n, sent
            reply = (500, None)                    # not JSON and not a login failure: the parse error is raised as it is
            for fn in (lambda: cms.gql_with(H)("query{x}"), lambda: saved[0](Zip(), "m", "n", "d", headers=H)):
                try:
                    fn()
                    raise AssertionError("該報錯沒報錯")
                except ValueError:
                    pass
        finally:
            httpx.post, cms.auth_headers = old_post, old_auth
    finally:
        M._upload_photo, M._find_photo, M._same_photo, M._same_named = saved
        if env is None:
            os.environ.pop("EINFO_UPLOAD_WORKERS", None)
        else:
            os.environ["EINFO_UPLOAD_WORKERS"] = env


def _selfcheck_resume():
    """Upload disconnects: look up the name first and re-upload once; a failure after some uploads must say that calling again resumes; a failure before any upload gives the original error."""
    import httpx
    saved = M._upload_photo, M._find_photo, M._same_photo, M._same_named
    # This checks the resume message, so it runs one image at a time: with three at once, how many land before the failure
    # depends on timing. Parallel behaviour has its own test (_selfcheck_parallel)
    env = os.environ.get("EINFO_UPLOAD_WORKERS")
    os.environ["EINFO_UPLOAD_WORKERS"] = "1"
    calls, site = [], {}

    def upload(z, media, name, desc):
        calls.append(name)
        if name in fail and fail[name] > 0:
            fail[name] -= 1
            if name in lands:              # it actually arrived, only the response was cut
                site[name] = {"id": "S-" + name}
            raise httpx.ReadError("[Errno 10054] 遠端主機已強制關閉一個現存的連線。")
        site[name] = {"id": "N-" + name}
        return site[name], None

    M._upload_photo, M._find_photo, M._same_photo = upload, (lambda gql, name: site.get(name)), (lambda gql, z, media, ph: (None, None))
    M._same_named = lambda gql, z, media, name, ph=None: (site.get(name), site.get(name), None)     # here a Photo found by name keeps the same file
    try:
        fail, lands = {"a": 1}, {"a"}
        assert _upload_retry(None, None, "m", "a", "") == ({"id": "S-a"}, None) and calls == ["a"], calls
        calls.clear()
        fail, lands = {"b": 1}, set()
        assert _upload_retry(None, None, "m", "b", "") == ({"id": "N-b"}, None) and calls == ["b", "b"], calls
        mk = lambda names: {"pairs": [{"idx": i, "name": n, "caption": "攝影：x", "media": "m"} for i, n in enumerate(names)],
                            "body_media": ["m"] * len(names), "zip": None}
        site.clear()
        fail, lands = {"z": 2}, set()      # the 3rd image fails both times: the first two are already uploaded
        try:
            resolve_photos(mk(["x", "y", "z"]), None)
            raise AssertionError("該報錯沒報錯")
        except RuntimeError as e:
            assert "第 3／3 張" in str(e) and "2 張圖不會重傳" in str(e) and "再叫一次" in str(e), str(e)
        photos, actions, _ = resolve_photos(mk(["x", "y", "z"]), None)     # call again: the first two are reused, only the 3rd is uploaded
        assert [a["action"] for a in actions] == ["既有", "既有", "新上傳"], actions
        fail, lands = {"w": 2}, set()      # fails on the first image: the original error
        try:
            resolve_photos(mk(["w"]), None)
            raise AssertionError("該報錯沒報錯")
        except httpx.ReadError:
            pass
    finally:
        M._upload_photo, M._find_photo, M._same_photo, M._same_named = saved
        if env is None:
            os.environ.pop("EINFO_UPLOAD_WORKERS", None)
        else:
            os.environ["EINFO_UPLOAD_WORKERS"] = env


def _selfcheck_same_photo():
    """spec 024: the site's pHash (these golden values are what numpy's DCT gives too), and using a Photo with the same pHash
    instead of uploading."""
    import io
    import random
    import cms
    from PIL import Image

    def png(im, **kw):
        b = io.BytesIO()
        im.save(b, "PNG", **kw)
        return b.getvalue()
    a = Image.effect_mandelbrot((900, 600), (-0.9, -0.4, -0.3, 0.0), 80).convert("RGB")
    b = Image.effect_mandelbrot((900, 600), (-1.5, -0.2, -0.9, 0.4), 100).convert("RGB")
    ex = Image.Exif()
    ex[0x0112] = 6                                   # stored on its side, shown upright
    files = {"a": png(a), "b": png(b), "flat": png(Image.new("RGB", (640, 480), (200, 30, 30))), "x": b"x"}

    class Z:
        def read(self, media):
            return files[media]
    z = Z()
    assert M.phash(files["a"]) == "e3e70e00f8fe9f00" and M.phash(files["b"]) == "cc669d8c44b978bc", M.phash(files["a"])
    assert M.phash(png(a.rotate(90, expand=True), exif=ex.tobytes())) == M.phash(files["a"])
    assert M.phash(files["flat"]) is None and M.phash(png(Image.linear_gradient("L").resize((800, 600)))) is None   # rounding decides
    assert M.phash_candidates(files["flat"]) == []
    # #90: a near tie. One pixel moved by 1 (as another implementation's arithmetic might) swaps two coefficients around the
    # median, so the exact value misses; the 16 candidates hold it. Each candidate differs only in the 4 bits nearest the median
    px = bytearray(random.Random(27).randbytes(1024))     # 32x32 grey, so the resize to 32x32 leaves it as it is
    tie = png(Image.frombytes("L", (32, 32), bytes(px)))
    px[147] += 1
    moved = M.phash(png(Image.frombytes("L", (32, 32), bytes(px))))
    cand = M.phash_candidates(tie)
    assert cand[0] == M.phash(tie) == "9e12e3270642dfda" and moved == "9e12e3270642cfde", (cand[0], moved)
    assert moved in cand and len(set(cand)) == 16, cand
    assert {bin(int(c, 16) ^ int(cand[0], 16)).count("1") for c in cand} == {0, 1, 2, 3, 4}, cand
    flips = 0
    for c in cand:
        flips |= int(c, 16) ^ int(cand[0], 16)
    assert bin(flips).count("1") == M.PHASH_FLIP, hex(flips)
    # shrink keeps its last results: the lookup shrinks a big file first, and the upload must not pay for it again
    big = png(Image.frombytes("RGB", (1000, 1000), random.Random(1).randbytes(3_000_000)))     # noise: PNG cannot compress it
    assert len(big) > M.MAX_BYTES, len(big)
    first = M.shrink(big)
    assert M.shrink(big) is first and len(first[0]) <= M.MAX_BYTES and first[1] in (".jpg", ".png"), (len(first[0]), first[1])
    assert M.shrink(big, M.MAX_BYTES // 2) is not first and len(M.shrink(big, M.MAX_BYTES // 2)[0]) <= M.MAX_BYTES // 2   # the limit is in the key
    # _same_photo against a fake site: Photos by pHash, each with the file it keeps (size and address under the alias stored)
    import httpx
    asked, fetched = [], []
    A = files["a"]
    other = A[:-1] + bytes([A[-1] ^ 1])               # the same length, another file (a re-graded copy, say)
    kept = {"https://store/3": other, "https://store/5": A}
    # As on the test site: imageFile.url is a path on the site's host, resized.original the full address of the same file
    row = lambda i, size: {"id": str(i), "name": "舊名", "resized": {"w800": "https://img/%d" % i, "original": "https://store/%d" % i},
                           "stored": {"filesize": size, "url": "/images/%d.jpg" % i}}

    def site(rows=(), err=None):
        def gql(q, v):
            asked.append(v)
            if err:
                raise err
            assert "phash:{in:$h}" in q and "orderBy:{id:asc}" in q and "stored: imageFile{ filesize url width height }" in q, q
            return {"photos": list(rows)}
        return gql

    class R:
        def __init__(self, url):
            self.status_code, self.content = (200, kept[url]) if url in kept else (404, b"")

    def get(url, **kw):
        assert kw == {"headers": {"User-Agent": cms.UA}, "timeout": 60, "follow_redirects": True}, kw
        fetched.append(url)
        if url == "https://store/2":
            raise httpx.ConnectTimeout("x")
        return R(url)
    saved_get, saved_shrink = httpx.get, M.shrink
    httpx.get = get
    try:
        ph = {"off": None}
        p, note = M._same_photo(site([row(7, len(A) + 1), row(5, len(A)), row(3, len(A))]), z, "a", ph)
        assert p["id"] == "5" and "Photo 5「舊名」跟這張是同一個檔案" in note and "https://img/5" in note, (p, note)
        assert fetched == ["https://store/3", "https://store/5"] and asked == [{"h": M.phash_candidates(A)}], (fetched, asked)  # oldest first; 7 differs in size
        assert asked[0]["h"][0] == "e3e70e00f8fe9f00" and len(asked[0]["h"]) == 16, asked
        assert M._same_photo(site([row(8, 9), row(3, len(A))]), z, "a", ph) == (None, M.SAME_LIKE % ("3", "https://img/3"))  # names the oldest
        # A download that fails or finds nothing only skips that candidate
        fetched.clear()
        assert M._same_photo(site([row(2, len(A)), row(4, len(A)), row(5, len(A))]), z, "a", ph)[0]["id"] == "5"
        assert fetched == ["https://store/2", "https://store/4", "https://store/5"], fetched
        assert M._same_photo(site(), z, "flat", ph) == (None, None) and M._same_photo(site(), z, "x", ph) == (None, None)
        assert len(asked) == 3 and M._same_photo(site(), z, "a", ph) == (None, None)        # not looked up / nothing found
        # Without resized.original the file is read at imageFile.url only when that is a full address, never at a bare path
        fetched.clear()
        bare = dict(row(5, len(A)), resized={"w800": "https://img/5"})
        assert M._same_photo(site([bare]), z, "a", ph) == (None, M.SAME_LIKE % ("5", "https://img/5")) and fetched == []
        bare["stored"] = {"filesize": len(A), "url": "https://store/5"}
        assert M._same_photo(site([bare]), z, "a", ph)[0]["id"] == "5" and fetched == ["https://store/5"], fetched
        no800 = dict(row(9, 1), resized={"original": "https://store/9"})            # the link falls back to the full file address
        assert M._same_photo(site([no800]), z, "a", ph) == (None, M.SAME_LIKE % ("9", "https://store/9"))
        # A file over the upload limit is hashed and compared as shrink sends it (the site hashes the file it keeps), so a
        # photo this tool shrank before is found again
        asked.clear()
        M.shrink = lambda data, limit=M.MAX_BYTES: (files["b"], ".png")
        kept["https://store/6"] = files["b"]
        assert M._same_photo(site([row(6, len(files["b"]))]), z, "a", ph)[0]["id"] == "6"
        assert asked[0]["h"][0] == "cc669d8c44b978bc" and len(asked) == 1, asked     # the hash of what shrink returned, not of the file read
        M.shrink = saved_shrink
        # Errors: a transient one skips this image only; a refused pHash query turns the lookup off; a lost login goes up
        assert M._same_photo(site(err=RuntimeError("Internal server error")), z, "a", ph) == (None, None) and ph["off"] is None
        assert M._same_photo(site(err=RuntimeError("Field phash is not filterable")), z, "a", ph) == (None, None)
        assert ph["off"] == M.PHASH_OFF % "Field phash is not filterable", ph
        try:
            M._same_photo(site(err=cms.LoginExpired("x")), z, "a", {"off": None})
            raise AssertionError("登入過期要往上丟")
        except cms.LoginExpired:
            pass
        # resolve_photos, one image at a time: the same file is used instead of uploading (its caption still needs a credit);
        # a pHash match with another file uploads with a note; after a refused query nothing more is asked; a lost login stops it
        saved = M._upload_photo, M._find_photo
        env = os.environ.get("EINFO_UPLOAD_WORKERS")
        os.environ["EINFO_UPLOAD_WORKERS"] = "1"
        uploads = []
        M._find_photo = lambda gql, name: None
        M._upload_photo = lambda z, media, name, desc, headers=None: uploads.append(name) or ({"id": "N-" + name}, None)
        try:
            parsed = {"pairs": [{"idx": 1, "name": "甲", "caption": "樹冠", "media": "a"},
                                {"idx": 2, "name": "乙", "caption": "攝影：x", "media": "b"},
                                {"idx": 3, "name": "丙", "caption": "攝影：x", "media": "b"}], "body_media": ["a", "b", "b"], "zip": z}
            by = {"e3e70e00f8fe9f00": [row(5, len(A))], "cc669d8c44b978bc": [row(4, 1)]}
            named = {}
            look = lambda q, v: {"photos": named.get(v["n"], []) if "n" in v else [r for h in v["h"] for r in by.get(h, [])]}
            photos, actions, warnings = M.resolve_photos(parsed, look)
            assert uploads == ["乙", "丙"] and photos[1] == (row(5, len(A)), "樹冠"), (uploads, photos)
            assert [x["action"] for x in actions] == ["既有（站上同一張）", "新上傳", "新上傳"] and "Photo 5" in actions[0]["same"], actions
            assert actions[1]["same"] == M.SAME_LIKE % ("4", "https://img/4"), actions
            assert warnings == ["圖說沒寫出處，記得到後台補：甲"], warnings          # reused, not uploaded: no 已照傳
            uploads.clear()
            refused = []

            def refuse(q, v):
                if "n" in v:                  # the name look-up still works
                    return {"photos": []}
                refused.append(v)
                raise RuntimeError("Field phash is not filterable")
            photos, actions, warnings = M.resolve_photos(parsed, refuse)
            assert uploads == ["甲", "乙", "丙"] and len(refused) == 1 and warnings[-1].startswith("站方的 pHash 不能拿來查"), (refused, warnings)
            assert all(x["action"] == "新上傳" and "same" not in x for x in actions), actions
            uploads.clear()

            def lost(q, v):
                raise cms.LoginExpired(cms.LOGIN_EXPIRED)
            try:
                M.resolve_photos(parsed, lost)
                raise AssertionError("登入過期要停下來")
            except cms.LoginExpired:
                assert uploads == [], uploads
            # #92: a same-name Photo is used only when it keeps this very file
            one = lambda name, media="a": {"pairs": [{"idx": 1, "name": name, "caption": "攝影：x", "media": media}],
                                           "body_media": [media], "zip": z}
            by.clear()
            kept["https://store/13"] = kept["https://store/14"] = A
            named["甲"] = [row(14, len(A)), row(13, len(A))]           # both keep the file: the oldest is used
            uploads.clear()
            fetched.clear()
            photos, actions, warnings = M.resolve_photos(one("甲"), look)
            assert uploads == [] and actions == [{"name": "甲", "photo_id": "13", "action": "既有"}] and photos[1][0]["id"] == "13", actions
            assert fetched == ["https://store/13"], fetched
            # same pHash, another file: uploads under a free name, and both the pHash match and the name are pointed out
            named["甲"], by["e3e70e00f8fe9f00"] = [row(3, len(A))], [row(3, len(A))]
            M._find_photo = lambda gql, name: {"id": "x"} if name == "甲（2）" else None
            photos, actions, warnings = M.resolve_photos(one("甲"), look)
            assert uploads == ["甲（3）"] and actions[0]["action"] == "新上傳" and photos[1][0]["id"] == "N-甲（3）", (uploads, actions)
            assert actions[0]["same"] == M.SAME_LIKE % ("3", "https://img/3") + "；" + M.SAME_NAME % ("3", "甲（3）", "https://img/3"), actions
            # neither the file nor the pHash: uploads under a free name, the name is pointed out
            uploads.clear()
            by.clear()
            named["甲"] = [row(8, 9)]
            M._find_photo = lambda gql, name: None
            photos, actions, warnings = M.resolve_photos(one("甲"), look)
            assert uploads == ["甲（2）"] and actions[0]["same"] == M.SAME_NAME % ("8", "甲（2）", "https://img/8"), actions
            # a renamed upload never takes a name this document gives another image
            uploads.clear()
            two = {"pairs": [{"idx": 1, "name": "甲", "caption": "攝影：x", "media": "a"},
                             {"idx": 2, "name": "甲（2）", "caption": "攝影：x", "media": "b"}], "body_media": ["a", "b"], "zip": z}
            photos, actions, warnings = M.resolve_photos(two, look)
            assert uploads == ["甲（3）", "甲（2）"] and "same" not in actions[1], (uploads, actions)
            # no file in the document: the name alone, as before
            uploads.clear()
            M._find_photo = lambda gql, name: {"id": "OLD"} if name == "丁" else None
            photos, actions, warnings = M.resolve_photos(one("丁", None), look)
            assert uploads == [] and actions == [{"name": "丁", "photo_id": "OLD", "action": "既有"}], actions
            # the hero is the Photo resolve_photos chose for the same picture, renamed or not (#92)
            hero = M.resolve_hero({"pre_media": ["a"], "pairs": [{"idx": 1, "media": "a"}]}, {1: ({"id": "N-甲（2）"}, "")})
            assert hero == ({"id": "N-甲（2）"}, []), hero
            assert M.resolve_hero({"pre_media": ["a"], "pairs": [{"idx": 1, "media": "a"}]}, {})[0] is None
        finally:
            M._upload_photo, M._find_photo = saved
            if env is None:
                os.environ.pop("EINFO_UPLOAD_WORKERS", None)
            else:
                os.environ["EINFO_UPLOAD_WORKERS"] = env
    finally:
        httpx.get, M.shrink = saved_get, saved_shrink


SEGMENTS = {"0": "abcdef", "1": "bc", "2": "abged", "3": "abgcd", "4": "fgbc", "5": "afgcd", "6": "afgedc", "7": "abc",
            "8": "abcdefg", "9": "abcdfg"}


def _digits(draw, x, y, text, h, fill):
    """Seven-segment digits h pixels high, so the pictures need no font."""
    w, t = h // 2, max(1, h // 8)
    for ch in text:
        box = {"a": (x, y, x + w, y + t), "b": (x + w - t, y, x + w, y + h // 2), "c": (x + w - t, y + h // 2, x + w, y + h),
               "d": (x, y + h - t, x + w, y + h), "e": (x, y + h // 2, x + t, y + h), "f": (x, y, x + t, y + h // 2),
               "g": (x, y + h // 2 - t // 2, x + w, y + h // 2 + t // 2)}
        for s in SEGMENTS[ch]:
            draw.rectangle(box[s], fill=fill)
        x += w + t * 2


def _selfcheck_same_picture():
    """spec 032 stage 1: after the byte check, a pHash or same-name candidate is used when it keeps the same picture in
    another compression. Edited versions (black and white, colour moved by 5% or 30%, one small figure changed), another
    crop, a smaller or bigger-than-2-MB file on the site are not used; a failed download skips only that candidate."""
    import io
    import cms
    import httpx
    from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageOps

    def photo(label="2023"):                 # smooth colour with detail, and a small caption figure in a corner
        g = Image.linear_gradient("L").resize((1200, 800))
        im = Image.merge("RGB", (g, ImageOps.invert(g).rotate(90).resize((1200, 800)),
                                 Image.effect_mandelbrot((1200, 800), (-0.9, -0.4, -0.3, 0.0), 60)))
        im = im.filter(ImageFilter.GaussianBlur(2))
        _digits(ImageDraw.Draw(im), 900, 700, label, 24, (255, 255, 255))
        return im

    def chart(v="38"):
        im = Image.new("RGB", (1200, 800), "white")
        d = ImageDraw.Draw(im)
        for i, n in enumerate([32, 45, 51, 38, 60, 72]):
            d.rectangle((120 + i * 170, 700 - n * 8, 230 + i * 170, 700), fill=(40, 120, 180))
            _digits(d, 155 + i * 170, 670 - n * 8, v if i == 3 else str(n), 20, (0, 0, 0))
        return im

    def jpg(im, q, scale=1.0):
        if scale != 1.0:
            im = im.resize((round(im.width * scale), round(im.height * scale)), Image.LANCZOS)
        b = io.BytesIO()
        im.save(b, "JPEG", quality=q)
        return b.getvalue()
    up = jpg(photo(), 92)                    # what the upload sends: well under MAX_BYTES, so shrink leaves it as it is
    again = jpg(photo(), 80)
    # The measure: another compression is the same picture; every edit is not, whatever its compression
    assert M._same_picture(up, again) and M._same_picture(jpg(chart(), 92), jpg(chart(), 80))
    edits = {"bw": jpg(ImageOps.grayscale(photo()).convert("RGB"), 92), "sat30": jpg(ImageEnhance.Color(photo()).enhance(1.3), 92),
             "sat5": jpg(ImageEnhance.Color(photo()).enhance(1.05), 92), "light5": jpg(ImageEnhance.Brightness(photo()).enhance(1.05), 92),
             "figure": jpg(photo("2024"), 92), "figure80": jpg(photo("2024"), 80)}
    for k, b in edits.items():
        assert not M._same_picture(up, b), (k, M.picture_diff(up, b))
    for q in (92, 80):
        assert not M._same_picture(jpg(chart(), 92), jpg(chart("39"), q)), q
    # Another size: resampling moves edges more than a changed figure does, so it is not taken for the same picture
    # (spec 032 section 3); another crop is not even compared
    assert not M._same_picture(up, jpg(photo(), 85, 0.7))
    assert M.picture_diff(up, jpg(photo().crop((0, 0, 1200, 790)), 92)) is None
    # _holding against a fake site: what the record says decides what is downloaded
    files, fetched = {}, []

    def row(i, data, w=1200, h=800, size=None):
        files["https://store/%d" % i] = data
        return {"id": str(i), "name": "舊名", "resized": {"w800": "https://img/%d" % i, "original": "https://store/%d" % i},
                "stored": {"filesize": len(data) if size is None else size, "url": "/images/%d.jpg" % i, "width": w, "height": h}}

    class R:
        def __init__(self, url):
            self.status_code, self.content = (200, files[url]) if url in files else (404, b"")

    def get(url, **kw):                      # the byte check: a file of the upload's size
        assert kw == {"headers": {"User-Agent": cms.UA}, "timeout": 60, "follow_redirects": True}, kw
        fetched.append(url)
        return R(url)

    class Stream:                            # the picture check reads in pieces; store/2 fails, slow/ sends slowly
        def __init__(self, url):
            self.url = url

        def __enter__(self):
            fetched.append(self.url)
            if self.url == "https://store/2":
                raise httpx.ConnectTimeout("x")
            r = R(self.url)
            self.status_code, self.content = r.status_code, r.content
            return self

        def __exit__(self, *exc):
            return False

        def iter_bytes(self):
            for i in range(0, len(self.content), 1 << 20):
                if self.url.startswith("https://slow/"):
                    M.time.sleep(0.2)
                yield self.content[i:i + (1 << 20)]

    def stream(method, url, **kw):
        assert method == "GET" and kw["headers"] == {"User-Agent": cms.UA} and 0 < kw["timeout"] <= 30, kw
        return Stream(url)

    def hold(rows, until=60):
        del fetched[:]
        ph = {"until": M.time.monotonic() + until, "late": False}
        p, picture = M._holding(rows, up, ph)
        return (p and p["id"], picture, fetched[:], ph["late"])
    saved = httpx.get, httpx.stream
    httpx.get, httpx.stream = get, stream
    try:
        # oldest first, at most PICTURE_TRIES compared: a failed download and two edits use them up
        assert hold([row(2, again), row(3, edits["sat5"]), row(4, edits["figure"]), row(5, again)]) == (
            None, False, ["https://store/2", "https://store/3", "https://store/4"], False)
        assert hold([row(2, again), row(5, again)]) == ("5", (1200, 800), ["https://store/2", "https://store/5"], False)
        # the very file wins over an older one with the same picture, and is found by its size first
        assert hold([row(3, again), row(4, up)]) == ("4", False, ["https://store/4"], False)
        # never downloaded: a file over MAX_BYTES (a cited picture stays around 2 MB), a smaller picture, another crop,
        # a record without its size, a file the tool cannot address
        assert hold([row(6, again, size=M.MAX_BYTES + 1)]) == (None, False, [], False)
        assert hold([row(7, jpg(photo(), 92, 0.5), 600, 400)]) == (None, False, [], False)
        assert hold([row(8, again, 1200, 810)]) == (None, False, [], False)
        assert hold([row(9, again, None, None)]) == (None, False, [], False)
        bare = row(10, again)
        bare["resized"] = {"w800": "https://img/10"}
        assert hold([bare]) == (None, False, [], False)
        # not compared: a file kept on its side with an EXIF orientation (the site may show it another way), the same
        # pixels on their side without one (another shape), a file with transparency (RGB hides what is under it)
        ex = Image.Exif()
        ex[0x0112] = 6
        b = io.BytesIO()
        photo().rotate(90, expand=True).save(b, "JPEG", quality=80, exif=ex.tobytes())
        assert M.picture_diff(up, b.getvalue()) is None
        assert hold([row(11, b.getvalue(), 800, 1200)]) == (None, False, ["https://store/11"], False)
        ex[0x0112] = 3                                   # the very pixels, tagged to be shown upside down
        b = io.BytesIO()
        photo().save(b, "JPEG", quality=80, exif=ex.tobytes())
        assert M.picture_diff(up, b.getvalue()) is None and M.picture_diff(b.getvalue(), up) is None
        b = io.BytesIO()
        photo().rotate(90, expand=True).save(b, "JPEG", quality=80)
        assert hold([row(11, b.getvalue(), 800, 1200)]) == (None, False, ["https://store/11"], False)
        b = io.BytesIO()
        photo().convert("RGBA").save(b, "PNG")
        assert M.picture_diff(up, b.getvalue()) is None and M.picture_diff(b.getvalue(), up) is None
        b = io.BytesIO()
        photo().quantize(64).save(b, "PNG", transparency=0)
        assert M.picture_diff(up, b.getvalue()) is None
        # the file as downloaded is held to the record's limits: bigger than MAX_BYTES (a valid picture with padding),
        # also when kept from the byte check, or smaller than the upload is not used
        assert M._same_picture(up, again + bytes(M.MAX_BYTES))
        assert hold([row(12, again + bytes(M.MAX_BYTES), size=1000)]) == (None, False, ["https://store/12"], False)
        assert hold([row(15, again + bytes(M.MAX_BYTES), size=len(up))]) == (None, False, ["https://store/15"], False)
        blocks = Image.new("RGB", (1200, 800), (30, 90, 160))  # flat squares on the 8 px grid: halving with BOX loses nothing
        ImageDraw.Draw(blocks).rectangle((400, 200, 799, 599), fill=(220, 200, 40))
        big, half = io.BytesIO(), io.BytesIO()
        blocks.save(big, "PNG")
        blocks.resize((600, 400), Image.BOX).save(half, "PNG")
        big, half = big.getvalue(), half.getvalue()
        assert M._same_picture(big, half)
        files["https://store/13"] = half
        ph = {"until": M.time.monotonic() + 60, "late": False}
        assert M._holding([dict(row(13, half), stored={"filesize": len(half), "url": "", "width": 1200, "height": 800})], big, ph) == (None, False)
        # out of time: nothing more is downloaded, and the run says so; a slow download stops at the deadline
        assert hold([row(5, again)], until=-1) == (None, False, [], True)
        slow = row(14, again + bytes(1_500_000), size=1000)    # two pieces, the second after the deadline
        slow["resized"]["original"] = "https://slow/14"
        files["https://slow/14"] = files["https://store/14"]
        t0 = M.time.monotonic()
        assert hold([slow, row(5, again)], until=0.3) == (None, False, ["https://slow/14"], True)
        assert hold([slow], until=0.3) == (None, False, ["https://slow/14"], True)     # the last one too
        assert M.time.monotonic() - t0 < 2
        # resolve_photos: a pHash candidate and a same-name candidate with the same picture are used and pointed out;
        # a late run uploads and says why
        saved_up = M._upload_photo, M._find_photo
        env = os.environ.get("EINFO_UPLOAD_WORKERS")
        os.environ["EINFO_UPLOAD_WORKERS"] = "1"
        uploads = []
        M._find_photo = lambda gql, name: None
        M._upload_photo = lambda z, media, name, desc, headers=None: uploads.append(name) or ({"id": "N-" + name}, None)

        class Z:
            def read(self, media):
                return up
        parsed = {"pairs": [{"idx": 1, "name": "甲", "caption": "攝影：x", "media": "a"}], "body_media": ["a"], "zip": Z()}
        site = {"n": [], "h": [row(5, again)]}
        look = lambda q, v: {"photos": site["n"] if "n" in v else site["h"]}
        try:
            photos, actions, warnings = M.resolve_photos(parsed, look)
            used = M.SAME_PICTURE % ("5", "舊名", 1200, 800, "https://img/5")
            assert uploads == [] and actions == [{"name": "甲", "photo_id": "5", "action": "既有（站上同一張）", "same": used}], actions
            site["n"], site["h"] = [row(5, again)], []
            photos, actions, warnings = M.resolve_photos(parsed, look)
            assert uploads == [] and actions == [{"name": "甲", "photo_id": "5", "action": "既有", "same": used}], actions
            budget, M.PICTURE_BUDGET = M.PICTURE_BUDGET, -1
            try:
                photos, actions, warnings = M.resolve_photos(parsed, look)
            finally:
                M.PICTURE_BUDGET = budget
            assert uploads == ["甲（2）"] and M.PICTURE_LATE in warnings, (uploads, warnings)
            # an image that gets the watermark is used from the site only for the very bytes: no picture check
            uploads.clear()
            del fetched[:]
            site["n"], site["h"] = [], [row(5, again)]
            parsed["pairs"][0]["watermark"] = True
            photos, actions, warnings = M.resolve_photos(parsed, look)
            assert uploads == ["甲"] and fetched == [] and actions[0]["same"] == M.SAME_LIKE % ("5", "https://img/5"), actions
        finally:
            M._upload_photo, M._find_photo = saved_up
            if env is None:
                os.environ.pop("EINFO_UPLOAD_WORKERS", None)
            else:
                os.environ["EINFO_UPLOAD_WORKERS"] = env
    finally:
        httpx.get, httpx.stream = saved
