"""spec 027: the weekly newsletter (一週回顧): the suggested list, and creating the weekly when the person asks for it.

The weekly takes the posts in that week's daily newsletters, minus the daily news briefs and the posts of special-issue
dailies, ordered Taiwan news, international news, other, opinion (spec 027 section 4). Listing reads one bounded window
of newsletters and posts from the public site with no login (the site's GraphQL proxy shows published posts only):
`plan` returns the structure both steps use, `render` turns it into the report.

Creating (spec 027 option 乙; constitution 2.0.0, the exceptions to principle I and R3) writes one Newsletter record with
the person's own CMS login: type weekly, the title and send time the program computes, reading rank off, and published
posts as focus posts, connect only: the suggested list in the suggested order, or the given post ids in the given order.
There is no list to approve first; the report opens with a request to review the record in the CMS admin. Only admins and moderators may create: the CMS admin's
focus-post picker lists other people's posts to those two roles only (Post.ts filterPostsForAccess), and the tool lets no
one do more than the admin does. A newsletter has no draft state, and the CMS saves the record even when making its HTML
fails, so the tool reads the HTML back and compares the posts.
"""
import datetime as dt
import re
import urllib.parse

import cms

TW = dt.timezone(dt.timedelta(hours=8))
ROLES = ("admin", "moderator")
ROLE_DENIED = "建立週報要 moderator 以上的後台權限（admin 或 moderator），目前的後台帳號是 %s。只列清單不用登入後台。"
BRIEFS = "editorpick"            # 編輯直送: the daily news briefs, never taken into a weekly (51 of 51 in the backtest)
ENGLISH = "taiwannewsen"         # Taiwan News: flagged, not dropped
GROUPS = ("台灣新聞", "國際新聞", "其他", "評論")
DUP_DAYS = 3                     # a weekly within this many days of the send time is this week's weekly
MAX_LATE = 50
MAX_POSTS = 30                   # the most a weekly has had is 21
GONE = "官網看不到"               # in a daily's order snapshot but not shown to the reader: unpublished or deleted since

_POST = "id title state publishTime categories { slug name }"
NEWSLETTERS = """query($a: DateTime!, $b: DateTime!) {
  newsletters(where: { sendDate: { gte: $a, lte: $b } }, take: 60) {
    id title sendDate newsletterType manualOrderOfRelatedPosts manualOrderOfFocusPosts
    relatedPostsInInputOrder { %s } focusPostsInInputOrder { %s }
    relatedPosts { %s } focusPosts { %s }
  }
}""" % (_POST, _POST, _POST, _POST)
LATE = """query($a: DateTime!, $b: DateTime!, $n: Int!) {
  posts(where: { state: { equals: "published" }, publishTime: { gt: $a, lte: $b } }, take: $n, orderBy: { publishTime: asc }) {
    %s
  }
}""" % _POST
ME = "query { authenticatedItem { ... on User { id name role } } }"
POSTS_BY_ID = "query($ids: [ID!]) { posts(where: { id: { in: $ids } }, take: %d) { %s } }" % (MAX_POSTS, _POST)
CREATE = "mutation($d: NewsletterCreateInput!) { createNewsletter(data: $d) { id } }"
READ_BACK = "query($id: ID!) { newsletter(where: { id: $id }) { id standardHtml } }"

NEED_DATE = "建立週報要給 send_date（週報的發送時間），沒有建週報。這週的週報是 %s，確認日期後帶 send_date 再建。"
IDS_EMPTY = "post_ids 是空的，沒有建週報。要照建議清單建就不要帶 post_ids，改帶 create: true。"
SUGG_EMPTY = "%s 到 %s 的日報裡沒有可以收的已刊出文章（建議清單是空的），所以沒有建週報。請先列清單看另列的稿，要收哪幾篇用 post_ids 指定。"
SUGG_MANY = "建議清單有 %d 篇，一筆週報最多 %d 篇，所以沒有建週報。請先列清單，用 post_ids 指定要收的文章。"
IDS_FORMAT = "post_ids 要給文章 id（數字），照週報裡的順序用逗號分開，例如 244152,244149。"
IDS_MANY = "post_ids 有 %d 篇，一筆週報最多 %d 篇（現行最多 21 篇），請使用者刪減後再建。"
IDS_TWICE = "post_ids 裡有重複的 id：%s，沒有建週報。請跟使用者確認清單。"
DUP_WEEKLY = "這一週已經有週報 %s（發送 %s，焦點話題 %d 篇），所以沒有再建一筆。要改文章請到後台改那一筆：%s"
NO_DAILY = "%s 到 %s 之間沒有日報（例如連假），所以沒有建週報。請確認發送時間 send_date。"
NOT_PUBLISHED = "這幾篇不是已刊出的文章，週報只收已刊出的稿，所以沒有建週報：%s。請從清單拿掉，或等刊出後再建。"


def send_time(send_date=None, now=None):
    """The weekly's send time S in Taiwan time: `YYYY-MM-DD`, optionally with ` HH:MM`; 08:00 when no time is given.
    Not given: today if today is a Saturday or Sunday, otherwise the coming Saturday."""
    if send_date:
        m = re.fullmatch(r"\s*(\d{4})-(\d{1,2})-(\d{1,2})(?:[ T](\d{1,2}):(\d{2}))?\s*", send_date)
        if not m:
            raise RuntimeError("send_date 要寫成 YYYY-MM-DD，或加上時間 YYYY-MM-DD HH:MM（台灣時間），例如 2026-12-12 08:00")
        y, mo, d, h, mi = (int(x) if x else None for x in m.groups())
        try:
            return dt.datetime(y, mo, d, 8 if h is None else h, mi or 0, tzinfo=TW)
        except ValueError:
            raise RuntimeError("send_date 不是有效的日期或時間：%s" % send_date) from None
    today = (now or dt.datetime.now(TW)).astimezone(TW).date()
    if today.weekday() < 5:
        today += dt.timedelta(days=5 - today.weekday())
    return dt.datetime(today.year, today.month, today.day, 8, tzinfo=TW)


def _when(s):
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(TW)


def _iso(t):
    return t.astimezone(dt.timezone.utc).isoformat().replace("+00:00", "Z")


def is_weekly(n):
    """Weeklies made before the type field (2026-04-20) may still say daily, so the title counts too."""
    return n.get("newsletterType") == "weekly" or "一週回顧" in (n.get("title") or "")


def _posts(n):
    """The posts of one daily in the order its HTML shows them: related posts, then focus posts, each in the order they were
    added (`…InInputOrder`). A record saved before the order snapshot existed has an empty snapshot: then the plain relation
    is used, sorted by id, and the issue is flagged. A post in the snapshot (`manualOrderOf…`, id and title) that the
    reader cannot see comes back as a row with state GONE, set apart instead of silently missing: the public site shows
    published posts only."""
    out, unordered = [], False
    for field in ("relatedPosts", "focusPosts"):
        plain, ordered = n.get(field) or [], n.get(field + "InInputOrder") or []
        if len(ordered) < len(plain):
            unordered = True
            ordered = sorted(plain, key=lambda p: int(p["id"]))
        snap, shown = n.get("manualOrderOf" + field[0].upper() + field[1:]), {str(p["id"]) for p in ordered}
        out += ordered + [{"id": str(x["id"]), "title": x.get("title"), "state": GONE}
                          for x in (snap if isinstance(snap, list) else [])
                          if isinstance(x, dict) and re.fullmatch(r"[0-9]{1,12}", str(x.get("id"))) and str(x["id"]) not in shown]
    return out, unordered


def _slugs(p):
    return {c.get("slug") for c in p.get("categories") or []}


def group(p):
    s = _slugs(p)
    return 0 if "taiwannews" in s else 1 if "internationalnews" in s else 3 if s & {"opinion", "publicforum"} else 2


def plan(S, newsletters, late_posts=()):
    """The suggested weekly for send time S from the newsletters read around it (see NEWSLETTERS) and the published posts
    after the last daily (see LATE). Pure: no network. Returns None for the window when there is no daily in it."""
    issues = sorted(newsletters, key=lambda n: n["sendDate"])
    weeklies = [n for n in issues if is_weekly(n)]
    current = [n for n in weeklies if abs(_when(n["sendDate"]) - S) <= dt.timedelta(days=DUP_DAYS)]
    prev = [n for n in weeklies if _when(n["sendDate"]) < S - dt.timedelta(days=DUP_DAYS)]
    prev = prev[-1] if prev else None
    start = S - dt.timedelta(days=7)
    if prev and _when(prev["sendDate"]) > start:     # 10/9 went out a day early: never take a daily the last weekly had
        start = _when(prev["sendDate"])
    dailies = [n for n in issues if not is_weekly(n) and start <= _when(n["sendDate"]) < S]
    prev_ids = {str(p["id"]) for p in (_posts(prev)[0] if prev else [])}
    out = {"send": S, "title": "%d年%02d月%02d日環境資訊一週回顧電子報" % (S.year, S.month, S.day), "start": start,
           "prev": prev and {"id": str(prev["id"]), "send": _when(prev["sendDate"])},
           "current": [{"id": str(n["id"]), "send": _when(n["sendDate"]), "posts": len(_posts(n)[0])} for n in current],
           "dailies": [], "posts": [], "special": [], "late": [], "unpublished": [], "briefs": 0}
    if not dailies:
        return out
    seen, taken, special, briefs = set(), {}, {}, set()
    for k, n in enumerate(dailies):
        posts, unordered = _posts(n)
        out["dailies"].append({"id": str(n["id"]), "title": n.get("title") or "", "send": _when(n["sendDate"]),
                               "unordered": unordered, "special": "特刊" in (n.get("title") or "")})
        for i, p in enumerate(posts):
            pid = str(p["id"])
            seen.add(pid)
            if BRIEFS in _slugs(p):
                briefs.add(pid)
                continue
            row = dict(p, id=pid, daily=str(n["id"]), at=(k, i))
            if out["dailies"][-1]["special"]:
                special.setdefault(pid, row)
            else:
                taken.setdefault(pid, row)
    for pid, row in taken.items():
        (out["posts"] if row.get("state") == "published" else out["unpublished"]).append(row)
    out["special"] = [row for pid, row in special.items() if pid not in taken]
    out["briefs"] = len(briefs)
    out["posts"].sort(key=lambda r: (group(r), r["at"]))
    for r in out["posts"]:
        r["flags"] = (["英文稿"] if ENGLISH in _slugs(r) else []) + (["上一期週報收過"] if r["id"] in prev_ids else [])
    out["late"] = [dict(p, id=str(p["id"])) for p in late_posts
                   if str(p["id"]) not in seen and BRIEFS not in _slugs(p)]
    return out


def read(S, q):
    """The two reads (one newsletters query, one posts query), both bounded by S. q is a gql-like function: the public
    site's (listing) or the person's CMS login (creating)."""
    news = q(NEWSLETTERS, {"a": _iso(S - dt.timedelta(days=14)), "b": _iso(S + dt.timedelta(days=DUP_DAYS))})["newsletters"]
    dailies = [n for n in news if not is_weekly(n) and _when(n["sendDate"]) < S]
    if not dailies:
        return news, []
    last = max(_when(n["sendDate"]) for n in dailies)
    return news, q(LATE, {"a": _iso(last), "b": _iso(S), "n": MAX_LATE})["posts"]


def check_role(q):
    me = (q(ME) or {}).get("authenticatedItem") or {}
    if me.get("role") not in ROLES:
        raise RuntimeError(ROLE_DENIED % (me.get("role") or "未知角色"))
    return me


def _t(t):
    return t.strftime("%Y-%m-%d") + "（" + "一二三四五六日"[t.weekday()] + "）" + t.strftime("%H:%M")


def _line(r, k=None):
    bits = [r["id"], cms._plain(r.get("title"))] + ([GROUPS[group(r)]] if "categories" in r else [])   # GONE rows: unknown
    if r.get("daily"):
        bits.append("日報 " + r["daily"])
    elif r.get("publishTime"):
        bits.append("刊出 " + _t(_when(r["publishTime"])))
    if r.get("state") and r["state"] != "published":
        bits.append("狀態 " + cms._plain(r["state"], 20))
    bits += ["[%s]" % f for f in r.get("flags") or []]
    return ("%d. " % k if k else "- ") + "｜".join(bits)


def render(p):
    L = ["週報建議清單（讀環資官網，只列清單，沒有寫入後台）",
         "發送時間：%s（台灣時間）" % _t(p["send"]),
         "標題：" + p["title"],
         "範圍：%s 到 %s%s" % (_t(p["start"]), _t(p["send"]),
                             "（上一期週報 %s 送出之後）" % p["prev"]["id"] if p["prev"] and p["prev"]["send"] == p["start"] else "")]
    for c in p["current"]:
        L.append("注意：這一週已經有週報 %s（發送 %s，焦點話題 %d 篇），不要再建一筆。" % (c["id"], _t(c["send"]), c["posts"]))
    if not p["dailies"]:
        L.append("這段期間沒有日報（例如連假），所以沒有建議清單。請確認發送時間，或改給 send_date。")
        return "\n".join(L)
    L.append("讀到的日報 %d 期：" % len(p["dailies"]))
    for d in p["dailies"]:
        note = "（特刊，文章另列）" if d["special"] else ""
        note += "（這期沒有排序紀錄，順序照文章 id）" if d["unordered"] else ""
        L.append("- %s｜%s｜%s%s" % (d["id"], _t(d["send"]), cms._plain(d["title"]), note))
    L.append("建議收的文章 %d 篇（照這個順序：台灣新聞、國際新聞、其他、評論，同組照日報先後）：" % len(p["posts"]))
    L += [_line(r, k) for k, r in enumerate(p["posts"], 1)]
    L.append("另列、預設不收（要收就把 id 加進清單）：")
    for name, key in (("特刊日報的文章", "special"), ("最後一期日報之後才刊出、還沒上日報的稿", "late"),
                      ("狀態不是已刊出的稿", "unpublished")):
        L.append("%s %d 篇%s" % (name, len(p[key]), "：" if p[key] else "。"))
        L += [_line(r) for r in p[key]]
    L.append("扣掉每日快訊（編輯直送）%d 篇。" % p["briefs"])
    L.append("排序沒有固定規則，順序最後由人定；標了[英文稿]、[上一期週報收過]的稿，編輯有時收、有時不收。")
    L.append("要建就請 AI 建這一週的週報：照這份清單與順序直接建，或指定要收的文章與順序。建好官網就讀得到，要到後台複查；"
             "建立要 admin 或 moderator 的後台登入。")
    return "\n".join(L)


def parse_ids(text):
    """post_ids: the post ids in the order to write, separated by commas (、 and spaces also work)."""
    ids = [x for x in re.split(r"[\s,，、]+", text) if x]
    if not ids:
        raise RuntimeError(IDS_EMPTY)
    if not all(re.fullmatch(r"[0-9]{1,12}", x) for x in ids):
        raise RuntimeError(IDS_FORMAT)
    if len(ids) > MAX_POSTS:
        raise RuntimeError(IDS_MANY % (len(ids), MAX_POSTS))
    twice = [x for x in dict.fromkeys(ids) if ids.count(x) > 1]
    if twice:
        raise RuntimeError(IDS_TWICE % "、".join(twice))
    return ids


def _links(nid):
    """(admin page, public single-issue page or None) of newsletter nid, on the site this CMS belongs to."""
    site = cms.SITES.get(urllib.parse.urlsplit(cms.GQL).hostname)
    return cms.GQL.split("/api/")[0] + "/newsletters/" + nid, site and site + "/newsletter/" + nid


def create_weekly(S, ids, q):
    """Option 乙: the checks, one createNewsletter and the read-back, all with the person's CMS login q. ids None: the
    suggested list, as the CMS login reads it, in the suggested order."""
    me = check_role(q)
    p = plan(S, *read(S, q))
    if p["current"]:
        c = p["current"][0]
        raise RuntimeError(DUP_WEEKLY % (c["id"], _t(c["send"]), c["posts"], _links(c["id"])[0]))
    if not p["dailies"]:
        raise RuntimeError(NO_DAILY % (_t(p["start"]), _t(S)))
    if ids is None:
        ids = [r["id"] for r in p["posts"]]
        if not ids:
            raise RuntimeError(SUGG_EMPTY % (_t(p["start"]), _t(S)))
        if len(ids) > MAX_POSTS:
            raise RuntimeError(SUGG_MANY % (len(ids), MAX_POSTS))
    found = {str(x["id"]): x for x in q(POSTS_BY_ID, {"ids": ids})["posts"]}
    bad = [i for i in ids if (found.get(i) or {}).get("state") != "published"]
    if bad:
        raise RuntimeError(NOT_PUBLISHED % "、".join(
            "%s（%s）" % (i, "狀態 " + cms._plain(found[i].get("state"), 20) if i in found else "找不到這篇") for i in bad))
    data = {"newsletterType": "weekly", "title": p["title"], "sendDate": _iso(S), "showReadingRank": False,
            "focusPosts": {"connect": [{"id": i} for i in ids]}}
    nid = str(q(CREATE, {"d": data})["createNewsletter"]["id"])
    html = (q(READ_BACK, {"id": nid})["newsletter"] or {}).get("standardHtml") or ""
    return render_created(p, ids, found, nid, html, me)


REVIEW = ("請複查：週報已經建好，官網已經讀得到（電子報沒有草稿狀態）。請到後台這一筆複查文章與順序，"
          "並選廣告、徵才、活動與心情投票，要改就在後台改。%s後台：%s")   # the link ends the line: no 。 glued onto it


def render_created(p, ids, found, nid, html, me):
    """The report after the write: a failed read-back first, then the request to review the record in the CMS admin, then
    the record, how the posts differ from the suggested list, the focus posts, the posts left out and what else to do."""
    admin, page = _links(nid)
    got = list(dict.fromkeys(re.findall(r"/node/([0-9]+)", html)))   # each focus post links its thumbnail and its title
    L = []
    if not html:
        L.append("注意：讀回的 HTML 是空的（CMS 產生 HTML 失敗時紀錄照樣存）。請到後台打開這一筆，看焦點話題與 HTML 預覽。")
    elif got != ids:
        L.append("注意：讀回的 HTML 裡的文章跟要建的不一樣（HTML 裡是 %s），請到後台打開這一筆核對焦點話題與順序。"
                 % ("、".join(got) or "沒有文章"))
    flagged = any(r.get("flags") for r in p["posts"] if r["id"] in ids)
    L += [REVIEW % ("標了[英文稿]、[上一期週報收過]的稿，編輯有時收、有時不收。" if flagged else "", admin), "",
          "已在環資後台建立週報：電子報 %s（後台帳號：%s）。" % (nid, cms._plain(me.get("name"), 40)),
          "標題：" + p["title"],
          "發送時間：%s（台灣時間）" % _t(p["send"]),
          "焦點話題 %d 篇，照下面的順序；閱讀排名關閉；廣告、徵才、活動與心情投票都還沒選。" % len(ids),
          "後台：" + admin]
    if page:
        L.append("官網單期頁：%s（電子報沒有草稿狀態，官網已經讀得到，頁面最多晚 20 分鐘更新）" % page)
    if html and got == ids:
        L.append("核對：後台產生的 HTML 有這 %d 篇，順序跟要建的一樣。" % len(ids))
    rows = {r["id"]: r for key in ("posts", "special", "late") for r in p[key]}
    where = {r["id"]: name for name, key in (("特刊日報的文章", "special"), ("最後一期日報之後才刊出", "late")) for r in p[key]}
    sugg = [r["id"] for r in p["posts"]]
    extra = ["%s %s（%s）" % (i, cms._plain(found[i].get("title"), 30), where.get(i, "不在這一週的日報裡"))
             for i in ids if i not in sugg]
    dropped = ["%s %s" % (r["id"], cms._plain(r.get("title"), 30)) for r in p["posts"] if r["id"] not in ids]
    if ids == sugg:
        L.append("跟建議清單比：照建議清單與建議順序建，沒有刪改。")
    else:
        L.append("跟建議清單比：%s；%s；%s。" % (
            "多了 %d 篇：%s" % (len(extra), "、".join(extra)) if extra else "沒有多加",
            "少了 %d 篇：%s" % (len(dropped), "、".join(dropped)) if dropped else "沒有刪掉",
            "兩邊都有的文章順序跟建議一樣" if [i for i in ids if i in sugg] == [i for i in sugg if i in ids] else "順序有調整"))
    L.append("焦點話題：")
    L += [_line(rows.get(i) or dict(found[i], id=i), k) for k, i in enumerate(ids, 1)]
    left = [r for key in ("special", "late", "unpublished") for r in p[key] if r["id"] not in ids]
    if left:
        L.append("預設沒收的 %d 篇（特刊日報的文章、日報之後才刊出的稿、不是已刊出的稿），要收就到後台加：" % len(left))
        L += [_line(r) for r in left]
    L += ["還要人做的事：",
          "1. 複查並選好廣告、徵才、活動與心情投票後存檔，看 HTML 預覽。",
          "2. 照舊把「原始碼標準版」的 HTML 複製到 Mailchimp 一週回顧名單的兩個 campaign，寄測試信再排程；工具不寄信、不碰 Mailchimp。",
          "3. 標題、日期或文章要改就在後台改這一筆；電子報只有 admin 刪得掉。"]
    return "\n".join(L)


def weekly_newsletter(send_date=None, post_ids=None, create=False, q=None, public=None, now=None):
    """The tool. Neither create nor post_ids: the suggested list read from the public site, no login, writes nothing.
    create, or post_ids: create the weekly for send_date with the person's CMS login (create_weekly), from the suggested
    list or from post_ids in their order."""
    if post_ids is None and not create:
        S = send_time(send_date, now)
        out = render(plan(S, *read(S, public or cms.public_gql)))
    else:
        ids = None if post_ids is None else parse_ids(post_ids)
        if not send_date:
            raise RuntimeError(NEED_DATE % _t(send_time(None, now)))
        out = create_weekly(send_time(send_date), ids, q or cms.gql)
    return cms._fence_safe(out) + "\n\n" + cms.VERBATIM
