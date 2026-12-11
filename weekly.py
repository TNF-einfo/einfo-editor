"""spec 027: the suggested list for the weekly newsletter (一週回顧), read-only.

The weekly takes the posts in that week's daily newsletters, minus the daily news briefs and the posts of special-issue
dailies, ordered Taiwan news, international news, other, opinion (spec 027 section 4). This module reads one bounded
window of newsletters and posts with the person's own CMS login and writes nothing: `plan` returns the structure a
later write path (spec 027 options 乙 and 乙之二) can reuse, `render` turns it into the report.

Reading other people's posts through a list query works only for admins and moderators (Post.ts filterPostsForAccess),
and the CMS admin's picker for focus posts is the same list query, so only those two roles can build a weekly in the
admin today; the tool checks the role itself and stops for anyone else.
"""
import datetime as dt
import re

import cms

TW = dt.timezone(dt.timedelta(hours=8))
ROLES = ("admin", "moderator")
ROLE_DENIED = "這支工具要 moderator 以上的後台權限（admin 或 moderator），目前的後台帳號是 %s。"
BRIEFS = "editorpick"            # 編輯直送: the daily news briefs, never taken into a weekly (51 of 51 in the backtest)
ENGLISH = "taiwannewsen"         # Taiwan News: flagged, not dropped
GROUPS = ("台灣新聞", "國際新聞", "其他", "評論")
DUP_DAYS = 3                     # a weekly within this many days of the send time is this week's weekly
MAX_LATE = 50

_POST = "id title state publishTime categories { slug name }"
NEWSLETTERS = """query($a: DateTime!, $b: DateTime!) {
  newsletters(where: { sendDate: { gte: $a, lte: $b } }, take: 60) {
    id title sendDate newsletterType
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


def is_weekly(n):
    """Weeklies made before the type field (2026-04-20) may still say daily, so the title counts too."""
    return n.get("newsletterType") == "weekly" or "一週回顧" in (n.get("title") or "")


def _posts(n):
    """The posts of one daily in the order its HTML shows them: related posts, then focus posts, each in the order they were
    added (`…InInputOrder`). A record saved before the order snapshot existed has an empty snapshot: then the plain relation
    is used, sorted by id, and the issue is flagged."""
    out, unordered = [], False
    for field in ("relatedPosts", "focusPosts"):
        plain, ordered = n.get(field) or [], n.get(field + "InInputOrder") or []
        if len(ordered) < len(plain):
            unordered = True
            ordered = sorted(plain, key=lambda p: int(p["id"]))
        out += ordered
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
    """The two reads (one newsletters query, one posts query), both bounded by S. q is a gql-like function."""
    iso = lambda t: t.astimezone(dt.timezone.utc).isoformat().replace("+00:00", "Z")
    news = q(NEWSLETTERS, {"a": iso(S - dt.timedelta(days=14)), "b": iso(S + dt.timedelta(days=DUP_DAYS))})["newsletters"]
    dailies = [n for n in news if not is_weekly(n) and _when(n["sendDate"]) < S]
    if not dailies:
        return news, []
    last = max(_when(n["sendDate"]) for n in dailies)
    return news, q(LATE, {"a": iso(last), "b": iso(S), "n": MAX_LATE})["posts"]


def check_role(q):
    me = (q(ME) or {}).get("authenticatedItem") or {}
    if me.get("role") not in ROLES:
        raise RuntimeError(ROLE_DENIED % (me.get("role") or "未知角色"))
    return me


def _t(t):
    return t.strftime("%Y-%m-%d") + "（" + "一二三四五六日"[t.weekday()] + "）" + t.strftime("%H:%M")


def _line(r, k=None):
    bits = [r["id"], cms._plain(r.get("title")), GROUPS[group(r)]]
    if r.get("daily"):
        bits.append("日報 " + r["daily"])
    elif r.get("publishTime"):
        bits.append("刊出 " + _t(_when(r["publishTime"])))
    if r.get("state") and r["state"] != "published":
        bits.append("狀態 " + cms._plain(r["state"], 20))
    bits += ["[%s]" % f for f in r.get("flags") or []]
    return ("%d. " % k if k else "- ") + "｜".join(bits)


def render(p):
    L = ["週報建議清單（只列清單，沒有寫入後台）",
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
    return "\n".join(L)


def weekly_newsletter(send_date=None, q=None, now=None):
    """The tool: role check, the two reads, the plan and the report. Writes nothing."""
    q = q or cms.gql
    S = send_time(send_date, now)
    check_role(q)
    news, late = read(S, q)
    return cms._fence_safe(render(plan(S, news, late))) + "\n\n" + cms.VERBATIM
