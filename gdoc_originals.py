"""spec 016: upload the originals kept in the submission folder tree instead of the copies inside a Google Doc.

Google Docs keeps each embedded image with its long side capped at 2048 px, while reporters keep the camera originals in photo
folders under 1/報導 (1-1 交稿區, 1-12 記者 and the project folders; the root is 1/報導 since spec 021). In a shared drive a query that ORs many `'X' in parents` terms returns only the few files the caller
owns, so the tree is not walked. Candidates come from four targeted searches in the root's drive, each tried only for the
images the one before found nothing for: the Drive file the image was inserted from (the sourceUri of the inline object), the
file name the reporter wrote under the image, the folders the tab links to (a "照片資料夾：" line), and the date folders named
in the written name or the tab title. Only files whose parent chain reaches the submission folder are kept, so nothing outside
it is read. When nothing is swapped the report says why, and a dry run, which downloads nothing, says which images have no clue. Then the aspect ratio must match with
more pixels, and a difference hash of the copy and of each candidate's Drive thumbnail decides. Several different pictures
within the threshold (burst shots) are not guessed. An original is turned upright and stripped of EXIF (camera files can carry
GPS) before upload. Without the drive.readonly scope the copies stay, and the report says how to get the originals.
"""
import io
import math
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor

import einfo_submit as sd

DRIVE_READ = "https://www.googleapis.com/auth/drive.readonly"
FILES = "https://www.googleapis.com/drive/v3/files"
COMMON = {"supportsAllDrives": "true", "includeItemsFromAllDrives": "true"}
SIDE = 16             # 16x16 difference hash, 256 bits
NEAR = 26             # at most this many differing bits is the same picture (about a tenth)
RATIO = 0.02          # the copy's aspect ratio may differ by 2% (Docs rounds its size)
MAX_FOLDERS = 10      # date folders searched per date, and sub-folders opened per date folder
MAX_THUMBS = 60       # thumbnails fetched per submission, candidates found by link or name first
DEPTH = 12            # levels walked up from a file to see whether it sits under the submission folder
MMDD = r"(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])"
IMAGE = "mimeType contains 'image/' and trashed=false"
FOLDER = "mimeType='application/vnd.google-apps.folder' and trashed=false"
FIELDS = "id,name,parents,imageMediaMetadata(width,height),thumbnailLink"
# The Drive file id inside the link an image inserted from Drive keeps: lh3.google.com/u/0/d/<id>=w2048, drive.google.com/...?id=<id>, /d/<id>/
SOURCE = re.compile(r"(?:google(?:usercontent)?\.com/(?:[\w/]*/)?d/|[?&]id=)([\w-]{20,})")
# The credit at the end of a caption: 攝影：某某 / 攝影／某某 -> 某某攝; 圖片來源：某單位 提供 / 圖／某單位 -> 某單位提供 / 某單位
CREDIT = re.compile(r"攝影\s*[:：／/]\s*([^\s，。、；（()）]{1,12})"
                    r"|(?:圖片來源|圖)\s*[:：／/]\s*([^，。；（()）]{1,16}?)\s*(提供)?\s*[。）)]*\s*$")
DATED = re.compile(r"^\d{8}")       # the team's naming rule starts with the date
NO_SCOPE = ("沒有讀交稿區原圖的權限，這次用的是文件裡的圖（Google 會把長邊壓到 2048 px）。叫 gdoc_login 重新授權、"
            "五個權限都勾，之後上稿就會改用交稿區照片資料夾裡的原圖。")
LIMIT = "交稿區找原圖碰到上限（一份稿最多比對 %d 個資料夾、%d 張縮圖），沒比對到的圖用文件裡的圖" % (MAX_FOLDERS, MAX_THUMBS)
# Claude's app gives up on a tool call after about a minute, and the copies, uploads and draft need time too: after this many
# seconds no new lookup or download starts, and the images not reached keep the copies
BUDGET = 25
LATE = "找原圖超過 %d 秒，還沒查完或還沒下載的圖用文件裡的圖" % BUDGET
DRY = "試跑不下載圖，也不找交稿區原圖，正式上稿時才找"
HINT = "要用原圖，請在標題下面加一行「照片資料夾：」，貼上「1/報導」裡放這篇照片的資料夾連結"
NO_CLUE = "%d 張圖沒有找原檔的線索（沒有「照片資料夾：」連結，圖沒寫檔名，分頁名稱也沒有日期），只能用文件裡的圖（長邊 2048 px）。" + HINT
NOT_FOUND = "%d 張圖在交稿區找不到比文件裡大、長寬比相同的檔案，用的是文件裡的圖"
SAME_PCT = math.ceil((SIDE * SIDE - NEAR) * 100 / (SIDE * SIDE))    # the similarity that counts as the same picture (90)
NO_MATCH = ("「%s」在交稿區比對了 %d 個大小、長寬比合適的檔案，沒有一張是同一張照片（最像的 %s 相似度 %d%%，"
            "要 %d%% 以上才算同一張），用的是文件裡的圖")
UNCHECKED = "「%s」在交稿區有 %d 個候選檔案，但一個都沒比對到（拿不到縮圖，或超過上限），用的是文件裡的圖"
NOT_LARGER = "「%s」在交稿區的檔案 %s 是 %d×%d，沒有比文件裡的圖（%d×%d）大，用的是文件裡的圖"
FOLDER_OUT = "「照片資料夾：」連到的資料夾不在「1/報導」底下，或這個帳號看不到，沒有去那裡找"


def dhash(img):
    """Difference hash of a PIL image: each of SIDE rows compares SIDE+1 neighbouring pixels of a small grey copy."""
    from PIL import Image
    px = img.convert("L").resize((SIDE + 1, SIDE), Image.LANCZOS).tobytes()
    bits = 0
    for y in range(SIDE):
        row = px[y * (SIDE + 1):(y + 1) * (SIDE + 1)]
        for x in range(SIDE):
            bits = bits << 1 | (row[x] > row[x + 1])
    return bits


def apart(a, b):
    return bin(a ^ b).count("1")


def pct(d):
    """A hash distance as a similarity in percent, rounded down (a candidate just past NEAR reads below SAME_PCT)."""
    return (SIDE * SIDE - d) * 100 // (SIDE * SIDE)


def size(f):
    m = f.get("imageMediaMetadata") or {}
    return m.get("width") or 0, m.get("height") or 0


def shape(w, h, f):
    """Has f the shape of a w x h copy (either way round; the hash settles rotation)?"""
    W, H = size(f)
    if not (W and H and w and h):
        return False
    r = max(w, h) / min(w, h)
    return abs(max(W, H) / min(W, H) - r) <= RATIO * r


def fits(w, h, f):
    """Could f be the original of a w x h copy: the same shape and more pixels."""
    W, H = size(f)
    return shape(w, h, f) and W * H > w * h


def pick(h, cands):
    """cands: [(file, hash)]. Returns (file, None) when exactly one picture is within NEAR (the larger file if it was stored
    twice), (None, "ambiguous") when several different pictures are, and (None, None) when none is."""
    near = sorted(((apart(h, ch), i) for i, (_, ch) in enumerate(cands) if apart(h, ch) <= NEAR))
    if not near:
        return None, None
    best = cands[near[0][1]][1]
    if any(apart(best, cands[i][1]) > NEAR for _, i in near[1:]):
        return None, "ambiguous"
    same = [cands[i][0] for _, i in near]
    return max(same, key=lambda f: size(f)[0] * size(f)[1]), None


def clean(data):
    """Upright, without EXIF, at the highest quality the upload limit allows: a limit below the file's size makes shrink
    re-encode it (rotating by EXIF first, and re-encoding drops EXIF). Returns (bytes, extension)."""
    return sd.shrink(data, min(sd.MAX_BYTES, len(data) - 1))


def _quote(s):
    return s.replace("\\", "\\\\").replace("'", "\\'")


def _default_re(tab):
    """The file name an image gets when the reporter wrote none: 8 digits, the tab title, an index."""
    return re.compile(r"(\d{8})" + re.escape(tab) + r"_(\d+)$")


def _date_terms(name, tab):
    """Name terms that find the date folders of an image: the date the reporter put in front of the file name, else the tab
    title's (8 digits, or MMDD with this year and last). Empty when there is no date."""
    d = re.match(r"\d{8}", name) or re.match(r"\d{8}", tab)
    if d:
        return d.group(), d.group()[4:]
    m = re.match(MMDD, tab)
    if not m:
        return ()
    y = int(time.strftime("%Y"))
    return "%d%s" % (y, m.group()), "%d%s" % (y - 1, m.group()), m.group()


class _Drive:
    """Read-only searches in the drive that holds root, each a query Drive answers reliably there (one parent, or a name)."""

    def __init__(self, headers, root):
        import httpx
        self.headers, self.root, self.limit, self.outside = headers, root, False, False
        self.parents, self.reach = {}, {root: True, None: False}       # file id -> parent ids; folder id -> reaches root
        r = httpx.get(FILES + "/" + root, headers=headers, timeout=60, params={"fields": "driveId", "supportsAllDrives": "true"})
        r.raise_for_status()
        d = r.json().get("driveId")
        self.scope = {"corpora": "drive", "driveId": d} if d else {"corpora": "user"}     # My Drive has no drive id

    def list(self, q, fields=FIELDS):
        import httpx
        out, page = [], None
        while True:
            r = httpx.get(FILES, headers=self.headers, timeout=60, params={
                "q": q, "pageSize": 1000, "fields": "nextPageToken,files(%s)" % fields, **COMMON, **self.scope,
                **({"pageToken": page} if page else {})})
            r.raise_for_status()
            j = r.json()
            out += j.get("files", [])
            page = j.get("nextPageToken")
            if not page:
                return out

    def _get(self, fid, fields):
        import httpx
        r = httpx.get(FILES + "/" + fid, headers=self.headers, timeout=60, params={"fields": fields, "supportsAllDrives": "true"})
        if r.status_code in (400, 403, 404):  # a link to a file this account cannot see, or an id Drive does not know
            return None
        r.raise_for_status()
        return r.json()

    def _up(self, fid):
        if fid not in self.parents:
            self.parents[fid] = (self._get(fid, "parents") or {}).get("parents") or []
        return self.parents[fid]

    def inside(self, f):
        """Does a parent chain of f reach root within DEPTH levels? (A shared drive file has one parent: the first is followed.)"""
        for p in f.get("parents") or [None]:
            chain, cur = [], p
            while cur not in self.reach and len(chain) < DEPTH:
                chain.append(cur)
                cur = (self._up(cur) or [None])[0]
            ok = self.reach.get(cur, False)
            for c in chain:
                self.reach[c] = ok
            if ok:
                return True
        return False

    def by_id(self, fid):
        f = self._get(fid, FIELDS)
        return [f] if f and self.inside(f) else []

    def by_name(self, name):
        return [f for f in self.list("name contains '%s' and %s" % (_quote(name), IMAGE)) if self.inside(f)]

    def _images_in(self, fid):
        """Images in a folder and in one level of sub-folders in it."""
        out = self.list("'%s' in parents and %s" % (fid, IMAGE))
        subs = self.list("'%s' in parents and %s" % (fid, FOLDER), "id")
        self.limit |= len(subs) > MAX_FOLDERS
        for s in subs[:MAX_FOLDERS]:
            out += self.list("'%s' in parents and %s" % (s["id"], IMAGE))
        return out

    def by_folders(self, ids):
        """Images in the folders the tab links to, only those under root; a folder outside it or out of sight is noted, not read."""
        self.limit |= len(ids) > MAX_FOLDERS
        out = []
        for fid in ids[:MAX_FOLDERS]:
            f = self._get(fid, "id,parents")
            if f and self.inside(f):
                out += self._images_in(fid)
            else:
                self.outside = True
        return out

    def by_date(self, terms):
        """Images in the folders (under root) whose name has one of the date terms, and one level of sub-folders in them."""
        q = "%s and (%s)" % (FOLDER, " or ".join("name contains '%s'" % t for t in terms))
        folders = [f["id"] for f in self.list(q, "id,parents") if self.inside(f)]
        self.limit |= len(folders) > MAX_FOLDERS
        out = []
        for fid in folders[:MAX_FOLDERS]:
            out += self._images_in(fid)
        return out


def swap(parsed, headers, scopes, root, timings=None):
    """Replace the downloaded copies in parsed["zip"] with originals from the tree under root; returns report lines.
    Any failure keeps the copies: the originals only improve quality, they never block a submission.
    timings: a dict that gets the seconds spent searching Drive and downloading the originals (the report's timings)."""
    from PIL import Image
    if not parsed["zip"]:
        return []
    if DRIVE_READ not in scopes.split():
        return [NO_SCOPE]
    try:
        return _swap(parsed, headers, root, Image, {} if timings is None else timings)
    except Exception as e:
        return ["找交稿區原圖時出錯（%s），這次用文件裡的圖" % type(e).__name__]


def _swap(parsed, headers, root, Image, timings):
    import httpx
    t0 = time.monotonic()
    copies = {}
    for m, data in parsed["zip"].items():
        im = Image.open(io.BytesIO(data))
        copies[m] = (im.width, im.height, dhash(im))
    names = {p["media"]: p["name"] for p in parsed["pairs"] if p.get("media")}
    tab, drive = parsed.get("tab_title", ""), _Drive(headers, root)
    default = _default_re(tab)
    folders = list(parsed.get("folders") or [])
    by_link, by_name, by_folder, by_date, pools = {}, {}, {}, {}, {}      # media -> candidates, by the step that found them
    steps = (by_link, by_name, by_folder, by_date)
    level = {}     # media -> files the link or the written name found with the copy's shape but no more pixels than it
    deadline, late, looked = time.monotonic() + BUDGET, [], []
    for m, (w, h, _) in copies.items():
        if time.monotonic() >= deadline:       # >=: the clock can read the same value twice on Windows
            late.append(LATE)
            break
        looked.append(m)
        name = names.get(m, "")
        src = SOURCE.search((parsed.get("sources") or {}).get(os.path.splitext(m)[0], ""))     # media = object id + extension
        ok = lambda fs: [f for f in fs if fits(w, h, f)]
        flat = lambda fs: [f for f in fs if shape(w, h, f) and not fits(w, h, f)]
        if src:
            found = drive.by_id(src.group(1))
            by_link[m], level[m] = ok(found), flat(found)
        if not by_link.get(m) and name and not default.match(name):
            found = drive.by_name(name)
            by_name[m], level[m] = ok(found), level.get(m, []) + flat(found)
        if not (by_link.get(m) or by_name.get(m)) and folders:
            if "folders" not in pools:          # one listing serves every image
                pools["folders"] = drive.by_folders(folders)
            by_folder[m] = ok(pools["folders"])
        if not (by_link.get(m) or by_name.get(m) or by_folder.get(m)):
            terms = _date_terms("" if default.match(name) else name, tab)
            if terms:
                if terms not in pools:
                    pools[terms] = drive.by_date(terms)
                by_date[m] = ok(pools[terms])
    want = {f["id"]: f for step in steps for fs in step.values() for f in fs}     # in the order found
    if len(want) > MAX_THUMBS:
        drive.limit, want = True, dict(list(want.items())[:MAX_THUMBS])
    want.update({f["id"]: f for fs in level.values() for f in fs})    # a few, outside the limit: they only decide what the report says

    def thumb(f):
        if f.get("thumbnailLink"):
            r = httpx.get(f["thumbnailLink"], headers=headers, timeout=60, follow_redirects=True)
            if r.status_code == 200:
                return dhash(Image.open(io.BytesIO(r.content)))

    with ThreadPoolExecutor(max_workers=sd.upload_workers()) as ex:       # up to 3 at once, like the downloads of the copies
        hashes = dict(zip(want, ex.map(thumb, want.values())))
    lines, new, picked, settled, kept = [], {}, [], set(), []
    for m, (w, h, ch) in copies.items():
        cands = next((s[m] for s in steps if s.get(m)), [])
        scored = [(g, hashes[g["id"]]) for g in cands if hashes.get(g["id"]) is not None]
        f, why = pick(ch, scored)
        if why:
            lines.append("「%s」在交稿區對到兩張以上很像的圖，不猜，用文件裡的圖" % names.get(m, m))
        if f:
            picked.append((m, w, h, f))
        if f or why:
            settled.add(m)
            continue
        # Say why this one keeps the copy: its own file is no larger, or no candidate is the same picture, or none was compared
        whole = [g for g in level.get(m, []) if hashes.get(g["id"]) is not None and apart(ch, hashes[g["id"]]) <= NEAR]
        if whole:
            kept.append(NOT_LARGER % ((names.get(m, m), whole[0]["name"]) + size(whole[0]) + (w, h)))
            settled.add(m)
        elif scored:
            g, d = min(((g, apart(ch, gh)) for g, gh in scored), key=lambda x: x[1])
            kept.append(NO_MATCH % (names.get(m, m), len(scored), g["name"], pct(d), SAME_PCT))
        elif cands:
            kept.append(UNCHECKED % (names.get(m, m), len(cands)))
    # And for the rest: no clue to search by, or a search with no file of the right size
    blind = [m for m in looked if not any(m in s for s in steps)]
    empty = [m for m in looked if m not in blind and m not in settled and not any(s.get(m) for s in steps)]
    why_not = [msg % len(ms) for msg, ms in ((NO_CLUE, blind), (NOT_FOUND, empty)) if ms]
    unfound = [m for m in looked if m not in blind and m not in settled]       # searched for and still on the copy

    def fetch(f):
        if time.monotonic() >= deadline:
            return None
        r = httpx.get(FILES + "/" + f["id"], params={"alt": "media", **COMMON}, headers=headers, timeout=180,
                      follow_redirects=True)
        r.raise_for_status()
        return clean(r.content) + (len(r.content),)      # plus the original's own size: clean() re-encodes it and the size is lost

    timings["找原檔"] = round(time.monotonic() - t0, 1)
    t1 = time.monotonic()
    with ThreadPoolExecutor(max_workers=sd.upload_workers()) as ex:      # the originals too, up to 3 at once
        got = list(ex.map(fetch, [f for *_, f in picked]))
    if picked:
        timings["下載原檔並壓縮"] = round(time.monotonic() - t1, 1)
    for (m, w, h, f), res in zip(picked, got):
        if res is None:
            late[:] = [LATE]
            continue
        data, ext, raw = res
        up = Image.open(io.BytesIO(data))
        if up.width * up.height <= w * h:          # squeezed under the upload limit it is no sharper than the copy
            continue
        new[m] = (os.path.splitext(m)[0] + ext, data)
        parsed.setdefault("original_names", {})[new[m][0]] = os.path.splitext(f["name"])[0]
        # Over the upload limit: say so, in _upload_photo's words (its own note never shows: clean() already brought it under)
        note = "，原 %.1f MB 壓到 %.1f MB" % (raw / 1e6, len(data) / 1e6) if raw > sd.MAX_BYTES else ""
        lines.append("「%s」改用交稿區原檔 %s（原檔 %d×%d，上傳 %d×%d%s；文件裡 %d×%d）"
                     % ((names.get(m, m), f["name"]) + size(f) + (up.width, up.height, note, w, h)))
    if new:
        parsed["zip"] = type(parsed["zip"])(new.get(k, (k, v)) for k, v in parsed["zip"].items())
        ren = {k: v[0] for k, v in new.items()}
        parsed["body_media"] = [ren.get(x, x) for x in parsed["body_media"]]
        for p in parsed["pairs"]:
            p["media"] = ren.get(p["media"], p["media"])
    return lines + kept + why_not + [FOLDER_OUT] * drive.outside + [LIMIT] * (drive.limit and bool(unfound)) + late


def preview(parsed):
    """A dry run downloads and searches nothing: say so, and count the images a real run would have no clue to search by."""
    pairs = [p for p in parsed["pairs"] if p.get("media")]
    if not pairs:
        return []
    tab = parsed.get("tab_title", "")
    default = _default_re(tab)

    def clue(p):
        name = p.get("name") or ""
        return bool(SOURCE.search((parsed.get("sources") or {}).get(os.path.splitext(p["media"])[0], ""))
                    or (name and not default.match(name)) or parsed.get("folders")
                    or _date_terms("" if default.match(name) else name, tab))
    blind = sum(not clue(p) for p in pairs)
    return [DRY] + ([NO_CLUE % blind] if blind else [])


def name_defaults(parsed):
    """Images whose file-name line was not written get a better name than "date + tab name_index": the original's file name
    when one was swapped in and it follows the naming rule, else the default with the caption's credit put before the index
    (e.g. 20261203巨木 某某攝_1). Names the reporter wrote are kept."""
    tab = parsed.get("tab_title", "")
    default = _default_re(tab)
    # Tab names often start with a date ("1201 山椒魚", "1103無人艇", "261125大地…", "20260421鯨豚…"); the date is already in front of
    # the name. Four and six digits count only as a date (MMDD, YYMMDD), and no date is cut out of a longer run of digits,
    # so a year ("2026年回顧"), an episode number ("1384 我們的島") or another number ("12015 專題") stays.
    topic = re.sub(r"^(?:\d{8}|\d{2}" + MMDD + r"|" + MMDD + r")(?!\d)[\s_\-]*", "", tab) or tab
    used = parsed.get("original_names", {})
    for p in parsed["pairs"]:
        m = default.match(p.get("name") or "")
        if not m:
            continue
        orig = used.get(p.get("media"))
        if orig and DATED.match(orig):
            p["name"] = orig
            continue
        c = CREDIT.search(p.get("caption") or "")
        who = (c.group(1) + "攝" if c.group(1) else c.group(2).strip() + (c.group(3) or "")) if c else ""
        p["name"] = "%s%s%s_%s" % (m.group(1), topic, " " + who if who else "", m.group(2))


def _selfcheck():
    from tests.test_gdoc_originals import _selfcheck as run   # spec 022: the selftests live in tests/
    run()


if __name__ == "__main__":
    _selfcheck()
    print("gdoc_originals selfcheck ok")
