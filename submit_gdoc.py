"""Google Doc (one tab of the submission folder) -> CMS draft.

Only the input side changes: after reading the document, image upload, Draft.js assembly, draft creation and the similar-image report all go through `einfo_submit.submit_parsed`. Text is carried verbatim, with no model in between.
Credentials for reading the document: each person authorizes with their own e-info account; the shell (`mcpb/submit/gdoc_auth.mjs`) exchanges for an access token and passes it in through `GDOC_ACCESS_TOKEN`
and `GDOC_ACCOUNT` (the authorized account's email, which error messages print). Before reading, it checks parent folders upward and allows only documents under the "1-1" submission folder (`check_folder`).

    python submit_gdoc.py <document URL (must include tab=)>   # parse + submit (state hard-coded to draft, [TEST] added automatically on the test site)
    python submit_gdoc.py <document URL> --dry-run             # read the document only, no writes, print the report
    python submit_gdoc.py --selfcheck                          # no network

When a tab has no title label, parsing falls back (`parse_loose`): the leading edit-log block is skipped, the first single-line paragraph is the title (short lines right after it are candidate titles),
an all-bold, heading-style or otherwise unmarked single-line paragraph is a subheading, the paragraph under an image is its caption, and every guess is listed in the report's warnings.

The access token always comes from outside (`GDOC_ACCESS_TOKEN`, with `GDOC_ACCOUNT` for messages): the shell passes the
per-person one, and a developer running the source passes their own. There is no service-account fallback.
"""
import ipaddress
import json
import os
import re
import sys
import time
from urllib.parse import quote, urlsplit, urlunsplit

import gdoc_originals
import einfo_submit as sd

DOCS = "https://docs.googleapis.com/v1/documents/"
DRIVE = "https://www.googleapis.com/drive/v3/files/"
# Read only documents under "1/報導" (spec 021; the "1-1" submission folder is one of its sub-folders): per-person authorization sees all of that person's
# documents, and Google's OAuth has no folder-limited scope, so the check walks upward before reading. Both ids are hard-coded here (the binary is
# signature-protected), so changing a folder only needs a new binary. Section, category and author come from the folders only inside 1-1 (spec 019).
SUBMISSION_FOLDER = "1hLHqRPwVFs-UgNHz93ze20pFc04G45fd"     # 1-1 交稿區
REPORT_FOLDER = "1oGfGSAipWVKetg0GjHuCwXDtK3IcBIPU"         # 1/報導
OUTSIDE = ("這份文件不在「1/報導」底下（裡面有 1-1 交稿區、1-11編輯、1-12 記者、1-13 專題與系列報導）：工具只讀這裡面的稿子。"
           "請確認網址是那一篇的分頁，或把稿子移進去再試。")
AUTH_EXPIRED = "讀 Google 文件的授權失效了：請叫 gdoc_login 重新授權。"
NO_TOKEN = "這個程式不自己換權杖：請經 MCP 工具 submit_gdoc 呼叫（殼會傳 GDOC_ACCESS_TOKEN 進來），開發時自己傳權杖。"
NO_SCOPE = ("Google 拒絕讀這份文件的檔案資訊（403）：多半是授權時少勾了「看雲端硬碟檔案資訊」。"
            "請叫 gdoc_login 重新授權、兩個權限都勾；還是這樣請找負責的同事。")
NO_DRIVE_SCOPE = ("還沒有授權工具從 Google 雲端硬碟下載檔案，找不到交稿區裡的原圖（文件裡的圖長邊只有 2048 px）。"
                  "這次先不上稿，沒有建任何草稿。請叫 gdoc_login 重新授權、五個權限都勾，授權好再上稿；"
                  "如果使用者說「照文件裡的圖上」，就再叫一次這支，並把 doc_images 設為 true。")
# Conventions of the submission folder: title candidates follow the title label, and the internal-link line is not published
TITLE_LABEL = re.compile(r"^標題[:：]\s*")
SOURCE_LINE = ("新聞資料來源",)
HERO_MARK = re.compile(r"^(?:首圖|代表圖|頭圖|主圖|封面圖)\s*\*?\s*[:：]?$")                       # in the title area: the picture under this line is the hero image
BODY_MARK = re.compile(r"^(?:本文|正文|內文)\s*\*?\s*[:：]?$")        # in the title area: the body starts after this line ("內文開始" is an older label, read as a note)
# A caption's source address, written as its own paragraph under the caption or as the last line of the caption paragraph (#107).
# "來源：URL" (the source name is itself an address) is not in these: the tool does not guess where to hang that link
SOURCE_URL_LINE = re.compile(r"^(?:圖片|資料)?來源(?:網址|連結)\s*[:：]\s*(https?://\S+)$")
SOURCE_URL_TAIL = re.compile(r"\s*(?:圖片|資料)?來源(?:網址|連結)\s*[:：]\s*(https?://\S+)\s*$")
BARE_SOURCE_URL = re.compile(r"^(?:圖片|資料)?來源\s*[:：]\s*https?://\S+$")
ORIG_MARK = re.compile(r"[（(]原標[）)]")
SUBHEAD = ("＃", "#")
# Leading annotation lines used by the fallback parse (not part of the body), and the two fields after an image in the reader-friendly layout
META = re.compile(r"^(文|放在其他欄位)[:：]")
NAME = re.compile(r"^檔名\s*[:：]\s*")
EXPLAIN = re.compile(r"^說明\s*[:：]")      # a caption label only where an image just came before it; elsewhere such a paragraph is body text
CAP = re.compile(r"^(?:(?:圖說|圖片說明)\s*[:：]\s*)+")      # "圖說：圖說：" typed twice is one label
# New submission-folder layout: guide and edit-log sections up front, then "【圖片】（file name）" and "【圖說】caption" lines under each image
GUIDE = re.compile(r"^\d{0,2}\s*(?:外電|專欄)?(使用守則|編輯紀錄)\s*(?:[:：]|$)")      # "3編輯紀錄：" (list number glued on), "外電編輯紀錄" with no colon
MARK = re.compile(r"^【(圖片|檔名|圖說)】\s*(.*)$")      # 【檔名】 is how some reporters write 【圖片】
LABEL_AT = re.compile(r"【(?:圖片|檔名|圖說)】")
# Loose parse, guessing structure without markers. A "single line" is one paragraph that reads like a heading: short, no sentence stop, not a label, caption, byline or link.
ONE_LINE_MAX, TITLE_MAX = 30, 60
NOT_HEAD_START = re.compile(r"^(?:[（(【「『\[<{]|圖說|圖片說明|圖\s*\d*\s*[：:︰／/｜|]|圖片[：:︰]|攝影|圖片來源|資料來源|來源|提供|註[：:]|備註|編按|\d{1,2}[.．、)）]\s*\S)")
FILE_LIKE = re.compile(r"\.(?:jpe?g|png|gif|webp)$|^\d{6,8}[_\- ]|^\d{4}\s*年(?:\s*\d{1,2}\s*月)?$|^[A-Za-z]+_\d+", re.I)      # file names and bare dates are not headings
LABEL_LINE = re.compile(r"^[^\s，。、：:]{1,6}\s*\*?\s*[:：]")                            # "label: value" (副標：、合併一版：、文：某某 ...)
LABEL_ONLY = re.compile(r"^(?:[^\s，。、：:]{1,8}\s*\*?\s*[:：]|(?:ID|訊頭|代表圖|大標|本文\*?開始|正文\*?開始|內文\*?開始)\s*\*?\s*(?:[（(][^）)]*[）)])?)\s*$")   # a label with nothing after it
BYLINE = re.compile(r"^(?:特約|實習)?(?:採訪)?(?:記者|採訪|編譯|編輯|撰文|撰稿|審校|文|圖)\s*[／/：:—－-]|(?:記者|採訪|編譯|特約).{0,14}(?:報導|採訪|編譯)\s*$|(?:編譯|審校)\s*[；;]|審校\s*$|^環境資訊中心|^https?://\S+$")
START_MARK = re.compile(r"^(?:本文|正文|內文)\s*\*?\s*開始\s*[:：]?$")
VALUE_LABEL = re.compile(r"^(?:ID|訊頭|代表圖)\s*\*?\s*[:：]?\s*$")                    # labels whose value is the next line (a byline, a file name); not the title
TITLE_WORD = re.compile(r"^標題\s*\*?\s*$")                                    # a bare "標題" label, read as a label only once other labels (訊頭 ...) were seen
BIG_LABEL = re.compile(r"^大標\s*\*?\s*(?:[:：]|[（(][^）)]*[）)])?\s*$")      # "main title" label of the older template: the title is the paragraph after it
TITLE_PREFIX = re.compile(r"^(?:(?:確認大標|大標|原標?|改標?)\s*\*?\s*(?:[:：]|[（(][^）)]*[）)])|(?:確認大標|大標|標題)\s*\*?(?=[\s\v]|$)|\d{1,2}(?:-\d{1,2})?[.．、](?!\d))[\s\v]*")   # a label or list number glued to the title line
GUIDE_NUM = re.compile(r"^[2-9][.．、]\s*\S")                                  # items 2-5 of the numbered usage guide, written after the edit-log table
LEAD_SKIP = re.compile(r"^上傳照片區|^原稿\s*[&＆]")                                   # template instruction lines before the title
EDITLOG_ITEM = re.compile(r"^(?:刊登|編輯上稿完成|上稿完成|記者與編輯最終確認|主編確認|編輯完成|記者交稿|外部審校|審校完成|寫手交稿|確認好圖|作者確認)")   # the edit log's bullets, when its heading is missing
URL_IN = re.compile(r"https?://|www\.")
REFS = ("參考資料", "參考文獻", "延伸閱讀", "資料來源")                                     # after one of these headings nothing is guessed: a guessed subheading would end the references range


def _unparen(s):
    """Strip one outer pair of brackets, only when the first bracket closes at the very end: "（甲）與（乙）" is left alone."""
    if len(s) > 1 and s[0] in "（(" and s[-1] in "）)":
        d = 0
        for k, c in enumerate(s):
            d += (c in "（(") - (c in "）)")
            if d == 0 and k < len(s) - 1:
                return s
        return s[1:-1].strip()
    return s
CAP_IN = re.compile(r"(?:圖說|圖片說明)\s*[:：]")      # "file name: X caption: Y" written on one line
SENTENCE = re.compile(r"[，。！？；\v\n]|https?://|www\.")     # what a bare file name never holds: a sentence stop, a line break, a web address


# ---------- Reading the document (network) ----------
def parse_url(url):
    """Document URL -> (doc_id, tab_id). A missing tab= is an error: a submission folder holds many articles, and which one is meant is never guessed."""
    m = re.search(r"/document/d/([A-Za-z0-9_-]+)", url)
    if not m:
        raise RuntimeError("看不出這是 Google 文件的網址：%s" % url)
    t = re.search(r"[?&#]tab=(t\.[A-Za-z0-9_-]+)", url)
    if not t:
        raise RuntimeError("網址沒有指定分頁（tab=）。交稿區一篇一個分頁，請在那一篇的分頁上複製網址再給我。")
    return m.group(1), t.group(1)


def unreadable(status, account):
    return ("讀不到這份文件（%s）：%s看不到它。請確認網址是交稿區那一篇的分頁，而且這個帳號有權限看。"
            % (status, account + " " if account else ""))


def check_folder(doc_id, headers, account, roots=(SUBMISSION_FOLDER, REPORT_FOLDER), limit=40):
    """Walk up from the document through parent folders (Drive file metadata only); if some level's parents include one of the roots, allow it, and if the top is reached without finding one, block.
    Level by level, a document inside 1-1 meets SUBMISSION_FOLDER before REPORT_FOLDER (its parent).
    If an upper folder cannot be seen, try another path; at most limit files are checked (which also stops folders pointing at each other). A block never lists folder names.
    Returns (folder-name chain from the submission folder's child down to the document's parent, the document's Drive file name), for spec 019;
    the chain is empty for a document outside 1-1, so no section, category or author is planned for it."""
    import httpx
    todo, seen, names, down = [doc_id], set(), {}, {}      # down[p] = the item we came from when we reached p

    while todo and len(seen) < limit:
        cur = todo.pop(0)
        if cur in seen:
            continue
        seen.add(cur)
        r = httpx.get(DRIVE + cur, params={"fields": "id,name,parents", "supportsAllDrives": "true"}, headers=headers, timeout=30)
        if r.status_code == 401:
            raise RuntimeError(AUTH_EXPIRED)
        if r.status_code != 200:
            if cur == doc_id:                     # the document itself cannot be seen
                raise RuntimeError(NO_SCOPE if r.status_code == 403 else unreadable(r.status_code, account))
            continue
        body = r.json()
        names[cur] = body.get("name") or ""
        parents = body.get("parents") or []
        hit = next((f for f in roots if f in parents), None)
        if hit:
            chain = []
            while cur != doc_id:
                chain.append(names[cur])
                cur = down[cur]
            return (chain if hit == SUBMISSION_FOLDER else []), names[doc_id]
        for p in parents:
            if p not in seen:
                down.setdefault(p, cur)
                todo.append(p)
    raise RuntimeError(OUTSIDE)


# ---------- spec 019: section, categories and byline from where the document sits ----------
# Top folder (child of the submission folder) -> (大分類, [中分類], byline field for a document directly in it, or None). A row is one line to change.
TOP_FOLDERS = {"1_台灣新聞": ("時事新聞", ["台灣新聞"], None), "2_國際新聞": ("時事新聞", ["國際新聞"], "translators"),
               "4_專欄": ("專欄", [], "writers"), "5_副刊": ("副刊", [], None)}
# Folders under 1_台灣新聞 whose document name is the person; any other "<X>交稿區" folder is the person X itself.
TW_DOC_FOLDERS = {"編輯交稿區": "reporters", "外稿交稿區": "stringers"}
BYLINE_LABEL = {"reporters": "記者", "stringers": "特約記者", "translators": "編譯", "writers": "文", "reviewers": "審校", "sources": "稿源"}
_LEAD = re.compile(r"^\d{4}(?:年\d{1,2}月|\d{1,3})?[\s_]*")           # 2026, 2026年3月, 202603, 2026012
_NOTE = re.compile(r"[(（][^)）]*[)）]")
# The byline at the top of the body (12-11): label -> author field. "文" (and 撰文, 撰稿, 作者) is decided in byline_plan: the
# folder's field when it names the folder's person, 記者 for an in-house report, else 文, never 編譯. 整理 and 採訪 have no field.
BODY_ROLES = {"特約記者": "stringers", "實習記者": "reporters", "記者": "reporters", "編譯": "translators", "翻譯": "translators",
              "審校": "reviewers", "稿源": "sources", "撰文": "文", "撰稿": "文", "作者": "文", "文": "文", "整理": None, "採訪": None}
_ROLES = "|".join(sorted(BODY_ROLES, key=len, reverse=True))          # longest first: 特約記者 before 記者
ROLE_FIRST = re.compile(r"(%s)\s*[／/：:]\s*(.*)" % _ROLES)           # 文／某某, 編譯：某某
ROLE_LAST = re.compile(r"(.+?)\s*(編譯|翻譯|審校|採訪|整理)")         # 王小明 編譯: the international desk's order, read only on a line cut by "；"
# 編譯：甲；審校：乙, 編譯：甲／審校：乙 and 乙 審校  稿源：丙
BYLINE_CUT = re.compile(r"\s*[；;]\s*|\s*[／/]\s*(?=(?:%s)\s*[／/：:])|\s+(?=(?:%s)\s*[／/：:])" % (_ROLES, _ROLES))
COLUMN_HEAD = re.compile(r"^\d{0,2}\s*專欄(?:使用守則|編輯紀錄)")


def _clean(name):
    return _NOTE.sub("", _LEAD.sub("", name.strip())).strip().removesuffix("交稿區").strip()


def _is_name(n):
    if re.search(r"[A-Za-z]", n):
        return re.fullmatch(r"[A-Za-z][A-Za-z .'’\-]{0,39}", n) is not None
    return re.fullmatch(r"[^\W\d_]{2,6}|[^\W\d_]+(?:[·‧・][^\W\d_]+)+", n) is not None


def _person(label, n):
    """One name as written in a byline -> (label, the name to look up): no brackets, no 環境資訊中心 in front, a title in front
    (特約記者 某某) becomes the label, a job title after a space is dropped."""
    n = re.sub(r"\s*[（(].*", "", n)                                # an unclosed bracket as well
    n = re.sub(r"^環境資訊中心\s*|\s*(?:綜合外電|報導)$", "", n.strip())
    m = re.fullmatch(r"(特約記者|實習記者|記者)\s*(.+)", n)        # 文／環境資訊中心 特約記者 某某
    if m:
        label, n = m.groups()
    first = n.split()[0] if " " in n else ""
    if first and not _is_name(n) and _is_name(first) and not re.search(r"[A-Za-z]", first):
        n = first                                                  # 某某 某某協會理事長
    return label, n


def read_byline(line):
    """One byline line -> [(label, name as written)], or None when no part of it has a byline label with something after it
    (a bare 審校： is a blank to fill in). Parts without a label (環境資訊中心綜合外電, 轉載自……) are left out; so are the outlet
    after a slash and a link. Whether a name reads as one is byline_plan's call."""
    parts, signed = BYLINE_CUT.split(line.strip()), []
    for part in parts:
        m = ROLE_FIRST.fullmatch(part)
        if m:
            label, names = m.groups()
        elif len(parts) > 1 and (m := ROLE_LAST.fullmatch(part)):
            names, label = m.groups()
        else:
            continue
        names = re.split(r"\s*[／/]\s*", re.sub(r"https?://\S*", "", names))[0]      # 某某／環境資訊中心 報導
        signed += [p for p in (_person(label, x) for x in re.split(r"\s*[、,]\s*", _NOTE.sub("", names))) if p[1]]
    return signed or None


def _opening(dtab, tab_title):
    """The top of a tab (its first 25 paragraphs, up to the first image): (the first byline line there or None, whether the tab is a
    column: its title or a template heading says 專欄)."""
    line, column, n = None, "專欄" in tab_title, 0
    for el in dtab["body"]["content"]:
        par = el.get("paragraph")
        if par is None:
            continue
        if n >= 25 or any(k == "img" for k, _, _ in _pieces(par)):
            break
        for text in filter(None, (x.strip() for x in _text(par).split("\v"))):
            n += 1
            column = column or bool(COLUMN_HEAD.match(text))
            if line is None and len(text) <= 120 and read_byline(text):
                line = text
    return line, column


def byline_plan(chain, doc_name, line=None, column=False):
    """chain: folder names from the submission folder's child down to the document's parent; line: the byline at the top of the
    tab; column: the tab says it is a column. Returns None (touch nothing) or {"section", "categories", "people": [(field, name)],
    "notes", "warnings"}, plus "line" when every name on the byline line was read into a field, so the line may leave the body. A
    byline in the body goes first; outside the international desk one that does not name the folder's person attaches no author,
    and says so in warnings. Without a byline in the body the folder's person is used, as before."""
    row = TOP_FOLDERS.get(chain[0]) if chain else None
    if not row:
        return None
    section, cats, field = row
    plan = {"section": section, "categories": list(cats), "people": [], "notes": [], "warnings": []}
    name = None
    if chain[0] == "1_台灣新聞":
        if len(chain) > 1 and chain[1] in TW_DOC_FOLDERS:
            field, name = TW_DOC_FOLDERS[chain[1]], _clean(doc_name)
        elif len(chain) > 1 and _NOTE.sub("", chain[1]).strip().endswith("交稿區"):
            field, name = "reporters", _clean(chain[1])
    elif chain[0] == "4_專欄" and "專欄" in doc_name:
        plan["categories"] = [c for c in [_clean(doc_name.split("專欄")[0])] if c]
    elif column and chain[0] == "2_國際新聞":     # a column kept in an international-desk document, which is its editor's: not 編譯, not that person
        plan["section"], plan["categories"] = "專欄", []
        plan["notes"].append("分頁標了專欄，大分類掛專欄，專欄名稱（中分類）請到後台選")
    elif field:                                   # e.g. 5_副刊 has none: the section only, the editor picks the rest
        name = _clean(doc_name)
    if name and not re.fullmatch(r"[^\W_]+", name):
        plan["notes"].append("「%s」看起來不是單一人名，沒有挑作者" % doc_name)
        name = None
    written = (read_byline(line) if line else None) or []
    signed = [(label, who) for label, who in written if who != "某某"]        # the template's stand-in: nobody signed yet
    names = [who for label, who in signed if BODY_ROLES[label] != "sources"]      # a source is an outlet, not who signed
    own = bool(name) and any(w.endswith(name) for w in names)
    if names and name and not own and chain[0] != "2_國際新聞":     # an international-desk document gathers other people's translations
        plan["warnings"].append("內文開頭署名「%s」，跟交稿區的「%s」對不上，沒有掛作者，請到後台確認" % (line, name))
        return plan
    people, notes = [], ["內文署名還是模板的「某某」，沒有用"] if len(signed) < len(written) else []
    for label, who in signed:
        f = BODY_ROLES[label]
        if not (_is_name(who) or f == "sources" and len(who) <= 30 and not SENTENCE.search(who)):    # an outlet's name may be long
            notes.append("內文署名「%s」看不出人名，沒有掛" % who[:20])
            continue
        if f == "文":       # in the folder person's own byline 文 keeps the folder's 記者 or 特約記者; an in-house report is a reporter's
            f = field if own and field in ("reporters", "stringers", "writers") else "reporters" if line.rstrip().endswith("報導") else "writers"
        if f:
            people.append((f, who))
        else:
            notes.append("「%s：%s」後台沒有對應的作者欄位，沒有掛" % (label, who))
    plan["people"] = list(dict.fromkeys(people)) if names or not name else [(field, name)] + people   # nobody signed: the folder's person
    plan["notes"] += notes
    if names and people and not notes:            # the authors come from the line alone: once they are attached it may leave the body
        plan["line"] = line
    return plan


def fetch(url):
    """Returns (document JSON, tab id, (folder chain, Drive file name)). First check whether it is in the submission folder and read the content only once allowed; when it cannot be read, explain the cause in plain words."""
    import httpx
    doc_id, tab_id = parse_url(url)
    # The access token and authorized account the shell obtained (or a developer passed in); this program never gets one itself
    token, account = os.environ.get("GDOC_ACCESS_TOKEN"), os.environ.get("GDOC_ACCOUNT", "")
    if not token:
        raise RuntimeError(NO_TOKEN)
    headers = {"Authorization": "Bearer " + token}
    where = check_folder(doc_id, headers, account)
    r = httpx.get(DOCS + doc_id, params={"includeTabsContent": "true"}, timeout=60, headers=headers)
    if r.status_code == 401:
        raise RuntimeError(AUTH_EXPIRED)
    if r.status_code in (403, 404):
        raise RuntimeError(unreadable(r.status_code, account))
    r.raise_for_status()
    return r.json(), tab_id, where


def _tabs(tabs):
    for t in tabs:
        yield t
        yield from _tabs(t.get("childTabs", []))


# ---------- Parsing (pure functions, no network) ----------
# ---------- Inline ranges: links and italics ----------
# A span is (start, end, kind, value) counted in code points (Python len, not Docs' UTF-16 startIndex, which Draft.js does not use).
# Kinds that reach the draft: "link" (value = checked URL) and "italic" (True). While a paragraph is being read it also carries
# "bad" (a link that failed the check or points inside the document) and "holder" (a stand-in for an empty smart chip), so the notes
# can be written once the paragraph's fate is known: only a body paragraph carries links, any other one just reports what it left behind.
URL_SAFE = ":/?#[]@!$&'()*+,;=%"
HOST_LDH = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)*[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.?", re.I)   # letters, digits, hyphens; a trailing dot is allowed
LINK_HOLDER, PERSON_HOLDER = "【連結】", "【人物】"      # stand-ins so a smart chip with no text never vanishes
GOOGLE_HOSTS = ("docs.google.com", "drive.google.com")
FOLDER_LINK = re.compile(r"drive\.google\.com/drive/(?:[\w-]+/){0,3}folders/([\w-]{20,})")    # .../drive/folders/<id>, also /u/1/ and /mobile/


class _Warnings(list):
    """A warning list whose repeated notes collapse into one line carrying a count.
    note(template, *args): "{n}" in the template takes the count, then the args fill the "%s" slots, so text from the document
    (which may itself contain "{n}") is never touched. A template without "{n}" gets "（共 N 處）" appended once it repeats."""
    def __init__(self, *a):
        super().__init__(*a)
        self.n = {}

    def note(self, tmpl, *args):
        def line(c):
            s = tmpl.replace("{n}", str(c)) % args
            return s + "（共 %d 處）" % c if c > 1 and "{n}" not in tmpl else s
        c = self.n[(tmpl, args)] = self.n.get((tmpl, args), 0) + 1
        if c == 1:
            self.append(line(1))
        else:
            self[self.index(line(c - 1))] = line(c)


def _sub(text, spans, a, b, warn):
    """text[a:b] with the spans shifted to match. A span that crosses a cut is dropped whole and reported, never cut in half.
    Every cut of a paragraph goes through this helper (only _trim, which removes nothing but whitespace, clips instead)."""
    out = []
    for s, e, k, v in spans:
        if e <= a or s >= b:
            continue
        if s >= a and e <= b:
            out.append((s - a, e - a, k, v))
        elif k in ("holder", "underline"):          # markers that never reach the draft: clip instead of reporting
            out.append((max(s, a) - a, min(e, b) - a, k, v))
        else:
            warn.note("「%s」的%s樣式跨過切點，整個拿掉", text[s:e].strip()[:20], "斜體" if k == "italic" else "連結")
    return text[a:b], out


def _trim(text, spans):
    if not text.strip():
        return "", []
    a, b = len(text) - len(text.lstrip()), len(text.rstrip())
    return text[a:b], [(max(s, a) - a, min(e, b) - a, k, v) for s, e, k, v in spans if max(s, a) < min(e, b)]


def _merge(spans):
    """Join touching link spans with the same URL and touching italics (a link cut by italics comes from several runs)."""
    out = []
    for sp in sorted(spans, key=lambda x: (x[2], str(x[3]), x[0])):
        if out and sp[2] in ("link", "italic", "bad", "underline") and out[-1][2:] == sp[2:] and out[-1][1] >= sp[0]:
            out[-1] = (out[-1][0], max(out[-1][1], sp[1]), sp[2], sp[3])
        else:
            out.append(sp)
    return sorted(out, key=lambda x: x[:2])


def _href(url):
    """Checked, normalized URL or None. The checks start on the raw string, because urlsplit silently drops tabs and newlines:
    reject control characters, space, DEL, backslash, quotes and angle brackets. Then only http(s) with a real host and no userinfo
    (`https://good@evil.example/` shows one host and goes to another); the scheme and host are lowercased, a non-ASCII host goes through
    IDNA, and only the path, query and fragment are percent-encoded."""
    if not url or any(ord(c) <= 0x20 or ord(c) == 0x7f or c in '\\"\'<>' for c in url):
        return None
    try:
        u = urlsplit(url)
        port = u.port
    except ValueError:
        return None
    host = u.hostname
    if u.scheme.lower() not in ("http", "https") or not host or u.username is not None or u.password is not None:
        return None
    if any(c in host for c in "ßς‌‍"):    # IDNA2003 (the only codec here) maps these differently from browsers (UTS46)
        return None
    try:
        host = host.encode("idna").decode("ascii")
    except UnicodeError:
        return None
    # IDNA's nameprep folds fullwidth characters back into ASCII (＂ to ", ＠ to @, ／ to /) after the raw-string check above,
    # so what comes out must be LDH labels or an IP literal without a zone id
    if not (HOST_LDH.fullmatch(host) or _ip_literal(host)):
        return None
    netloc =("[%s]" % host if ":" in host else host) + (":%d" % port if port is not None else "")
    return urlunsplit((u.scheme.lower(), netloc, quote(u.path, safe=URL_SAFE), quote(u.query, safe=URL_SAFE),
                       quote(u.fragment, safe=URL_SAFE)))


def _ip_literal(host):
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return "%" not in host           # ipaddress accepts any text as an IPv6 zone id


def _link_span(link, n):
    raw = link.get("url")
    if not raw:
        return (0, n, "bad", ("internal", ""))
    url = _href(raw)
    return (0, n, "link", url) if url else (0, n, "bad", ("invalid", raw[:60].encode("unicode_escape").decode()))


# Invisible characters. Bidirectional controls reorder what is shown and Unicode tag characters spell text no reader sees but a
# model reads; the zero-width space, word joiner and BOM are noise from copying. All of these are dropped where text is read
# (_elem) and counted in the report (_hidden). The zero-width non-joiner and joiner are kept and noted: emoji sequences and
# some scripts need them. Over 940 submission tabs only the zero-width space (11 tabs), the BOM (3) and one non-joiner turned up.
# shortcut: only the Google Docs path drops them; the .docx CLI fallback does not, add it there if .docx becomes a tool again
BIDI = frozenset([*range(0x202A, 0x202F), *range(0x2066, 0x206A)])
TAGS = frozenset(range(0xE0000, 0xE0080))
ZW_DROP, ZW_KEEP = frozenset([0x200B, 0x2060, 0xFEFF]), frozenset([0x200C, 0x200D])
DROP = dict.fromkeys(BIDI | TAGS | ZW_DROP)          # str.translate table: removed
TINY_PT, WHITE = 6, 0.9          # the smallest text over those tabs is 9 pt and none is white


def _elem(e):
    """One paragraph element -> (text, spans), or None for an image or an element without text.
    Smart chips: a richLink shows its title (else its uri) and links to the uri; a person keeps only the name, never the email."""
    holder = None
    if "textRun" in e:
        run = e["textRun"]
        text, style = run.get("content", ""), run.get("textStyle", {})
        link = style.get("link")
    elif "richLink" in e:
        r = e["richLink"]
        props = r.get("richLinkProperties", {})
        uri = props.get("uri") or ""
        text, style, link = props.get("title") or uri, r.get("textStyle", {}), ({"url": uri} if uri else None)
        if not text:
            text, holder = LINK_HOLDER, "link"
    elif "person" in e:
        text = e["person"].get("personProperties", {}).get("name") or ""
        style, link = e["person"].get("textStyle", {}), None
        if not text:
            text, holder = PERSON_HOLDER, "person"
    else:
        return None
    text = text.translate(DROP)
    spans = [(0, len(text), "holder", holder)] if holder else []
    if text and link:
        spans.append(_link_span(link, len(text)))
    if text and style.get("italic"):
        spans.append((0, len(text), "italic", True))
    if text and style.get("underline") and not link:      # only used to find a dropdown's anchor word (see einfo_submit.extract_annotations); never reaches the draft.
        # A link run is not recorded even though Docs underlines links, so link text is never taken for an anchor
        spans.append((0, len(text), "underline", True))
    return text, spans


def _segments(par):
    """Paragraph -> [["img", id] or ["text", text, spans]] in original order; neighbouring text elements join into one piece."""
    out = []
    for e in par.get("elements", []):
        if "inlineObjectElement" in e:
            out.append(["img", e["inlineObjectElement"]["inlineObjectId"]])
            continue
        got = _elem(e)
        if got is None:
            continue
        text, spans = got
        if out and out[-1][0] == "text":
            base = len(out[-1][1])
            out[-1][1] += text
            out[-1][2] += [(a + base, b + base, k, v) for a, b, k, v in spans]
        else:
            out.append(["text", text, spans])
    return out


def _img_groups(par):
    """[[image id, the text piece right after it or None]] for a paragraph that starts with an image; [] when real text comes
    first or there is no image. A piece of only line breaks is no text, so a soft line break in front of the first image is skipped."""
    out = []
    for seg in _segments(par):
        if seg[0] == "img":
            out.append([seg[1], None])
        elif seg[1].strip():
            if not out:
                return []
            out[-1][1] = seg
    return out


def _par_text(par):
    """The paragraph's text (images skipped), stripped, with its spans."""
    text, spans = "", []
    for seg in _segments(par):
        if seg[0] == "text":
            spans += [(a + len(text), b + len(text), k, v) for a, b, k, v in seg[2]]
            text += seg[1]
    return _trim(text, _merge(spans))


def _light(color):
    """The darkest channel of a Docs colour (1 = white), or None when no colour is set."""
    c = (color or {}).get("color", {}).get("rgbColor")
    return None if c is None else min(c.get(k, 0.0) for k in ("red", "green", "blue"))


def _pars(content, bg=None):
    """Every paragraph of the content, tables included, with the lightness of the cell behind it (None = the page)."""
    for el in content:
        if "paragraph" in el:
            yield el["paragraph"], bg
        for row in el.get("table", {}).get("tableRows", []):
            for cell in row.get("tableCells", []):
                c = _light(cell.get("tableCellStyle", {}).get("backgroundColor"))
                yield from _pars(cell.get("content", []), bg if c is None else c)


def _hidden(dtab):
    """Text a reader of the Doc does not see -> report lines, one per paragraph. Only a report: white and tiny text go into the
    draft as written (the CMS keeps no colour, so white text shows there), and _elem has already dropped the invisible characters."""
    out, noise = [], 0
    for par, bg in _pars(dtab.get("body", {}).get("content", [])):
        shade = _light(par.get("paragraphStyle", {}).get("shading", {}).get("backgroundColor"))
        found, raw = [], ""
        for e in par.get("elements", []):
            t, st = e.get("textRun", {}).get("content", ""), e.get("textRun", {}).get("textStyle", {})
            raw += t
            seen = t.translate(DROP).strip()
            if not seen:
                continue
            fg, backs = _light(st.get("foregroundColor")), [x for x in (_light(st.get("backgroundColor")), shade, bg) if x is not None]
            if fg is not None and fg >= WHITE and min(backs, default=1) >= WHITE:
                found.append("白字「%s」" % seen[:20])
            size = st.get("fontSize", {}).get("magnitude")
            if size is not None and size < TINY_PT:
                found.append("%g pt 的字「%s」" % (size, seen[:20]))
        cps = [ord(c) for c in raw]
        noise += sum(c in ZW_DROP for c in cps)
        for chars, what in ((BIDI, "雙向控制字元（已拿掉）"), (TAGS, "隱形標籤字元（已拿掉）"), (ZW_KEEP, "零寬字元 U+200C 或 U+200D（照留）")):
            n = sum(c in chars for c in cps)
            if n:
                found.append("%d 個%s" % (n, what))
        if found:
            out.append("「%s」這段有看不見的字：%s，請到文件核對" % (raw.translate(DROP).strip().replace("\v", " ")[:20], "、".join(found)))
    if noise:
        out.append("拿掉 %d 個零寬空白（U+200B、U+2060、U+FEFF），字面不變" % noise)
    return out


def _hero_table_objs(dtab):
    """Inline object ids of the pictures in the template's 代表圖 table (spec 033), in order. Other tables, and the text in the cells, are not read."""
    out = []
    for el in dtab["body"]["content"]:
        pars = [e["paragraph"] for r in el.get("table", {}).get("tableRows", []) for c in r.get("tableCells", [])
                for e in c.get("content", []) if "paragraph" in e]
        elems = [x for p in pars for x in p.get("elements", [])]
        if any("代表圖" in x.get("textRun", {}).get("content", "") for x in elems):
            out += [x["inlineObjectElement"]["inlineObjectId"] for x in elems if "inlineObjectElement" in x]
    return out


def _flag(parsed, dtab):
    """What does not depend on the layout: notes on hidden text and on file names the reporter wrote that hold more than a name,
    the byline at the top of the tab and whether it is a column (spec 019), and the watermark markers (spec 025), taken out here so
    every later step sees clean captions and body."""
    parsed["warnings"] += _hidden(dtab)
    objects = dtab.get("inlineObjects", {})
    table = _hero_table_objs(dtab)
    parsed["pre_objs"] = table + [o for o in parsed.get("pre_objs", []) if o not in table]       # spec 033: the table first (the editor's explicit choice), then pictures under a 首圖 line; resolved to downloaded names in load_images
    for oid in parsed["pre_objs"]:
        parsed["images"].setdefault(oid, objects.get(oid, {}).get("inlineObjectProperties", {}).get("embeddedObject", {})
                                    .get("imageProperties", {}).get("contentUri"))
    parsed["hero_gdoc"] = True
    parsed["hero_from"] = "代表圖表格" if table else "首圖標記"         # how the report names the rule; only read when a picture sits before the body
    parsed["byline_line"], parsed["column"] = _opening(dtab, parsed["tab_title"])
    default = gdoc_originals._default_re(parsed["tab_title"])
    for k, p in enumerate(parsed["pairs"]):
        name = p.get("name") or ""
        if SENTENCE.search(name) and not default.match(name):
            parsed["warnings"].append("第 %d 張圖的檔名夾了句子或網址，照用，請確認：「%s」" % (k + 1, name.replace("\v", " ")[:30]))
    return sd.extract_watermark(parsed, _alt_marks(parsed["pairs"], dtab.get("inlineObjects", {})))


def _alt_marks(pairs, objects):
    """spec 031: the pictures whose alt text (the embedded object's description, then its title) is a watermark marker, as
    {object id: what `sd.wm_alt` returned}. The alt text is not written to the draft, so the marker needs no removing."""
    out = {}
    for p in pairs:
        obj = objects.get(p.get("media"), {}).get("inlineObjectProperties", {}).get("embeddedObject", {})
        a = sd.wm_alt(obj.get("description")) or sd.wm_alt(obj.get("title"))
        if a:
            out[p["media"]] = a
    return out


def _det(text, spans):
    """The text as detection (title label, numbering, internal-link line, annotation and field labels) should see it: no stand-ins."""
    for s, e, k, v in sorted(spans, key=lambda x: -x[0]):
        if k == "holder":
            text = text[:s] + text[e:]
    return text.strip()


def _text(par):
    return _det(*_par_text(par))


def _report(text, spans, warn, what=None, skipped=False):
    """Write the notes for one paragraph and return the spans that go into the draft.
    A body paragraph (what=None) carries its links: report the broken ones and the Google ones. Any other paragraph (title, subheading,
    caption, file name, annotation) carries none, so it gets one note that counts all its links, broken or not.
    skipped=True: the paragraph was read without the stand-ins of empty chips (label checks, titles), so those chips are reported as skipped."""
    for s, e, k, v in spans:
        if k == "holder":
            if skipped:
                warn.note("{n} 個空的智慧型方塊已略過")
            elif v == "link":
                warn.note("{n} 個智慧型連結方塊沒有標題也沒有網址，留佔位文字「%s」", LINK_HOLDER)
            else:
                warn.note("{n} 個人物方塊沒有名字，留佔位文字「%s」", PERSON_HOLDER)
    # A Drive folder link (the "照片資料夾：" line) is for the originals search, not for the draft: nothing to add back
    links = [x for x in spans if x[2] == "bad" or (x[2] == "link" and not FOLDER_LINK.search(x[3]))]
    if what:
        if links:
            warn.note("%s「%s」有 %d 個連結不帶（只有正文帶連結），請到後台補", what, text[:20] + "…" * (len(text) > 20), len(links))
        return []
    keep = []
    for s, e, k, v in spans:
        label = text[s:e].strip()[:20]
        if k == "bad" and v[0] == "internal":
            warn.note("「%s」的連結指向文件內部（書籤、標題或分頁），草稿不帶連結", label)
        elif k == "bad":
            warn.note("「%s」的連結網址不合格（%s），已拿掉連結、文字照留", label, v[1])
        elif k == "link" and (urlsplit(v).hostname or "").rstrip(".") in GOOGLE_HOSTS:
            warn.note("「%s」連到 Google 文件或雲端硬碟，讀者可能打不開：%s", label, v[:80])
        if k == "link" or (k in ("italic", "underline") and text[s:e].strip()):
            keep.append((s, e, k, v))
    return keep


def _give_up(v, sp, warn, what, skipped=False):
    """The positions of a paragraph's spans cannot be trusted: carry none of them and say so (italics too)."""
    _report(v, sp, warn, what, skipped)
    if any(k == "italic" for _, _, k, _ in sp):
        warn.note("「%s」的斜體不帶（對不準正文的位置）", v[:20].replace("\v", " "))
    return []


def _split_rest(v, rest, sp, warn):
    """v = image fields + `rest` (the body text after them). Returns rest's raw spans; the fields carry no styles and are reported here.
    rest must be the tail of v; if the stripped lines no longer line up, all styles of this paragraph are given up, with a note."""
    if rest and not v.endswith(rest):
        return _give_up(v, sp, warn, "圖說後面的正文")
    at = len(v) - len(rest)
    _report(*_sub(v, sp, 0, at, warn), warn, "檔名與圖說")
    return _sub(v, sp, at, len(v), _Warnings())[1]      # a span crossing `at` was already reported by the cut above


def _carried(spans):
    """One report line: how many links and italics went into the draft."""
    n = lambda kind: sum(1 for sp in spans.values() for x in sp if x[2] == kind)
    return "草稿搬了 %d 個連結、%d 段斜體" % (n("link"), n("italic")) if n("link") or n("italic") else None


def _pieces(par):
    """Paragraph -> [("img", image id, []) or ("text", text, spans)] in original order: whether a field comes before or after an image depends on the image's position in the paragraph."""
    out = []
    for seg in _segments(par):
        if seg[0] == "img":
            out.append(("img", seg[1], []))
            continue
        t, sp = _trim(seg[1], _merge(seg[2]))
        if t:
            out.append(("text", t, sp))
    return out


def _img_fields(text):
    """The "file name: X" and "caption: Y" fields beside an image in the reader-friendly layout -> (file name, caption, body text after it, number of caption lines); returns None if the first line is not a field.
    The two fields may sit in one paragraph separated by a soft line break (Docs gives \\v). "file name: X caption: Y" on one line is split too;
    if nothing follows the caption label, the caption is None (the text is in the next paragraph); text after a blank line is body text, returned as the third item; lines without a field label are joined into the caption with spaces, so no text is lost."""
    lines = [s.strip() for s in text.split("\v")]
    if not (NAME.match(lines[0]) or CAP.match(lines[0])):
        return None
    name, caps, labeled, rest = "", [], False, ""
    for k, s in enumerate(lines):
        if not s:
            rest = "\v".join(lines[k + 1:]).strip()
            break
        if NAME.match(s):
            s = NAME.sub("", s)
            m = CAP_IN.search(s)
            name, s = (s[:m.start()], s[m.start():]) if m else (s, "")
        if CAP.match(s):
            labeled, s = True, CAP.sub("", s)
        if s:
            caps.append(s)
    return name.strip(), (" ".join(caps) if caps or not labeled else None), rest, len(caps)


def _unmark(text):
    """The 【圖片】【檔名】【圖說】 markers as the labels _img_fields reads (檔名：, 圖說：); a marker written twice counts once."""
    return re.sub(r"(?:【(?:圖片|檔名)】\s*)+", "檔名：", re.sub(r"(?:【圖說】\s*)+", "圖說：", text))


def _after_img(text):
    """Text typed after an image in the image's own paragraph -> (file name, caption), or None when it is left as body text.
    Marker lines (【檔名】...) are left to the marker rules, and a blank line inside means body text follows. Labeled fields
    (檔名：, 圖說：) are read as such; a first line shaped like a file name (the team's date-first naming, an image extension)
    is the file name and the lines after it the caption; any other text is the caption when a soft line break comes first or
    it carries a credit (with neither it may be body text after a small inline image). A caption label on the file-name line
    ends the name there; a file-name line that goes on into a sentence or a web address is all caption, as nothing marks
    where the name ends."""
    lines = [s.strip() for s in text.split("\v")]
    while lines and not lines[0]:
        lines.pop(0)
    n = len(lines)
    while lines and not lines[-1]:          # a soft line break after labeled fields is not a blank line before body text
        lines.pop()
    if not lines or "" in lines or MARK.match(lines[0]):
        return None
    f = _img_fields("\v".join(lines)) or _name_cap("\v".join(lines))
    if f:
        return f[0], f[1] or ""
    if len(lines) < n:                      # unlabeled text with a line break after it stays body text, as before
        return None
    m = CAP_IN.search(lines[0])
    if m and FILE_LIKE.search(lines[0][:m.start()].strip()):      # "20261203 黑熊 PR 圖說：..." on one line
        lines[0:1] = [lines[0][:m.start()].strip(), lines[0][m.start():]]
    if FILE_LIKE.search(lines[0]) and not SENTENCE.search(lines[0]):
        rest = "\v".join(lines[1:])
        f = _img_fields(rest) if rest else None
        return lines[0], ((f[1] or "") if f else rest)
    if FILE_LIKE.search(lines[0]) or text.startswith("\v") or gdoc_originals.CREDIT.search(text):
        return "", "\v".join(lines)
    return None


DATE_NAME = re.compile(r"^(?:\d{1,3}\s+)?\d{4}")      # the team's file names start with a date ("20261203 黑熊", "2026 超載日"), at times after an order number


def _name_cap(text):
    """The paragraph under an image written "file name 圖說：caption", or the name on its own line and "圖說：caption" on the next,
    with no file-name label -> (file name, caption); None when the text in front of the caption label is not shaped like a file
    name (a note, a sentence), when nothing follows the label, or when body text follows a blank line."""
    first, _, more = text.partition("\v")
    m = CAP_IN.search(first)
    name, cap = (first[:m.start()], first[m.start():] + "\v" + more) if m else (first, more)
    name = name.strip().rstrip("。.").rstrip()          # "..._05。" with a stray full stop is still a name
    if (not (DATE_NAME.match(name) or FILE_LIKE.search(name)) or SENTENCE.search(name) or re.search(r"檔名\s*[:：]", name)
            or not CAP.match(cap.strip())):
        return None
    f = _img_fields(cap.strip())
    return (name, f[1]) if f[1] and not f[2] else None


def _post_fields(text):
    """Fields typed right after an image: labeled ones (_img_fields) or a name and caption as _name_cap reads them ->
    (file name, caption, body text after a blank line); None when the text does not read as fields or the caption label has
    nothing after it."""
    f = _img_fields(text)
    if f:
        return None if f[1] is None else f[:3]
    nc = _name_cap(text)
    return nc and nc + ("",)


def _fields_at(paras, i):
    """Does paras[i] open an image's fields (a file-name or caption label, or a name and caption _name_cap_at reads)?"""
    p = paras[i] if i < len(paras) else None
    return bool(p and not p["objs"] and not p.get("table")
                and (NAME.match(p["det"]) or CAP.match(p["det"]) or _name_cap_at(paras, i)))


def _name_cap_at(paras, i):
    """(file name, caption, paragraphs used) read by _name_cap from paras[i], or from a file-name line in paras[i] and the
    caption label opening paras[i + 1]; None otherwise."""
    p, q = paras[i], paras[i + 1] if i + 1 < len(paras) else None
    if p["objs"] or p.get("table") or p["head"]:
        return None
    nc = _name_cap(p["det"])
    if nc:
        return nc + (1,)
    if q and "\v" not in p["det"] and not q["objs"] and not q.get("table") and CAP.match(q["det"]):
        nc = _name_cap(p["det"] + "\v" + q["det"])
        return nc and nc + (2,)
    return None


def title_candidates(lines):
    """Candidate titles after the title label: one line may hold several (1. ... (original title) 2. ...), split by number.
    Only one- or two-digit numbers not followed by another digit count: "1.5°C" and "2025," are not numbers."""
    joined = " ".join(lines)
    parts = re.split(r"(?:^|(?<=[\s）)」》]))\d{1,2}[.．、](?!\d)\s*", joined)
    if len(parts) == 1 and len(lines) > 1:        # no numbers at all: one candidate per line
        parts = lines
    return [ORIG_MARK.sub("", p).strip() for p in parts if p.strip()]


def parse_gdoc(doc, tab_id, day=None):
    """Returns a dict shaped like `parse_docx`, plus title_candidates / tab / images (the embedded images' contentUri).
    Also understands the reader-friendly layout: an image straight after the title label, the file-name and caption fields written beside an image, and subheadings in a heading style.
    Matching fields to images: several images in a row and the field groups right after them are matched only when the next image, body text, subheading or table appears (settle):
    if the group count equals the image count they match in order; if there are fewer groups they go to the last images (a field belongs to the image it follows), and a warning asks for a check.
    An image with no file name is named "date + tab name_index", where the date is the day of submission (day, e.g. 20260911): submission looks up images on the site by name,
    and using the tab name alone would let a same-named tab in another article reuse that article's images."""
    day = day or time.strftime("%Y%m%d")
    tab = next((t for t in _tabs(doc.get("tabs", [])) if t["tabProperties"]["tabId"] == tab_id), None)
    if tab is None:
        raise RuntimeError("文件裡找不到這個分頁（%s），可能被刪了或改了" % tab_id)
    tab_title = tab["tabProperties"].get("title", "")
    dtab = tab["documentTab"]
    objects = dtab.get("inlineObjects", {})
    items, body_media, images, styles_seen, spans = [], [], {}, [], {}   # spans: {item index: [(start, end, kind, value)]}
    warnings = _Warnings()
    title_lines, state, heads = [], "pre", 0     # pre -> title (collecting candidates) -> body
    plain_cands, n_plain, notes, value_next = False, 0, [], False     # candidates written as lines without numbers under a bare "標題："; annotation lines among them
    hero_mode, hero_objs = False, []      # after a 首圖 line in the title area: the images there are the hero image (#106), not body
    todo = []                             # things only a person can do, from the rules that decline to guess
    shots, held = [], []                  # each image's [file name, caption] (items first holds ("img", index) and is expanded at the end); images in the title area
    run_imgs, run_groups = [], []         # this run of consecutive images; the fields after them, each group [file name, caption, original text], with caption None = still waiting for the next paragraph

    def title_note(pieces):               # the title area carries no styles: report links that stay behind, one note per paragraph even with an image in the middle
        t, sp = "", []
        for kind, v, s in pieces:
            if kind == "text":
                sp += [(a + len(t), b + len(t), k, x) for a, b, k, x in s]
                t += v
        if t:
            _report(t, sp, warnings, "標題", True)

    def add_img(oid):
        if run_groups:
            settle()
        shots.append(["%s%s_%d" % (day, tab_title, len(shots) + 1), "", None])
        items.append(("img", len(shots) - 1))
        run_imgs.append(len(shots) - 1)
        body_media.append(oid)
        images[oid] = (objects.get(oid, {}).get("inlineObjectProperties", {}).get("embeddedObject", {})
                       .get("imageProperties", {}).get("contentUri"))

    def settle():                         # match this run of images with the fields after it; this must happen before body text, a subheading or a table
        groups = []
        for g in run_groups:              # file name and caption written in two paragraphs: if the two do not both have a file name and do not both have a caption, merge them into one group
            last = groups[-1] if groups else None
            if last and not (last[0] and g[0]) and "" in (last[1], g[1]):     # caption "" = not written, None = written with the text in the next paragraph
                groups[-1] = [last[0] or g[0], last[1] if g[1] == "" else g[1], last[2] + "\v" + g[2]] + last[3:] + g[3:]
            else:
                groups.append(list(g))
        n, m = len(groups), len(run_imgs)
        if 0 < n < m:
            warnings.append("第 %d～%d 張圖連在一起，後面只有 %d 組檔名圖說，給了最後 %d 張，請核對"
                            % (run_imgs[0] + 1, run_imgs[-1] + 1, n, n))
        for k, g in zip(run_imgs[max(m - n, 0):], groups):
            if g[1] is None:
                warnings.append("第 %d 張圖的「圖說：」後面沒有字，下一段也不是圖說，圖說留空" % (k + 1))
            cap, link = g[1] or "", g[3] if len(g) > 3 else None
            tail = SOURCE_URL_TAIL.search(cap)
            if tail and not link and _href(tail.group(1)):      # the address written as the caption's last line
                cap, link = cap[:tail.start()].rstrip(), _href(tail.group(1))
            if link:
                warnings.append("第 %d 張圖的來源網址設成這張圖的連結，圖說裡不印網址；%s" % (k + 1, (
                    "也掛在圖說的來源名稱上" if any(sd.source_span(x) for x in cap.split("\v")) else
                    "圖說沒有「圖片來源：某某」這類來源文字，請確認要不要補")))
            shots[k] = [g[0] or shots[k][0], cap, link]
        for g in groups[m:]:              # more fields than images: the extras go into the body as written
            warnings.append("「%s」對不到圖，照原文放進正文" % g[2][:20].replace("\v", " "))
            items.append(("p", g[2]))
        run_imgs.clear()
        run_groups.clear()

    for el in dtab["body"]["content"]:
        if "table" in el:
            if state == "body":
                settle()
                items.append(("table", "[表格：請人工處理]"))
            continue                              # the leading edit-history table is not published
        par = el.get("paragraph")
        if par is None:
            continue
        style = par.get("paragraphStyle", {}).get("namedStyleType", "")
        if style and style not in styles_seen:
            styles_seen.append(style)
        text = _text(par)
        pieces = _pieces(par)
        objs = [v for k, v, _ in pieces if k == "img"]
        if state == "pre":
            if TITLE_LABEL.match(text):
                state, rest = "title", TITLE_LABEL.sub("", text)
                title_note(pieces)
                if rest:
                    title_lines.append(rest)
                plain_cands = not rest            # the label alone on its line: candidates may follow as short lines without numbers
                held += objs                      # an image after the title via a soft line break
            continue
        if state == "title":
            numbered = re.match(r"^\d{1,2}[.．、](?!\d)", text)
            if not numbered and HERO_MARK.match(text):      # a line that only says 首圖: the picture under it is the hero image, not body text (#106)
                hero_mode = True
                title_note(pieces)
                hero_objs += objs
                continue
            if not numbered and (hero_mode or plain_cands and title_lines) and BODY_MARK.match(text):      # a line that only says 內文, after a 首圖 line or among title candidates written as bare lines: the body starts here, and the line itself is not text
                state, hero_mode = "body", False
                title_note(pieces)
                for oid in held + objs:
                    add_img(oid)
                held = []
                continue
            if (plain_cands and not numbered and not text.startswith(SOURCE_LINE)       # labels, a byline and the value line of a bare label under a bare title label: annotations, listed in the to-do
                    and (LABEL_ONLY.match(text) or LABEL_LINE.match(text) or BYLINE.search(text) or (value_next and _one_line(text, TITLE_MAX, True)))):
                notes.append(text)
                value_next = bool(LABEL_ONLY.match(text))
                title_note(pieces)
                (hero_objs if hero_mode else held).extend(objs)
                continue
            plain = (plain_cands and not numbered and _one_line(text, TITLE_MAX, True) and not LABEL_LINE.match(text)
                     and not text.startswith(SOURCE_LINE))
            if numbered or not text or plain:
                if text:
                    title_lines.append(text)
                    n_plain += plain
                title_note(pieces)                # also reports an empty chip that left the paragraph empty
                (hero_objs if hero_mode else held).extend(objs)   # keep title-area images for now: more candidates or the internal-link line may follow
                continue
            state = "body"                        # candidates end: the internal-link line is not published, and any other paragraph here starts the body
            if held and text.startswith(SOURCE_LINE):
                warnings.append("「標題：」與內部連結那行之間有 %d 張圖，放在正文開頭" % len(held))
            for oid in held:
                add_img(oid)
            held = []
        if text.startswith(SOURCE_LINE):          # the internal-link line is not published, but images in that paragraph are kept
            pieces = [x for x in pieces if x[0] == "img"]    # the line is never published, so its links are not reported either
        for kind, v, sp in pieces:
            if kind == "img":
                add_img(v)
                continue
            if run_imgs and (not run_groups or run_groups[-1][1] == "") and EXPLAIN.match(v):    # 說明： right after an image (or its file-name line) is its caption (#112)
                v = "圖說" + v[2:]                # same length, so the spans stay in place
            fields = _img_fields(_unmark(v))      # the marker lines under an image (【圖片】name, 【圖說】caption) are fields too
            if fields and not run_imgs:
                warnings.append("「%s」前面沒有圖，照原文放進正文" % v[:20].replace("\v", " "))
            elif fields:
                name, cap, rest, n_cap = fields
                if cap is None and LABEL_AT.match(v.split("\v")[-1].strip()):    # an empty 【圖說】 is no caption; only a bare 圖說： takes the next paragraph
                    cap = ""
                run_groups.append([_unparen(name), cap, v])
                if n_cap > 1:
                    warnings.append("「%s」的圖說寫了 %d 行，接成一行" % (v[:20].replace("\v", " "), n_cap))
                sp = _split_rest(v, rest, sp, warnings)
                if not rest:
                    continue
                v = rest                          # body text after the fields, separated by a blank line
            heading = v.startswith(SUBHEAD) or style == "TITLE" or style.startswith("HEADING_")
            if run_groups and run_groups[-1][1] is None and not heading:   # the caption label alone in a paragraph, with the text in the next one
                _report(v, sp, warnings, "圖說")
                run_groups[-1][1] = v.replace("\v", " ")
                continue
            if run_groups and run_groups[-1][1] and len(run_groups[-1]) == 3 and not heading:   # "來源網址：URL" right under the caption (#107)
                m = SOURCE_URL_LINE.match(v.strip())
                if m and _href(m.group(1)):
                    run_groups[-1].append(_href(m.group(1)))      # the image's link; the line is used up, so it stays out of the body
                    continue
                if BARE_SOURCE_URL.match(v.strip()):
                    todo.append("第 %d 張圖下面的「%s」來源本身是網址，工具不猜連結要掛在哪，照原文留在內文，請到後台處理" % (run_imgs[-1] + 1, re.split("[:：]", v.strip())[0]))
            settle()
            if v.startswith(SUBHEAD):
                items.append(("h3", v.lstrip("".join(SUBHEAD)).strip()))   # article subheading = header-three, same as the docx path
                _report(v, sp, warnings, "小標")
            elif heading:                         # in the reader-friendly layout subheadings use a heading style (title, heading 1-6) with no hash mark
                items.append(("h3", v))
                if sd._bare(v) != "參考資料":       # the references heading goes to the citations field, or split_citations reports it
                    heads += 1
                _report(v, sp, warnings, "小標")
            else:
                items.append(("list" if "bullet" in par else "p", v))
                sp = _report(v, sp, warnings)
                if sp:
                    spans[len(items) - 1] = sp
    if state == "pre":                            # the whole tab has no title label: fall back to the loose parse
        loose = parse_loose(dtab, tab_title, day)
        if loose:
            return _flag(loose, dtab)
    for oid in held:                              # the tab ends inside the title area
        add_img(oid)
    settle()
    out, seen, moved, pairs = [], set(), {}, []
    for old, (kind, v) in enumerate(items):       # expand images into image-marker and caption lines; build_content pairs the caption that follows
        if kind != "img":
            if old in spans:
                moved[len(out)] = spans[old]      # item indexes shift when an image becomes one or two lines
            out.append((kind, v))
            continue
        name = shots[v][0]
        if name in seen:                          # one name per picture in the draft: resolve_photos would otherwise rename the second on upload
            warnings.append("檔名「%s」重複，第 %d 張改叫「%s（%d）」" % (name, v + 1, name, v + 1))
            name = "%s（%d）" % (name, v + 1)
        seen.add(name)
        pairs.append({"idx": len(out), "name": name, "caption": shots[v][1], "media": body_media[v],
                      **({"link": shots[v][2]} if shots[v][2] else {})})
        out.append(("p", "【圖片】" + name))
        if shots[v][1]:
            out.append(("p", "【圖說】" + shots[v][1]))
    items, spans = out, moved
    if heads:
        warnings.append("%d 段標題樣式的段落當成小標" % heads)
    if dtab.get("positionedObjects"):
        warnings.append("有 %d 張圖設成「文繞圖」或「分隔文字」，工具讀不到，請到後台補" % len(dtab["positionedObjects"]))
    cands = title_candidates(title_lines)
    if n_plain:
        warnings.append("「標題：」底下有 %d 行沒編號的短句，當成候選標題" % n_plain)
    if any(t.startswith(("BOX:", "BOX：")) for _, t in items):
        warnings.append("文末「BOX：」照原文放成一般段落，要改樣式請在後台處理")
    if _carried(spans):
        warnings.append(_carried(spans))
    parsed = {"title": cands[0] if cands else None, "title_candidates": cands, "items": items, "spans": spans, "meta": {},
              "pre_media": [], "pre_objs": hero_objs, "body_media": body_media, "styles_seen": styles_seen,
              "images": images, "sources": _sources(objects, images), "folders": _folders(dtab), "tab_title": tab_title,
              "warnings": warnings, "zip": _Blobs()}
    # paired directly, like the loose parse: text that only looks like a marker (【圖片】 in the body) must not shift the count
    parsed["pairs"] = pairs
    if notes:
        todo.append("標題後面的標註沒進內文，請在後台處理：" + "／".join(notes))
    if todo:
        parsed["todo"] = todo
    return _flag(parsed, dtab)


def _folders(dtab):
    """Drive folders the tab links to anywhere (a "照片資料夾：" line, as a link or as pasted text), in order; gdoc_originals
    searches them for the originals, and only those under the submission folder."""
    return list(dict.fromkeys(FOLDER_LINK.findall(json.dumps(dtab.get("body", {}), ensure_ascii=False))))


def _sources(objects, images):
    """{inline object id: sourceUri} for the images that carry one (an image inserted from Drive links to its file)."""
    src = {o: objects.get(o, {}).get("inlineObjectProperties", {}).get("embeddedObject", {}).get("imageProperties", {}).get("sourceUri")
           for o in images}
    return {o: u for o, u in src.items() if u}


def _all_bold(par):
    runs = [e["textRun"] for e in par.get("elements", []) if e.get("textRun", {}).get("content", "").strip()]
    return bool(runs) and all(r.get("textStyle", {}).get("bold") for r in runs)


def _link_line(p):
    """Is this paragraph a note that only points somewhere: a short label plus a link ("更多照片：<link>"), or a bare link to a
    Google Drive folder or file (a press-kit folder)? Such lines in front of the title are notes. A bare link to anywhere else
    may be the title itself, linked to where it was published, so it is not a note."""
    text = p.get("text") or ""
    m = LABEL_LINE.match(text)
    start = m.end() if m else 0
    covered, urls = set(), []
    for a, b, kind, value in p.get("spans") or []:
        if kind in ("link", "bad"):
            covered.update(range(a, b))
            urls.append(value if isinstance(value, str) else "")
    rest = [i for i in range(start, len(text)) if not text[i].isspace()]
    if not rest or not all(i in covered for i in rest):
        return False
    return bool(m) or all(re.match(r"https://(?:drive|docs)\.google\.com/", u) for u in urls)


def _one_line(text, limit=ONE_LINE_MAX, title=False):
    """Does this paragraph text look like a single heading line (a title or a subheading) and not a sentence, label, caption, byline or link?
    A title may start with a bracket or quote and may be longer."""
    if not text or "\v" in text or len(text) > limit or "。" in text or text.endswith(("；", "，", "、", "：", ":", ",", ";")):
        return False
    return not (URL_IN.search(text) or BYLINE.search(text) or LABEL_ONLY.match(text) or FILE_LIKE.search(text)
                or (not title and (NOT_HEAD_START.match(text) or LABEL_LINE.match(text)))
                or (title and re.match(r"^(?:圖說|圖片說明|攝影|圖片來源|資料來源)", text)))


def _mark_segs(text):
    """(start, end) of the pieces of a paragraph cut at soft line breaks and in front of each 【圖片】【檔名】【圖說】 label."""
    out = []
    for piece in re.finditer(r"[^\v]+", text):
        cuts = [piece.start()]
        for m in LABEL_AT.finditer(text, piece.start(), piece.end()):
            if LABEL_AT.sub("", text[cuts[-1]:m.start()]).strip():       # a label right after a label (【圖片】【圖片】甲) is no new piece
                cuts.append(m.start())
        out += list(zip(cuts, cuts[1:] + [piece.end()]))
    return out


def _marker_lines(text, segs):
    """Are the pieces of a paragraph marker lines (blank ones allowed), optionally followed by a references heading and the lines
    under it? Those trailing pieces are cut into paragraphs of their own, so the heading is read as a heading and the marker lines
    still end where the next label starts."""
    head = next((k for k, (a, b) in enumerate(segs) if sd._bare(text[a:b]) in REFS), len(segs))
    lines = [text[a:b].strip() for a, b in segs[:head]]
    return all(not s or MARK.match(s) for s in lines) and (head == len(segs) or any(lines))


def _loose_paragraphs(dtab, warnings):
    """The loose parse's paragraphs, as dicts (text, det, objs, spans and flags such as bullet, head and table; a table is one
    entry). The file-name and caption fields written in one paragraph become separate paragraphs; after `new` is decided, marker
    lines written in one paragraph become one paragraph each. Returns (paragraphs, new): new is whether the tab uses the new
    layout."""
    paras = []
    for el in dtab["body"]["content"]:
        if "table" in el:
            paras.append({"table": True, "text": "", "det": "", "objs": [], "head": False, "spans": []})
            continue
        par = el.get("paragraph")
        if par is None:
            continue
        text, sp = _par_text(par)
        det = _det(text, sp)                  # what the label checks below look at: no stand-ins for empty smart chips
        objs = [e["inlineObjectElement"]["inlineObjectId"] for e in par.get("elements", [])
                if "inlineObjectElement" in e]
        style = par.get("paragraphStyle", {}).get("namedStyleType", "")
        f = _img_fields(det) if "\v" in det and not objs else None
        cut = bool(f)
        while f:                # the two fields written in one paragraph with a soft line break: split into two paragraphs, which are then read by the per-paragraph rules below
            lines = det.split("\v")         # a second file-name label starts the next group: read it on its own, so its name never overwrites the first
            nxt = next((j for j in range(1, len(lines)) if NAME.match(lines[j].strip())), None)
            f = _img_fields("\v".join(lines[:nxt])) if nxt else f
            more = "\v".join(lines[nxt:]) if nxt else ""
            rest = "\v".join(x for x in (f[2], more) if x)
            # With an empty chip in the text the fields were read from det, so positions no longer match: carry no styles from this paragraph
            rest_sp = _split_rest(text, rest, sp, warnings) if det == text else _give_up(text, sp, warnings, "檔名與圖說", True)
            paras += [{"text": t, "det": t, "objs": [], "bullet": False, "head": False, "spans": []} for t in
                      ("檔名：" + f[0] if f[0] else "", "" if f[1] == "" else "圖說：" + (f[1] or "")) if t]
            text, det, sp = rest, rest, rest_sp
            f = _img_fields(det) if more and not f[2] else None
        if cut:
            if text:
                paras.append({"text": text, "det": text, "objs": [], "bullet": False, "head": False, "spans": sp})
            continue
        head = _all_bold(par) or style == "TITLE" or style.startswith("HEADING_")
        whole = {"text": text, "det": det, "objs": objs, "bullet": "bullet" in par, "head": head, "spans": sp, "img_text": None}
        segs = _segments(par) if text and det == text and len(objs) == 1 else []
        k = next((j for j, s in enumerate(segs) if s[0] == "img"), 0)
        pre = _trim(segs[k - 1][1], _merge(segs[k - 1][2])) if k else ("", [])
        post = _trim(segs[k + 1][1], _merge(segs[k + 1][2])) if 0 < k + 1 < len(segs) else ("", [])
        pf = _post_fields(post[0]) if post[0] else None
        # The paragraphs this one may be cut into, which only _loose_body does, so the title and front matter still see one
        # paragraph with an image: body text with the image typed at its end and the fields right after the image, in the same
        # paragraph or perhaps the next one (tail_wait: cut only if the next paragraph holds them); or an image with its fields,
        # a blank line, then body text
        body = [dict(whole, text=pre[0], det=pre[0], objs=[], spans=pre[1])] if pre[0] else []
        if pre[0] and (pf and not pf[2] or not post[0]):
            whole["tail"] = body + [dict(whole, text=post[0], det=post[0], bullet=False, head=False, spans=post[1], img_text=pf[:2])
                                    if pf else dict(whole, text="", det="", bullet=False, head=False, spans=[], fields_only=True)]
            whole["tail_wait"] = not pf
        elif pf and pf[2] and post[0].endswith(pf[2]):
            at = len(post[0]) - len(pf[2])
            fields = post[0][:at].rstrip()
            rest, rest_sp = _sub(post[0], post[1], at, len(post[0]), warnings)      # a span across the cut is reported here
            whole["tail"] = body + [
                dict(whole, text=fields, det=fields, bullet=False, head=False, spans=_sub(post[0], post[1], 0, at, _Warnings())[1],
                     img_text=pf[:2]),
                dict(whole, text=rest, det=rest, objs=[], head=False, spans=rest_sp)]
        if text or objs:
            groups = _img_groups(par) if det == text else []      # images first, each with the text typed right after it
            reads = [t and _after_img(t[1]) for _, t in groups]
            labeled = [bool(r and _img_fields(t[1].strip())) for r, (_, t) in zip(reads, groups)]     # the text reads as 檔名／圖說 fields
            if len(groups) > 1 and all(t for _, t in groups[:-1]) and all(f for f, (_, t) in zip(labeled, groups) if t):
                for (oid, t), r in zip(groups, reads):      # several images, each followed by its own fields: one paragraph per image, as if typed so
                    t, tsp = _trim(t[1], _merge(t[2])) if t else ("", [])
                    paras.append({"text": t, "det": t, "objs": [oid], "bullet": False, "head": False, "spans": tsp, "img_text": r})
                continue
            # With a line break in front of the image only the fields count: any other text there stays body text, as before
            first = len(groups) == 1 and (labeled[0] or _segments(par)[0][0] == "img")
            paras.append(dict(whole, img_text=reads[0] if first else None))
    # New layout (this function only runs for a tab with no title label): a plain paragraph with an image marker line, or the guide section first (after any annotation lines)
    lead = next((p for p in paras if not META.match(p["det"])), None)
    new = bool(lead and re.match(r"^使用守則\s*[:：]", lead["det"])) or any(
        not p.get("table") and not p["objs"] and any(s.strip().startswith("【圖片】") for s in p["det"].split("\v")) for p in paras)
    # Marker lines written in one paragraph (soft line breaks, or one label right after another: 【檔名】甲 【圖說】乙), or in the
    # image's own paragraph, become one paragraph each; 外電 tabs write 【檔名】 and 【圖說】 so
    split = []
    for p in paras:
        segs = _mark_segs(p["text"])
        if p.get("table") or p["det"] != p["text"] or not (p["objs"] or len(segs) > 1) or not p["det"] \
                or not _marker_lines(p["text"], segs):
            split.append(p)
            continue
        if p["objs"]:
            split.append(dict(p, text="", det="", spans=[]))
        for a, b in segs:
            t, sp = _trim(*_sub(p["text"], p["spans"], a, b, warnings))
            if t:
                split.append({"text": t, "det": t, "objs": [], "bullet": False, "head": False, "spans": sp})
    return split, new


def _loose_front_matter(paras, new, warnings, todo):
    """Takes the front matter off the front of `paras`, in place, stopping at the first paragraph that is none of these:
    annotation lines (to `todo`), tables, template instruction lines, bare labels and bylines, the guide and edit-log sections,
    and an instruction preamble in front of the template's "大標" label (images in it stay, marked nocap). Whatever is still in
    front of the title (an image, a stray bullet) is left to `_loose_title`. Returns (skipped, plain, labels): the number of
    paragraphs skipped, the starts of plain paragraphs skipped inside the guide, and the lines taken as annotations (labels,
    bylines and the like)."""
    def take_meta():
        while paras and META.match(paras[0]["det"]):
            m = paras.pop(0)
            _report(m["text"], m["spans"], warnings, "文件開頭的標註", True)
            todo.append("文件開頭的標註沒進內文，請在後台處理：" + m["det"])
    skipped, plain, done, labels, jumped, value_next = 0, [], set(), [], False, False
    while paras:                          # everything in front of the title, in any order: annotation lines, tables, template instruction lines, bare labels and bylines
        p0 = paras[0]
        g = None if p0.get("table") else GUIDE.match(p0["det"])
        if META.match(p0["det"]):
            take_meta()
            continue
        if (p0.get("table") or LEAD_SKIP.match(p0["det"])
                or (EDITLOG_ITEM.match(p0["det"]) and (p0.get("bullet") or len(p0["det"]) <= 80))     # edit-log items, also typed as plain lines
                or ("使用守則" in done and GUIDE_NUM.match(p0["det"]) and not p0["objs"] and not p0["bullet"])):
            paras.pop(0)
            skipped += 1
            continue
        if not g or g.group(1) in done:   # guide and edit-log sections, each once: the heading, then the list and tables right under it
            if p0["det"] and not p0["objs"] and not p0["bullet"] and (LABEL_ONLY.match(p0["det"]) or BYLINE.search(p0["det"])
                                                                     or (new and MARK.match(p0["det"])) or (value_next and len(p0["det"]) <= TITLE_MAX)
                                                                     or (labels and TITLE_WORD.match(p0["det"]))):
                _report(p0["text"], p0["spans"], warnings, "文件開頭的標註", True)
                labels.append(paras.pop(0)["det"].replace("\v", " "))
                value_next = bool(VALUE_LABEL.match(labels[-1]))
                jumped = jumped or bool(BIG_LABEL.match(labels[-1]))      # the title label was read: the title follows, no preamble to jump over
                continue
            big = next((k for k, q in enumerate(paras[:40]) if BIG_LABEL.match(q["det"])), None) if not jumped else None
            if big is None:
                break
            jumped = True                 # an instruction preamble in front of the template's "大標" label: skip it, but keep images
            keep = [q for q in paras[:big] if q["objs"]]
            skipped += big + 1 - len(keep)
            for q in keep:
                q["nocap"] = True           # the paragraph after a kept image is not its caption
            paras[:big + 1] = keep
            continue
        done.add(g.group(1))
        paras.pop(0)
        skipped += 1
        # Plain paragraphs between the guide heading and the edit-log heading belong to the guide, but only when that heading
        # follows before any image or marker line; with no such heading only the list and tables count, so the title is never eaten
        end = 0
        if g.group(1) == "使用守則":
            for j, q in enumerate(paras):
                if q["objs"] or MARK.match(q["det"]):
                    break
                if GUIDE.match(q["det"]) and GUIDE.match(q["det"]).group(1) == "編輯紀錄":
                    end = j
                    break
        k, tabled, after = 0, False, []
        while paras:
            q = paras[0]
            if q["objs"]:
                warnings.append("新格式：略過「%s」時遇到含圖的段落，在這裡停下" % g.group(1))
                break
            if not (q.get("bullet") or q.get("table") or k < end):
                break
            if k < end and not q.get("bullet") and not q.get("table"):
                plain.append(q["det"][:10])
            if tabled and q["det"] and not EDITLOG_ITEM.match(q["det"]):
                after.append(q["det"].replace("\v", " "))
            tabled = tabled or bool(q.get("table"))
            paras.pop(0)
            skipped += 1
            k += 1
        if after:       # a list right under the edit-log table was the title candidates in 2 of 792 tabs: say so
            warnings.append("「%s」表格下面的 %d 行清單一起略過了，可能是候選標題，請核對標題：%s"
                            % (g.group(1), len(after), "／".join(x[:30] for x in after[:3])))
    return skipped, plain, labels


def _loose_text_ok(p, new):
    """Can this paragraph be the title, or close the run of short lines after it? Text, no image, not a table, and in the new layout
    not a marker line."""
    return p["det"] and not p["objs"] and not p.get("table") and not (new and MARK.match(p["det"]))


def _loose_title(paras, new, labels, skipped, warnings):
    """Finds the title paragraph and takes it out of `paras`: the first text paragraph (`_loose_text_ok`) that is not a bullet, or
    failing that the first text paragraph. Annotation lines on the way (labels, bylines, link-only lines) are added to `labels`
    and items of a second edit log are skipped; the other paragraphs passed over (images, tables, bullets, marker lines) stay in
    `paras`, the images marked nocap. Returns (t, tp, title, inline, skipped), or None if no paragraph can be the title: t is
    where tp was, title its first line (a leading label or list number cut off), inline its other lines (candidate titles), and
    skipped the count so far plus the edit-log items."""
    t = 0
    while t < len(paras):                 # the first plain paragraph, not a stray bullet; labels and bylines left behind a leading image (a hero image under its label) are annotations
        q = paras[t]
        if _loose_text_ok(q, new) and not q["bullet"]:
            if EDITLOG_ITEM.match(q["det"]) and len(q["det"]) <= 80:       # items of a second edit log left in front of the title
                paras.pop(t)
                skipped += 1
                continue
            if not (LABEL_ONLY.match(q["det"]) or BYLINE.search(q["det"]) or (labels and TITLE_WORD.match(q["det"]))
                    or _link_line(q)):
                break
            _report(q["text"], q["spans"], warnings, "文件開頭的標註", True)
            labels.append(paras.pop(t)["det"].replace("\v", " "))
        else:
            t += 1
    else:
        t = next((i for i, p in enumerate(paras) if _loose_text_ok(p, new)), None)
    if t is None:
        return None
    for q in paras[:t]:                   # an image above the title: the paragraph under it in the document is the title or a label,
        if q["objs"]:                     # and once those are taken out the body's first paragraph would move up into its caption
            q["nocap"] = True
    tp = paras.pop(t)
    lines, cut = [], []                   # a title paragraph may hold several lines (soft line breaks): the first is the title, the others candidates; a label or list number in front is cut off
    for x in filter(None, (s.strip() for s in tp["det"].split("\v"))):
        m = TITLE_PREFIX.match(x)
        rest = x[m.end():].strip() if m else x
        if rest:
            lines.append(rest)
        if m and (not rest or len(lines) == 1):
            cut.append(x[:m.end()].strip())
    title, inline = (lines[0], [ORIG_MARK.sub("", x).strip() or x for x in lines[1:]]) if lines else (tp["det"].replace("\v", " ").strip(), [])
    if cut and lines:                     # a paragraph that is only the label keeps it as the title, as before
        warnings.append("標題前面的「%s」拿掉了" % "」「".join(c for c in cut if c))
    _report(tp["text"], tp["spans"], warnings, "標題", True)
    return t, tp, title, inline, skipped


def _loose_after_title(paras, t, tp, inline, new, warnings):
    """Takes the lines right after the title out of `paras`: labels and bylines always, a run of short lines (candidate titles)
    only when a real paragraph follows it. Returns (cands, after): the candidate titles, the title paragraph's own other lines
    (inline) first, and the labels and bylines, both in document order."""
    # Short lines right after the title are candidate titles, and labels or bylines there are annotations; a run of them is read only when a
    # real paragraph follows it (so a lone short last line stays body). Nothing is dropped: candidates go to title_candidates (the report's to-do), annotations to to-do.
    cands, after, notes, pend, j, quiet = [], [], [], [], t, False
    while j < len(paras):
        q = paras[j]
        d = q["det"]
        if q.get("table") or q["objs"] or q["bullet"] or not d:
            break
        if GUIDE.match(d):
            break
        if LABEL_ONLY.match(d) or (LABEL_LINE.match(d) and not re.match(r"^\d{1,2}[.．、]", d)) or BYLINE.search(d):
            notes.append(j)
            quiet = bool(LABEL_ONLY.match(d))         # after a bare label ("改標：") even a bold line is a candidate
        elif _one_line(d, TITLE_MAX, True) and (quiet or not q["head"] or tp["head"]) and not d.startswith(SUBHEAD):
            pend.append(j)
        else:
            break
        j += 1
    closed = j < len(paras) and _loose_text_ok(paras[j], new) and not paras[j]["bullet"]
    for x in sorted(notes + (pend if closed else []), reverse=True):
        q = paras.pop(x)
        _report(q["text"], q["spans"], warnings, "標題後面的短句", True)
        (cands if x in pend else after).append(q["det"].replace("\v", " "))
    cands = inline + [ORIG_MARK.sub("", TITLE_PREFIX.sub("", c)).strip() or c for c in reversed(cands)]
    after.reverse()
    return cands, after


def _loose_body(paras, new, day, tab_title, objects, warnings, todo):
    """The body, from the first paragraph left in `paras` (images left in front of the title come first): images with their file
    names and captions, subheadings, tables and text. Returns (items, spans, body_media, images, pairs); `parse_loose` uses pairs
    only for the new layout, and otherwise pairs the images by their marker lines (`sd._pair_images`)."""
    items, body_media, images, i, n_img, heads, spans, pairs = [], [], {}, 0, 0, 0, {}, []
    marks = []
    guessed, after_img, prev_short, in_refs = [], False, False, False  # subheading guesses; the line just under an image (a caption); the line before was a single line; past a references heading
    while i < len(paras):
        p = paras[i]
        if p.get("tail") and not p.get("nocap") and (not p.get("tail_wait") or _fields_at(paras, i + 1)):
            paras[i:i + 1] = p["tail"]            # the paragraph cut where its image's fields begin and end (_loose_paragraphs)
            p = paras[i]
        i += 1
        had_img, i0, after_img, prev_short = after_img, i, False, prev_short and not p.get("table")
        if p.get("table"):
            items.append(("table", "[表格：請人工處理]"))
            continue
        in_par = False                    # the caption came from the image's own paragraph, so that text is not body
        for oid in p["objs"]:
            n_img += 1
            name, cap = "%s%s_%d" % (day, tab_title, n_img), ""
            marked = i < len(paras) and MARK.match(paras[i]["det"])
            if (new or marked) and not p["det"] and len(p["objs"]) == 1 and not p.get("fields_only"):      # up to two marker lines under the image, in either order, either may be missing
                got = {}
                while len(got) < 2 and i < len(paras) and not paras[i]["objs"] and not paras[i].get("table"):
                    m = MARK.match(paras[i]["det"])
                    k = m and ("圖說" if m.group(1) == "圖說" else "圖片")
                    if not m or k in got:
                        break
                    got[k] = LABEL_AT.sub("", m.group(2)).strip() if k == "圖片" else m.group(2).strip()     # 【圖片】【圖片】甲 -> 甲
                    _report(paras[i]["text"], paras[i]["spans"], warnings, "檔名" if k == "圖片" else "圖說", True)
                    i += 1
                name = (_unparen(got.get("圖片", "")) or name).replace("\v", " ")
                cap = got.get("圖說", "").replace("\v", " ")
            elif not p["det"] and len(p["objs"]) == 1 and not p.get("nocap"):          # only a paragraph holding a single image looks ahead for a file name and caption
                one = None                        # "檔名：X 圖說：Y" on one line: the caption is read with the name
                if i < len(paras) and NAME.match(paras[i]["det"]):
                    f = _img_fields(paras[i]["det"])
                    name, one = f[0] or name, f[1]
                    _report(paras[i]["text"], paras[i]["spans"], warnings, "檔名與圖說" if one else "檔名", True)
                    i += 1
                nxt = paras[i] if i < len(paras) else None
                if one:
                    cap = one
                elif nxt and CAP.match(nxt["det"]):
                    cap, i = CAP.sub("", nxt["det"]).strip(), i + 1
                    _report(nxt["text"], nxt["spans"], warnings, "圖說", True)
                    if not cap and i < len(paras):                # the caption label alone on a line, with the caption in the next paragraph
                        cap, i = paras[i]["det"], i + 1
                        _report(paras[i - 1]["text"], paras[i - 1]["spans"], warnings, "圖說", True)
                elif nxt and nxt["det"] and not nxt["objs"] and not nxt.get("table") and not nxt["head"] and not sd._spare("p", nxt["det"]):
                    nc = _name_cap_at(paras, i)
                    if nc:
                        name, cap, used = nc
                        for q in paras[i:i + used]:
                            _report(q["text"], q["spans"], warnings, "檔名與圖說", True)
                        i += used
                        warnings.append("第 %d 張圖用圖下面%s當檔名與圖說：「%s」" % (n_img, "那段" if used == 1 else "兩段", name[:30]))
                    elif not p.get("fields_only"):        # an image cut off the end of body text takes fields only, never a plain paragraph
                        cap, i = nxt["det"].replace("【圖說】", "").strip(), i + 1
                        _report(nxt["text"], nxt["spans"], warnings, "圖說", True)
                        warnings.append("第 %d 張圖用圖下面那段當圖說：「%s」" % (n_img, cap[:30]))
            elif p.get("img_text"):               # the file name or caption typed after the image in its own paragraph
                fname, cap = p["img_text"]
                name, in_par = fname.replace("\v", " ") or name, True
                what = "檔名與圖說" if fname and cap else "檔名" if fname else "圖說"
                _report(p["text"], p["spans"], warnings, what, True)
                warnings.append("第 %d 張圖用同一段圖片後面的文字當%s：「%s」" % (n_img, what, (cap or fname)[:30]))
            pairs.append({"idx": len(items), "name": name, "caption": cap, "media": oid})
            items.append(("p", "【圖片】" + name))
            if cap:
                items.append(("p", "【圖說】" + cap))
            body_media.append(oid)
            images[oid] = (objects.get(oid, {}).get("inlineObjectProperties", {}).get("embeddedObject", {})
                           .get("imageProperties", {}).get("contentUri"))
        if p["objs"]:
            after_img, prev_short = i == i0 and not in_par, False
        if not p["text"] or in_par:
            continue
        if new and MARK.match(p["det"]):      # a marker line with no image above it stays in the body as written
            warnings.append("「%s」對不到圖，照原文留在正文" % p["det"][:20].replace("\v", " "))
        if START_MARK.match(p["det"]):        # the template's "text starts here" marker, left in the middle of the body: an annotation
            _report(p["text"], p["spans"], warnings, "標註", True)
            marks.append(p["det"])
            prev_short = False
            continue
        bare = sd._bare(p["text"])
        in_refs = in_refs or bare in REFS or sd._spare("p", p["text"])     # nor after the spare-pictures heading (#122)
        nxt = paras[i] if i < len(paras) else None
        if p["text"].startswith(SUBHEAD):
            items.append(("h3", p["text"].lstrip("".join(SUBHEAD)).strip()))
            _report(p["text"], p["spans"], warnings, "小標")
            prev_short = False
        elif p["head"]:
            items.append(("h3", p["text"]))
            if bare != "參考資料":   # as in parse_gdoc: the references heading is not counted as a subheading
                heads += 1
            _report(p["text"], p["spans"], warnings, "小標")
            prev_short = False
        elif (not p["bullet"] and not had_img and not in_refs and not prev_short and _one_line(p["det"])
              and nxt and nxt["det"] and not nxt["objs"] and not nxt.get("table") and not MARK.match(nxt["det"]) and not _one_line(nxt["det"])):
            items.append(("h3", p["text"]))   # an unmarked single line with a real paragraph under it: probably a subheading
            guessed.append(p["det"])
            _report(p["text"], p["spans"], warnings, "小標")
            prev_short = True
        else:
            items.append(("list" if p["bullet"] else "p", p["text"]))
            sp = _report(p["text"], p["spans"], warnings)
            if sp:
                spans[len(items) - 1] = sp
            prev_short = not p["bullet"] and _one_line(p["det"])
    if marks:
        todo.append("正文裡的開始標記沒進內文：" + "／".join(marks))
    if heads:
        warnings.append("%d 段整段粗體或標題樣式的段落當成小標" % heads)
    if guessed:
        warnings.append("%d 段單獨一行的短句當成小標：%s%s" % (len(guessed), "".join("「%s」" % g[:10] for g in guessed[:6]), "…" if len(guessed) > 6 else ""))
    if _carried(spans):
        warnings.append(_carried(spans))
    return items, spans, body_media, images, pairs


def parse_loose(dtab, tab_title, day):
    """A tab without the title label (e.g. a maintainer's own reader-friendly layout): fall back to a loose parse. Every guess goes into warnings, and no paragraph of text is dropped unreported (skipped template sections are counted there).

    Leading annotation lines (author and note-for-other-fields labels) stay out of the body and are listed as to-do; the template's guide and edit-log sections are skipped; the first plain paragraph after them is the title; an all-bold paragraph or heading style = subheading;
    file-name and caption fields after an image are used as written, and without them, in the old layout, the paragraph under the image is taken as its caption
    (usually the text under a picture is its caption). A caption without a credit (or no caption) is still uploaded, and the report reminds the editor to fill it in.
    Returns a dict shaped like `parse_gdoc` with an extra todo; returns None if no paragraph can be the title."""
    objects = dtab.get("inlineObjects", {})
    warnings = _Warnings()
    paras, new = _loose_paragraphs(dtab, warnings)
    todo = []
    skipped, plain, labels = _loose_front_matter(paras, new, warnings, todo)
    found = _loose_title(paras, new, labels, skipped, warnings)
    if found is None:
        return None
    t, tp, title, inline, skipped = found
    cands, after = _loose_after_title(paras, t, tp, inline, new, warnings)
    if labels:
        todo.append("標題前面的標註沒進內文，請在後台處理：" + "／".join(labels))
    if after:
        todo.append("標題後面的標註沒進內文，請在後台處理：" + "／".join(after))
    if cands:
        warnings.insert(0, "標題後面有 %d 行短句當成候選標題，沒進正文，見待補" % len(cands))
    if not _one_line(title, TITLE_MAX, True):
        warnings.insert(0, "第一段太長或像句子，仍當成標題「%s」，請確認" % title[:20])
    warnings.insert(0, ("新格式：用守則與編輯紀錄之後的第一段當標題「%s」" if skipped else "新格式：用第一段當標題「%s」") % title
                    if new else ("沒有「標題：」，退一步解析：略過開頭的編輯紀錄與標註後，用第一段當標題「%s」" if skipped or labels else
                                 "沒有「標題：」，退一步解析：用第一段當標題「%s」") % title)
    if plain:
        warnings.insert(0, "新格式：使用守則裡夾的一般段落一併略過，開頭是：" + "、".join("「%s」" % x for x in plain))
    if skipped:
        warnings.insert(0, ("新格式：略過開頭的使用守則與編輯紀錄 %d 段" if new else "略過開頭的使用守則、編輯紀錄與表格 %d 段") % skipped)
    items, spans, body_media, images, pairs = _loose_body(paras, new, day, tab_title, objects, warnings, todo)
    parsed = {"title": title, "title_candidates": [title] + cands, "items": items, "spans": spans, "meta": {}, "pre_media": [],
              "body_media": body_media, "styles_seen": [], "images": images, "sources": _sources(objects, images), "folders": _folders(dtab),
              "tab_title": tab_title, "warnings": warnings, "todo": todo, "zip": _Blobs()}
    # new layout: pair directly, because a stray 【圖片】 line left in the body would break the marker/image count
    parsed["pairs"] = pairs if new else sd._pair_images(items, body_media)
    return parsed


class _Blobs(dict):
    """`submit_parsed` gets image bytes through `parsed["zip"].read(media)`; images from a Google Doc are downloaded into this first."""
    def read(self, name):
        return self[name]


def load_images(parsed):
    """Download the embedded images into parsed["zip"] and rename media to names with an extension (the upload names and types each file by the format it actually reads).
    contentUri is a 30-minute link Google gives the reader, so downloading needs no separate token. The bytes never enter the report."""
    import httpx
    import threading
    from concurrent.futures import ThreadPoolExecutor, as_completed
    ext = {"image/jpeg": ".jpg", "image/png": ".png", "image/gif": ".gif", "image/webp": ".webp"}
    rename, todo = {}, []
    for oid, uri in parsed["images"].items():
        if not uri:
            parsed["warnings"].append("有一張內嵌圖拿不到下載網址（%s，可能是繪圖或圖表），留佔位" % oid)
        else:
            todo.append((oid, uri))

    stop, got, failed = threading.Event(), {}, {}

    def get(k):
        if stop.is_set():                  # another download failed (or the run was interrupted): start no new one
            return
        oid, uri = todo[k]
        try:
            r = httpx.get(uri, timeout=60, follow_redirects=True)
            r.raise_for_status()
        except Exception as e:
            failed[k] = e
            stop.set()
            return
        got[k] = oid + ext.get(r.headers.get("content-type", "").split(";")[0], ".jpg"), r.content
    ex = ThreadPoolExecutor(max_workers=sd.upload_workers())      # up to 3 at once
    futs = []
    try:
        futs = [ex.submit(get, k) for k in range(len(todo))]
        for f in as_completed(futs):
            if failed:
                for g in futs:             # not started: cancel; in flight: shutdown waits for them
                    g.cancel()
    except BaseException:
        stop.set()
        for g in futs:
            g.cancel()
        raise
    finally:
        ex.shutdown(wait=True)
    if failed:
        raise failed[min(failed)]          # the earliest failed image in document order
    for k, (oid, _) in enumerate(todo):    # written in document order, only when every download worked
        name, data = got[k]
        parsed["zip"][name] = data
        rename[oid] = name
    parsed["body_media"] = [rename.get(m) for m in parsed["body_media"]]
    parsed["pre_media"] = [rename[o] for o in parsed.get("pre_objs", []) if o in rename]    # a table picture that could not be downloaded is skipped, with the body's first picture as the fallback
    for p in parsed["pairs"]:
        p["media"] = rename.get(p["media"])       # an image that was not downloaded becomes None -> resolve_photos leaves a placeholder and never reads a nonexistent file


def submit(url, dry_run=False, doc_images=False):
    """doc_images=True goes on with the copies inside the Google Doc without looking for the originals (spec 016)."""
    sd.start_call()                                  # spec 018's time budget for tags counts from here
    timings = {}                                     # step name -> seconds, shown in the report (sd.timed)
    with sd.timed(timings, "讀文件"):
        doc, tab_id, where = fetch(url)
        parsed = parse_gdoc(doc, tab_id)
    report = {"file": "%s（分頁：%s）" % (doc.get("title"), parsed["tab_title"]), "doc_id": doc.get("documentId"),
              "tab_id": tab_id, "title": parsed["title"], "title_candidates": parsed["title_candidates"],
              "meta": {}, "images": [], "similar": [], "warnings": [], "todo": [], "draft_id": None, "timings": timings}
    if not parsed["title"]:
        report["warnings"].append("找不到「標題：」那一行與候選標題，不猜。這個分頁用到的段落樣式：%s"
                                  % "、".join(parsed["styles_seen"]))
        return report
    todo = list(parsed.get("todo", []))
    if len(parsed["title_candidates"]) > 1:
        todo.append("標題先用第一個候選（原標），其他候選：" + "／".join(parsed["title_candidates"][1:]))
    cut, parsed = sd.cut_workspace(parsed)          # before the downloads: images in the working area are not fetched
    parsed["warnings"] = parsed["warnings"] + cut
    originals = []
    scopes = os.environ.get("GDOC_SCOPES", "")
    if not dry_run and not doc_images and parsed["images"] and gdoc_originals.DRIVE_READ not in scopes.split():
        raise RuntimeError(NO_DRIVE_SCOPE)         # before any image is downloaded or any draft is created
    if dry_run:
        originals = gdoc_originals.preview(parsed)    # nothing is downloaded: say so, and which images have no clue for a real run
    else:
        sd._load_env()
        import cms
        cms.auth_headers()                         # a dead CMS login stops here, not after the downloads and the originals search
        with sd.timed(timings, "下載文件內的圖"):
            load_images(parsed)
        if doc_images:
            originals = ["照你的要求，這次用文件裡的圖，沒有去找交稿區原圖"] * bool(parsed["zip"])
        else:
            originals = gdoc_originals.swap(parsed, {"Authorization": "Bearer " + os.environ["GDOC_ACCESS_TOKEN"]},
                                            scopes, REPORT_FOLDER, timings)         # spec 016, the wider root of spec 021
    gdoc_originals.name_defaults(parsed)               # images without a written file name get the original's name or the caption's credit
    plan = parsed["byline_plan"] = byline_plan(*where, parsed["byline_line"], parsed["column"])     # spec 019
    if plan:
        parsed["warnings"] += plan.pop("warnings")
    out = sd.submit_parsed(parsed, report, dry_run)    # on a real run it replaces warnings / todo wholesale, so they are merged here
    out["originals"] = originals
    out["warnings"] = parsed["warnings"] + out["warnings"]
    out["todo"] = todo + out["todo"]
    return out


def _selfcheck():
    from tests.test_submit_gdoc import _selfcheck as run   # spec 022: the selftests live in tests/
    run()


if __name__ == "__main__":
    args = sys.argv[1:]
    if "--selfcheck" in args:
        _selfcheck()
    elif not args:
        print(__doc__)
    else:
        if "--prod" in args:                       # only an explicit human choice may touch the production site (the AI path cannot set this)
            os.environ["EINFO_ALLOW_PROD"] = "1"
        sd._load_env()
        target = [a for a in args if not a.startswith("--")][0]
        sd._print_report(submit(target, dry_run="--dry-run" in args))
