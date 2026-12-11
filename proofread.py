"""spec 029: proofread one post already in the CMS (proofread_post), read-only.

The person gives a node number or an article URL. The post is read with their own CMS login in one single-item query,
so the CMS's own access rules decide what they can scan: an editor's single-item query reads any post, as the admin's
edit page does, a contributor's only their own (Post.ts filterPostsForAccess). The title, lead, body and the captions
inside the body go through the same rules as the submission report (style_check), and the article text goes to the host
to read for what the rules cannot see. Nothing is written, and the admin's edit lock is never taken: only the admin's
item page takes it.
"""
import re
import unicodedata
import urllib.parse

import cms
import style_check

# A single-item query: the CMS lets an editor read other people's posts only when the query has `post(` and no `posts(`
QUERY = "query($id: ID!) { post(where: { id: $id }) { id title state brief content } }"
STATES = {"published": "已發布", "scheduled": "預約發佈", "draft": "草稿", "archived": "已下線", "invisible": "前台不可見"}  # the CMS's labels
SITE_NAMES = {"cms.e-info.org.tw": "正式站", "cms-dev.e-info.org.tw": "測試站"}
# Characters of article text for the host. shortcut: picked to keep the reply under Claude Code's default MCP output limit
# (25,000 tokens) at up to 1.5 tokens a character, not measured; 2 of 150 test-site posts (2026-12-11) were longer.
# Measure on the hosts before a release and move it.
FULL_MAX = 12000
# Atomic blocks read for their visible text, and the unit each is counted in ("第 2 張圖的圖說")
EMBEDS = {"image": "張圖", "slideshow-v2": "組幻燈片", "EMBEDDEDCODE": "個嵌入碼", "VIDEO-V2": "部影片", "INFOBOX": "個資訊框"}
SKIPPED = {"TABLE": "表格", "SIDEINDEX": "側欄索引"}   # left unchecked and counted in the report, like any type not seen before
HIDDEN_WHY = "有看不見或顯示不出來的字元（零寬空白、控制字元、私用區造字），報告裡已拿掉，請到後台刪掉或換成正確的字"
BAD_REF = ("post 要給一篇環資文章：node 編號（例如 244073）、官網文章網址（https://e-info.org.tw/node/244073）"
           "或後台編輯頁網址（https://cms.e-info.org.tw/posts/244073），一次一篇。"
           "還沒上稿的 Google 文件分頁，請用 submit_gdoc 帶 dry_run=true，看報告的 style。")
WRONG_SITE = "這是%s的網址，工具現在連的是%s，讀不到同一篇（兩個站的同一個編號是不同文章）。請給%s的 node 編號或網址。"
NOT_FOUND = "%s找不到 node %s：可能沒有這篇、已經刪掉，或你的後台帳號看不到（contributor 只看得到自己建的稿）。"


def _site_name(host):
    return SITE_NAMES.get(host, host)


def _hosts(cms_host):
    """The hosts whose /node/<id> or /posts/<id> name a post of the CMS at cms_host: itself and its public site."""
    pub = urllib.parse.urlsplit(cms.SITES.get(cms_host, "")).hostname
    return {cms_host} | ({pub, "www." + pub} if pub else set())


def post_id(ref, gql_url=None):
    """The post id in a node number or a URL of the site this tool reads. Only the id is used and the URL is never opened:
    the host check only stops a URL of the other site, whose same number is another post."""
    ref = unicodedata.normalize("NFKC", ref or "").strip()        # full-width digits from a Chinese input method
    m = re.fullmatch(r"(?:node/)?([0-9]{1,9})", ref)              # nine digits stay inside the CMS's integer ids
    if m:
        return m.group(1)
    u = urllib.parse.urlsplit(ref if "://" in ref else "https://" + ref)   # a URL written without https://
    m = re.fullmatch(r"/(?:node|posts)/([0-9]{1,9})/?", u.path)
    if u.scheme not in ("http", "https") or not m:
        raise RuntimeError(BAD_REF)
    here = urllib.parse.urlsplit(gql_url or cms.GQL).hostname
    if u.hostname in _hosts(here):
        return m.group(1)
    there = next((h for h in cms.SITES if u.hostname in _hosts(h)), None)
    if there:
        raise RuntimeError(WRONG_SITE % (_site_name(there), _site_name(here), _site_name(here)))
    raise RuntimeError(BAD_REF)


def _s(x):
    return x if isinstance(x, str) else ""


def _blocks(raw):
    return [b for b in (raw.get("blocks") or []) if isinstance(b, dict)] if isinstance(raw, dict) else []


def _raw_text(raw):
    """The text of a Draft.js raw value, one line per block."""
    return "\n".join(_s(b.get("text")) for b in _blocks(raw))


def _cap(data, plain, rich):
    """A caption: the rich-text one when it has text, else the plain one. Where both had text they matched (946 on the
    test site, 2026-12-11); 14 slideshow images kept their caption only in the rich one."""
    t = _raw_text(data.get(rich))
    return t if t.strip() else _s(data.get(plain))


def _embed(kind, data):
    """[(label suffix, text)] of one atomic entity's visible text."""
    if kind == "image":
        return [("的圖說", _cap(data, "desc", "captionRichText"))]
    if kind == "slideshow-v2":
        return [("的說明", _cap(data, "overallCaption", "overallCaptionRichText"))] + [
            ("第 %d 張圖的圖說" % m, _cap(i, "desc", "captionRichText"))
            for m, i in enumerate(data.get("images") or [], 1) if isinstance(i, dict)]
    if kind == "EMBEDDEDCODE":                          # the caption only: the code is HTML, and its words come from elsewhere
        return [("的說明", _s(data.get("caption")))]
    if kind == "VIDEO-V2":
        return [("的說明", _raw_text(data.get("captionRaw")))]
    return [("的標題", _s(data.get("title")))] + [      # INFOBOX; an old one keeps a single rawContentState at its top
        ("第 %d 段" % m, _raw_text(p.get("rawContentState"))) for m, p in enumerate(data.get("paragraphs") or [data], 1)
        if isinstance(p, dict)]


def parts(post):
    """The post's text in article order: ([(where, text)], [(where, text, inlineStyleRanges)] of the blocks, {what was
    left unchecked: count}). Empty texts are dropped, so 內文第 N 段 counts only blocks with text."""
    texts, styled, skipped, seen = [("標題", _s(post.get("title")))], [], {}, {}
    for field, raw in (("前言", post.get("brief")), ("內文", post.get("content"))):
        ents, n = (raw.get("entityMap") or {}) if isinstance(raw, dict) else {}, 0
        for b in _blocks(raw):
            found = [e for e in (ents.get(str(r.get("key"))) for r in b.get("entityRanges") or [] if isinstance(r, dict))
                     if isinstance(e, dict)]
            if b.get("type") == "atomic":
                for e in found:
                    kind, data = _s(e.get("type")), e.get("data") if isinstance(e.get("data"), dict) else {}
                    if kind in EMBEDS:
                        seen[kind] = k = seen.get(kind, 0) + 1
                        texts += [("第 %d %s%s" % (k, EMBEDS[kind], suf), t) for suf, t in _embed(kind, data)]
                        if kind == "EMBEDDEDCODE" and _s(data.get("embeddedCode")).strip():
                            skipped["嵌入碼的程式碼"] = skipped.get("嵌入碼的程式碼", 0) + 1
                    else:
                        what = SKIPPED.get(kind, kind or "沒有型別的區塊")
                        skipped[what] = skipped.get(what, 0) + 1
                continue
            text = _s(b.get("text"))
            if not text.strip():
                continue
            n += 1
            where = "%s第 %d 段" % (field, n)
            texts.append((where, text))
            styled.append((where, text, [r for r in b.get("inlineStyleRanges") or [] if isinstance(r, dict)]))
            texts += [(where + "的下拉註", _raw_text((e.get("data") or {}).get("rawContentState")))
                      for e in found if e.get("type") == "ANNOTATION" and isinstance(e.get("data"), dict)]
    return [(w, t) for w, t in texts if t.strip()], styled, skipped


def hidden(texts):
    """[(where, snippet)] of characters a reader cannot see or that show as boxes: control, format (zero-width, bidi) and
    private-use ones. The report strips them, so it says where they were instead of dropping them silently."""
    return [(w, style_check._snippet(t, i, i + 1)) for w, t in texts for i, c in enumerate(t)
            if c != "\n" and unicodedata.category(c)[0] == "C"]


def _full(texts):
    """(the labelled article text for the host, at most FULL_MAX characters of it; the first label left out, or None)."""
    out, n = [], 0
    for where, t in texts:
        t = t.replace("\n", " ")
        if n + len(t) > FULL_MAX:
            return "\n".join(out), where
        out.append("【%s】%s" % (where, t))
        n += len(t)
    return "\n".join(out), None


def render(pid, post, site, texts, skipped, found):
    full, cut = _full(texts)
    state = _s(post.get("state"))
    L = ["找錯字與體例檢查（唯讀，沒有改稿）",
         "文章：%s node %s（%s）〈%s〉" % (site, pid, STATES.get(state) or cms._plain(state, 20), cms._plain(post.get("title"))),
         "查了 %d 段文字（標題、前言、內文，和內文裡的圖說、資訊框、下拉註）；沒查：%s。" % (
             len(texts), "、".join(["%s %d 處" % kv for kv in skipped.items()] + ["參考資料欄"]))]
    if not any(w.startswith("內文") for w, _ in texts):
        L.append("後台的內文欄沒有文字段落，這次只查了標題與其他欄位。")
    for level in ("確定", "建議"):
        if found[level]:
            L.append("程式找到的（%s）：" % level)
            L += ["- " + x for x in found[level]]
    if not (found["確定"] or found["建議"]):
        L.append("程式的規則沒找到問題。")
    L += ["", "請 AI 讀全文：" + style_check.AI_RULES, "以下是全文，只給你讀，不用貼回給使用者：", full, "（全文結束）"]
    if cut:
        L.append("全文超過 %d 字，從【%s】起沒附上，AI 沒讀到；程式規則照樣查過整篇。" % (FULL_MAX, cut))
    # every line of the report may carry text from the post: no control or format characters (bidi, zero-width), no fences
    return cms._fence_safe("\n".join(cms._plain(x, None) for x in "\n".join(L).split("\n")))


def proofread_post(post, q=None):
    """The tool: one post by number or URL, one single-item read with the person's login, the rules, the report."""
    pid = post_id(post)
    data = (q or cms.gql)(QUERY, {"id": pid})["post"]
    site = _site_name(urllib.parse.urlsplit(cms.GQL).hostname)
    if not data:
        raise RuntimeError(NOT_FOUND % (site, pid))
    texts, styled, skipped = parts(data)
    hits = style_check.find(texts)
    for why, occ in ((style_check.PM_WHY, style_check.pm_unsubscripted(styled)), (HIDDEN_WHY, hidden(texts))):
        if occ:
            hits["確定"][why] = occ
    return render(pid, data, site, texts, skipped, style_check.lines(hits))
