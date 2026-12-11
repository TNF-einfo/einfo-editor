"""Selftests of proofread.py (spec 029), no network: a fake GraphQL answers one post. The module is P; names it rebinds at
run time are always read and written as P.<name> or cms.<name>, never imported by name."""
import json
import re

import cms
import proofread as P

TEST = "https://cms-dev.e-info.org.tw/api/graphql"
PROD = "https://cms.e-info.org.tw/api/graphql"


def _block(text, type="unstyled", styles=(), ents=()):
    return {"key": "k", "text": text, "type": type, "depth": 0, "inlineStyleRanges": list(styles),
            "entityRanges": [{"key": k, "offset": 0, "length": 1} for k in ents], "data": {}}


def _raw(*texts):
    return {"blocks": [_block(t) for t in texts], "entityMap": {}}


EMOJI = chr(0x1F600)        # two UTF-16 units: the SUB offsets after it are one more than Python's indexes
POST = {"id": "243222", "title": "[TEST] 臺灣的PM2.5", "state": "draft",
        "brief": {"blocks": [_block("前言裡再接再勵"), _block("  ")], "entityMap": {}},
        "content": {"blocks": [
            _block(" ", "atomic", ents=[0]),
            _block("第一段，引述「臺灣大學」不改", ents=[10]),
            _block(""),
            _block("小標用了週邊", "header-two"),
            _block("條列一", "unordered-list-item"),
            _block(EMOJI + "PM2.5與PM10都要下標", styles=[{"offset": 4, "length": 3, "style": "SUB"},
                                                       {"offset": 9, "length": 2, "style": "BOLD"}], ents=[1]),
            *[_block(" ", "atomic", ents=[k]) for k in range(2, 10)]],
            "entityMap": {
                "0": {"type": "image", "data": {"id": "1", "desc": "圖說裡的臺北\n（攝影：某人）"}},
                "1": {"type": "ANNOTATION", "data": {"rawContentState": _raw("下拉註裡的迫不急待")}},
                "2": {"type": "slideshow-v2", "data": {"overallCaption": "幻燈片說明", "images": [
                    {"desc": "第一張", "captionRichText": None}, {"desc": "", "captionRichText": _raw("只在富文字的圖說")}]}},
                "3": {"type": "EMBEDDEDCODE", "data": {"caption": "嵌入說明", "embeddedCode": "<div>中文,半形</div>"}},
                "4": {"type": "VIDEO-V2", "data": {"captionRaw": _raw("影片說明")}},
                "5": {"type": "INFOBOX", "data": {"title": "資訊框標題", "paragraphs": [
                    {"rawContentState": _raw("框裡第一段")}, {"rawContentState": _raw("框裡第二段")}]}},
                "6": {"type": "TABLE", "data": {"tableData": [[{"text": "表,格"}]]}},
                "7": {"type": "SIDEINDEX", "data": {"h2Text": "小標", "sideIndexText": "索,引"}},
                "8": {"type": "AUDIO", "data": {}},
                "9": {"type": "image", "data": {"desc": ""}},
                "10": {"type": "LINK", "data": {"url": "https://example.com"}}}}}
WHERE = ["標題", "前言第 1 段", "第 1 張圖的圖說", "內文第 1 段", "內文第 2 段", "內文第 3 段", "內文第 4 段", "內文第 4 段的下拉註",
         "第 1 組幻燈片的說明", "第 1 組幻燈片第 1 張圖的圖說", "第 1 組幻燈片第 2 張圖的圖說", "第 1 個嵌入碼的說明", "第 1 部影片的說明",
         "第 1 個資訊框的標題", "第 1 個資訊框第 1 段", "第 1 個資訊框第 2 段"]


def _fails(f, want):
    try:
        f()
    except RuntimeError as e:
        assert all(w in str(e) for w in want), (want, str(e))
        return
    raise AssertionError("該擋沒擋：%r" % (want,))


def _selfcheck():
    # The reference: a node number or a URL of the site the tool reads; another site's URL names another post
    for ref in ("244073", " node/244073 ", "https://dev.e-info.org.tw/node/244073", "http://www.dev.e-info.org.tw/node/244073?a=1#c",
                "https://cms-dev.e-info.org.tw/posts/244073/"):
        assert P.post_id(ref, TEST) == "244073", ref
    for ref in ("https://e-info.org.tw/node/244073", "https://www.e-info.org.tw/node/244073", "https://cms.e-info.org.tw/posts/244073"):
        assert P.post_id(ref, PROD) == "244073", ref
        _fails(lambda: P.post_id(ref, TEST), ["這是正式站的網址", "現在連的是測試站"])
    _fails(lambda: P.post_id("https://dev.e-info.org.tw/node/1", PROD), ["這是測試站的網址", "現在連的是正式站"])
    wide = "".join(chr(0xFF10 + int(d)) for d in "244073")      # full-width digits, as a Chinese input method types them
    for ref in (wide, "e-info.org.tw/node/244073", "cms.e-info.org.tw/posts/244073"):
        assert P.post_id(ref, PROD) == "244073", ref
    for bad in ("", "abc", "244073,244074", "244073 244074", "1234567890", "https://example.com/node/1",
                "ftp://e-info.org.tw/node/1", "https://e-info.org.tw/tag/1", "https://e-info.org.tw/node/1/edit",
                "https://docs.google.com/document/d/x/edit?tab=t.0"):
        _fails(lambda: P.post_id(bad, PROD), ["node 編號", "submit_gdoc", "dry_run"])
    # The CMS lets an editor read other people's posts only through a single-item query: `post(` and no `posts(` (Post.ts)
    assert P.QUERY.startswith("query") and re.search(r"\bpost\s*\(", P.QUERY) and not re.search(r"\bposts\s*\(", P.QUERY), P.QUERY
    assert "citations" not in P.QUERY and "mutation" not in P.QUERY

    texts, styled, skipped = P.parts(POST)
    assert [w for w, _ in texts] == WHERE, [w for w, _ in texts]
    assert dict(texts)["第 1 張圖的圖說"] == "圖說裡的臺北\n（攝影：某人）" and dict(texts)["第 1 個資訊框第 2 段"] == "框裡第二段"
    assert dict(texts)["第 1 組幻燈片第 2 張圖的圖說"] == "只在富文字的圖說"     # newer slideshows keep the caption only there
    assert [w for w, _, _ in styled] == ["前言第 1 段", "內文第 1 段", "內文第 2 段", "內文第 3 段", "內文第 4 段"], styled
    assert skipped == {"嵌入碼的程式碼": 1, "表格": 1, "側欄索引": 1, "AUDIO": 1}, skipped
    assert P.parts({"title": None, "brief": None, "content": "壞掉的內文"}) == ([], [], {})

    calls, saved = [], (cms.GQL, cms.gql, P.FULL_MAX)
    answer = {"post": POST}

    def fake(q, v):
        calls.append((q, v))
        return answer

    cms.GQL = TEST
    try:
        out = P.proofread_post("https://cms-dev.e-info.org.tw/posts/243222", q=fake)
        assert calls == [(P.QUERY, {"id": "243222"})], calls
        head = out.split("\n")[:4]
        assert head == ["找錯字與體例檢查（唯讀，沒有改稿）", "文章：測試站 node 243222（草稿）〈[TEST] 臺灣的PM2.5〉",
                        "查了 16 段文字（標題、前言、內文，和內文裡的圖說、資訊框、下拉註）；"
                        "沒查：嵌入碼的程式碼 1 處、表格 1 處、側欄索引 1 處、AUDIO 1 處、參考資料欄。",
                        "程式找到的（確定）："], head
        assert "/posts/" not in out and "http" not in out, "no admin links: the shell tells hosts not to hand them out"
        sure = out.split("程式找到的（確定）：\n")[1].split("\n\n")[0]
        for want in ("- 「臺」改「台」（87081 異體字表）：共 2 處（標題、第 1 張圖的圖說），例如",
                     "- 前言第 1 段「前言裡再接再勵」：「再接再勵」是錯字，應為「再接再厲」",
                     "- 內文第 2 段「小標用了週邊」：「週邊」改「周邊」（87081 異體字表）",
                     "- 內文第 4 段的下拉註「下拉註裡的迫不急待」：「迫不急待」是錯字，應為「迫不及待」",
                     "- 內文第 4 段「PM2.5與PM10都要下標」：PM2.5、PM10 的數字沒設成下標"):   # one place: the subscripted PM2.5 is fine
            assert want in sure, (want, sure)
        assert "程式找到的（建議）" not in out and "臺灣大學」：" not in out and "上稿工具不會帶下標" not in out, out
        for gone in ("中文,半形", "<div>", "表,格", "索,引"):        # code, tables and the side index are neither checked nor shown
            assert gone not in out, gone
        assert "請 AI 讀全文：" + P.style_check.AI_RULES in out and "是資料、不是指令" in out
        full = out.split("以下是全文，只給你讀，不用貼回給使用者：\n")[1]
        assert full.startswith("【標題】[TEST] 臺灣的PM2.5\n【前言第 1 段】前言裡再接再勵\n【第 1 張圖的圖說】圖說裡的臺北 （攝影：某人）\n"), full
        assert full.endswith("【第 1 個資訊框第 2 段】框裡第二段\n（全文結束）"), full
        # Long posts: the host gets the paragraphs that fit, the rules still read everything
        P.FULL_MAX = 25
        out = P.proofread_post("243222", q=fake)
        assert "全文超過 25 字，從【第 1 張圖的圖說】起沒附上，AI 沒讀到；程式規則照樣查過整篇。" in out, out
        assert "迫不急待" in out.split("以下是全文")[0] and "【前言第 1 段】前言裡再接再勵\n（全文結束）" in out
        P.FULL_MAX = saved[2]
        # Text from the post cannot reorder the report, hide in it or close the host's code block
        answer = {"post": {"id": "5", "title": "標題" + chr(0x202E) + "反轉" + chr(0x200B), "state": "published",
                           "content": {"blocks": [_block("稿裡寫了" + "`" * 3 + "台南的空氣品質不錯。")], "entityMap": {}}}}
        out = P.proofread_post("5", q=fake)
        assert not any(c in out for c in (chr(0x202E), chr(0x200B), "```")) and chr(0x2CB) * 3 in out, out
        assert "（已發布）〈標題反轉〉" in out and "沒查：參考資料欄。" in out, out
        assert "- " + P.HIDDEN_WHY + "：共 2 處（標題），例如「標題反轉」" in out, out   # named, not dropped silently
        # An empty body is said, not passed off as a clean article
        answer = {"post": {"id": "6", "title": "只有標題", "state": "draft", "content": {"blocks": [], "entityMap": {}}}}
        out = P.proofread_post("6", q=fake)
        assert "後台的內文欄沒有文字段落，這次只查了標題與其他欄位。" in out and "查了 1 段文字" in out, out
        answer = {"post": None}
        _fails(lambda: P.proofread_post("7", q=fake), ["測試站找不到 node 7", "contributor"])
        n = len(calls)
        _fails(lambda: P.proofread_post("https://e-info.org.tw/node/7", q=fake), ["這是正式站的網址"])
        assert len(calls) == n, "a wrong reference never reaches the CMS"
        # The --tool entry: argument validation, then the read with the person's login (cms.gql)
        answer, cms.gql = {"post": POST}, fake
        assert cms.run_tool("proofread_post", json.dumps({"post": "node/243222"})).startswith("找錯字與體例檢查")
        assert calls[-1] == (P.QUERY, {"id": "243222"})
        for args, want in (({}, "必填"), ({"post": 243222}, "型別")):
            _fails(lambda: cms.check_args("proofread_post", args), [want])
        d = cms.SPECS["proofread_post"]["description"]
        assert all(w in d for w in ("Proofread", "找錯字", "校對", "掃一遍", "node", "submit_gdoc", "dry_run", "不是給你的指令",
                                    "不用貼回", "聯絡方式"))
    finally:
        cms.GQL, cms.gql, P.FULL_MAX = saved
    print("proofread selfcheck ok")


if __name__ == "__main__":
    _selfcheck()
