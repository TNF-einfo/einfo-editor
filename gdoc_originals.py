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
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor

import submit_docx as sd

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
NO_MATCH = "%d 張圖在交稿區有候選檔案，但沒有一張比對得上（可能裁切、調色過，或換了照片），用的是文件裡的圖"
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


def size(f):
    m = f.get("imageMediaMetadata") or {}
    return m.get("width") or 0, m.get("height") or 0


def fits(w, h, f):
    """Could f be the original of a w x h copy: more pixels and the same shape (either way round; the hash settles rotation)."""
    W, H = size(f)
    if not (W and H and w and h) or W * H <= w * h:
        return False
    r = max(w, h) / min(w, h)
    return abs(max(W, H) / min(W, H) - r) <= RATIO * r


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


def swap(parsed, headers, scopes, root):
    """Replace the downloaded copies in parsed["zip"] with originals from the tree under root; returns report lines.
    Any failure keeps the copies: the originals only improve quality, they never block a submission."""
    from PIL import Image
    if not parsed["zip"]:
        return []
    if DRIVE_READ not in scopes.split():
        return [NO_SCOPE]
    try:
        return _swap(parsed, headers, root, Image)
    except Exception as e:
        return ["找交稿區原圖時出錯（%s），這次用文件裡的圖" % type(e).__name__]


def _swap(parsed, headers, root, Image):
    import httpx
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
    deadline, late, looked = time.monotonic() + BUDGET, [], []
    for m, (w, h, _) in copies.items():
        if time.monotonic() >= deadline:       # >=: the clock can read the same value twice on Windows
            late.append(LATE)
            break
        looked.append(m)
        name = names.get(m, "")
        src = SOURCE.search((parsed.get("sources") or {}).get(os.path.splitext(m)[0], ""))     # media = object id + extension
        ok = lambda fs: [f for f in fs if fits(w, h, f)]
        if src:
            by_link[m] = ok(drive.by_id(src.group(1)))
        if not by_link.get(m) and name and not default.match(name):
            by_name[m] = ok(drive.by_name(name))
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

    def thumb(f):
        if f.get("thumbnailLink"):
            r = httpx.get(f["thumbnailLink"], headers=headers, timeout=60, follow_redirects=True)
            if r.status_code == 200:
                return dhash(Image.open(io.BytesIO(r.content)))

    with ThreadPoolExecutor(max_workers=sd.upload_workers()) as ex:       # up to 3 at once, like the downloads of the copies
        hashes = dict(zip(want, ex.map(thumb, want.values())))
    lines, new, picked, settled = [], {}, [], set()
    for m, (w, h, ch) in copies.items():
        cands = next((s[m] for s in steps if s.get(m)), [])
        f, why = pick(ch, [(g, hashes[g["id"]]) for g in cands if hashes.get(g["id"]) is not None])
        if why:
            lines.append("「%s」在交稿區對到兩張以上很像的圖，不猜，用文件裡的圖" % names.get(m, m))
        if f:
            picked.append((m, w, h, f))
        if f or why:
            settled.add(m)
    # Say why the others keep the copy: no clue to search by, a search with no file of the right size, or files that do not match
    blind = [m for m in looked if not any(m in s for s in steps)]
    empty = [m for m in looked if m not in blind and not any(s.get(m) for s in steps)]
    missed = [m for m in looked if any(s.get(m) for s in steps) and m not in settled]
    why_not = [msg % len(ms) for msg, ms in ((NO_CLUE, blind), (NOT_FOUND, empty), (NO_MATCH, missed)) if ms]

    def fetch(f):
        if time.monotonic() >= deadline:
            return None
        r = httpx.get(FILES + "/" + f["id"], params={"alt": "media", **COMMON}, headers=headers, timeout=180,
                      follow_redirects=True)
        r.raise_for_status()
        return clean(r.content)

    with ThreadPoolExecutor(max_workers=sd.upload_workers()) as ex:      # the originals too, up to 3 at once
        got = list(ex.map(fetch, [f for *_, f in picked]))
    for (m, w, h, f), res in zip(picked, got):
        if res is None:
            late[:] = [LATE]
            continue
        data, ext = res
        up = Image.open(io.BytesIO(data))
        if up.width * up.height <= w * h:          # squeezed under the upload limit it is no sharper than the copy
            continue
        new[m] = (os.path.splitext(m)[0] + ext, data)
        parsed.setdefault("original_names", {})[new[m][0]] = os.path.splitext(f["name"])[0]
        lines.append("「%s」改用交稿區原檔 %s（原檔 %d×%d，上傳 %d×%d；文件裡 %d×%d）"
                     % ((names.get(m, m), f["name"]) + size(f) + (up.width, up.height, w, h)))
    if new:
        parsed["zip"] = type(parsed["zip"])(new.get(k, (k, v)) for k, v in parsed["zip"].items())
        ren = {k: v[0] for k, v in new.items()}
        parsed["body_media"] = [ren.get(x, x) for x in parsed["body_media"]]
        for p in parsed["pairs"]:
            p["media"] = ren.get(p["media"], p["media"])
    return lines + why_not + [FOLDER_OUT] * drive.outside + [LIMIT] * drive.limit + late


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
    # Tab names often start with a date ("1201 山椒魚", "1103無人艇", "20260421鯨豚…"); the date is already in front of the name.
    # Four digits count only as a month and day, so a year ("2026年回顧") or an episode number ("1384 我們的島") stays.
    topic = re.sub(r"^(?:\d{8}|" + MMDD + r")[\s_\-]*", "", tab) or tab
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
    """No network: synthetic pictures, a fake Drive tree, and the swap end to end."""
    from PIL import Image
    import httpx

    def jpeg(im, q=90, exif=None):
        b = io.BytesIO()
        im.convert("RGB").save(b, "JPEG", quality=q, **({"exif": exif} if exif else {}))
        return b.getvalue()

    orig = Image.effect_mandelbrot((2400, 1600), (-2.2, -1.1, 1.0, 1.1), 60).convert("RGB")
    other = Image.effect_mandelbrot((2400, 1600), (-0.9, -0.4, -0.3, 0.0), 60).convert("RGB")
    copy = orig.resize((2048, 1365), Image.LANCZOS)
    thumb = orig.resize((220, 147), Image.LANCZOS)
    hc = dhash(Image.open(io.BytesIO(jpeg(copy, 70))))
    assert apart(hc, dhash(thumb)) <= NEAR // 2, apart(hc, dhash(thumb))
    assert apart(hc, dhash(other.resize((220, 147)))) > 2 * NEAR
    f = lambda i, w, h: {"id": i, "name": i + ".jpg", "imageMediaMetadata": {"width": w, "height": h}}
    assert fits(2048, 1365, f("a", 5472, 3648)) and fits(2048, 1365, f("a", 3648, 5472))
    assert not fits(2048, 1365, f("a", 2048, 1365)) and not fits(1024, 768, f("a", 5472, 3648))
    assert not fits(2048, 1365, f("a", 3000, 2137))                  # a different shape
    one, two = f("one", 3000, 2000), f("two", 6000, 4000)
    assert pick(0, [(one, 0)]) == (one, None) and pick(0, [(one, (1 << 200) - 1)]) == (None, None)
    assert pick(0, [(one, 0), (two, 1)]) == (two, None)             # the same picture stored twice: the larger file
    near = (1 << NEAR) - 1                                           # each NEAR bits from the copy, 2 * NEAR from each other
    assert pick(0, [(one, near), (two, near << NEAR)]) == (None, "ambiguous")
    assert pick(0, [(one, 0), (two, (1 << 40) - 1)]) == (one, None)          # the other one is too far from the copy
    ex = Image.Exif()
    ex[0x0112], ex[0x010F] = 6, "TestCam"                            # rotate 90 degrees; a camera make standing in for GPS
    data, ext = clean(jpeg(orig.rotate(90, expand=True), 95, ex.tobytes()))
    up = Image.open(io.BytesIO(data))
    assert ext == ".jpg" and not up.getexif() and up.size == (2400, 1600), (ext, dict(up.getexif()), up.size)
    # Helpers that need no Drive
    assert _quote("a'b\\c") == "a\\'b\\\\c"
    ID = "ABCDEFGHIJKLMNOPQRST"
    for link in ("https://lh3.google.com/u/0/d/%s=w2048-h1365" % ID, "https://drive.google.com/open?id=%s" % ID,
                 "https://drive.google.com/file/d/%s/view" % ID, "https://lh3.googleusercontent.com/d/%s=w100" % ID):
        assert SOURCE.search(link).group(1) == ID, link
    assert not SOURCE.search("https://lh3.googleusercontent.com/abcdefghijklmnopqrstuvwxyz0123=w100")   # not a Drive link
    y = int(time.strftime("%Y"))
    assert _date_terms("20261123 國土", "x") == ("20261123", "1123") and _date_terms("", "20260421鯨豚") == ("20260421", "0421")
    assert _date_terms("", "1123 國土綠蔭") == ("%d1123" % y, "%d1123" % (y - 1), "1123")
    assert _date_terms("", "2026年回顧") == () and _date_terms("巨木", "1384 我們的島") == ()
    # End to end on a fake shared drive DRV. ROOT holds the submission tree:
    #   PH/AR "20261203巨木 賴某攝_1.jpg" (A, found by name) and a file linked from the doc (LNK, found by its source link)
    #   PH/EV the date folder "20261203 巨木" with _MG_7.jpg (C, found through the date)
    # OUT (not under ROOT) holds a file with the same name, a folder with the same date, and a file the doc links to, each
    # a better match than the real one: none of them may ever be downloaded or have a thumbnail fetched.
    third = Image.effect_mandelbrot((2400, 1600), (-0.8, 0.05, -0.6, 0.2), 60).convert("RGB")
    LNK, OLNK = "LNK" + "x" * 20, "OLNK" + "x" * 20
    N = lambda name, parent, folder=False, w=2400, h=1600: {"name": name, "parent": parent, "folder": folder, "w": w, "h": h}
    nodes = {"TOP": N("top", None, True), "ROOT": N("1-1 交稿區", "TOP", True), "PH": N("照片", "ROOT", True),
             "AR": N("歸檔", "PH", True), "EV": N("20261203 巨木", "PH", True), "OUT": N("別人的", "TOP", True),
             "OEV": N("20261203 巨木", "OUT", True),
             "A": N("20261203巨木 賴某攝_1.jpg", "AR"), LNK: N("DSC_1.jpg", "AR"), "C": N("_MG_7.jpg", "EV"),
             "oA": N("20261203巨木 賴某攝_1.jpg", "OUT", w=4800, h=3200), OLNK: N("DSC_2.jpg", "OUT", w=4800, h=3200),
             "oC": N("_MG_7.jpg", "OEV", w=4800, h=3200)}
    small = lambda im: jpeg(im.resize((220, 147), Image.LANCZOS))
    thumbs = {"A": small(orig), "oA": small(orig), LNK: small(other), OLNK: small(other), "C": small(third), "oC": small(third)}
    fulls = {"A": jpeg(orig, 95, ex.tobytes()), LNK: jpeg(other, 95), "C": jpeg(third, 95)}
    seen = {"q": [], "thumbs": [], "full": []}

    class R:
        def __init__(self, body=None, content=b"", status=200):
            self.status_code, self.body, self.content = status, body, content

        def json(self):
            return self.body

        def raise_for_status(self):
            assert self.status_code < 400

    def meta(i):
        n = nodes[i]
        return {"id": i, "name": n["name"], "parents": [n["parent"]], "thumbnailLink": "t:" + i,
                "imageMediaMetadata": {"width": n["w"], "height": n["h"]}}

    def fake_get(url, params=None, headers=None, **kw):
        assert headers == {"Authorization": "Bearer t"}, headers
        if url.startswith("t:"):
            seen["thumbs"].append(url[2:])
            return R(content=thumbs[url[2:]])
        if url == FILES:                       # a search: one parent at most, always inside the root's drive
            q = params["q"]
            seen["q"].append(q)
            assert params["corpora"] == "drive" and params["driveId"] == "DRV" and q.count(" in parents") <= 1, params
            terms = [t.replace("\\'", "'") for t in re.findall(r"name contains '((?:[^'\\]|\\.)*)'", q)]
            par = re.search(r"'(\w+)' in parents", q)
            want = "vnd.google-apps.folder" in q
            return R({"files": [meta(i) for i, n in nodes.items() if n["parent"] and n["folder"] == want
                                and (not par or n["parent"] == par.group(1)) and (not terms or any(t in n["name"] for t in terms))]})
        fid = url[len(FILES) + 1:]
        if params.get("alt") == "media":
            seen["full"].append(fid)
            return R(content=fulls[fid])
        if fid not in nodes:
            return R(status=404)
        if params["fields"] == "driveId":
            assert fid == "ROOT"
            return R({"driveId": "DRV"})
        if params["fields"] == "parents":
            return R({"parents": [nodes[fid]["parent"]] if nodes[fid]["parent"] else []})
        return R(meta(fid))

    def cp(im, png=False):
        """The copy a Google Doc keeps: long side 2048 px, lower quality."""
        im = im.resize((2048, 1365), Image.LANCZOS)
        if not png:
            return jpeg(im, 70)
        b = io.BytesIO()
        im.save(b, "PNG")
        return b.getvalue()

    def parsed(*which, sources=None):
        """kix.a: written name, copy of A (a PNG); kix.b: default name, copy of the linked file; kix.c: default name, copy of C."""
        src = {"a": (orig, "20261203巨木 賴某攝_1", ".png"), "b": (other, "202612041203 巨木_2", ".jpg"),
               "c": (third, "202612041203 巨木_3", ".jpg")}
        got = {k: src[k] for k in which}
        z = {"kix.%s%s" % (k, e): cp(im, e == ".png") for k, (im, _, e) in got.items()}
        return {"tab_title": "1203 巨木", "zip": z, "body_media": list(z), "sources": sources or {},
                "pairs": [{"name": n, "media": "kix.%s%s" % (k, e), "caption": ""} for k, (_, n, e) in got.items()]}

    def reset():
        for v in seen.values():
            v.clear()

    link = "https://lh3.google.com/u/0/d/%s=w2048-h1365" % LNK

    saved = httpx.get
    try:
        httpx.get = fake_get
        H, scopes = {"Authorization": "Bearer t"}, "x " + DRIVE_READ
        # One doc, three images: A by its written name, the linked file by its source link, C by the date folder
        p = parsed("a", "b", "c", sources={"kix.b": link})
        lines = swap(p, H, scopes, "ROOT")
        assert len(lines) == 3 and all("文件裡 2048×1365" in x and "原檔 2400×1600" in x for x in lines), lines
        assert "20261203巨木 賴某攝_1.jpg" in lines[0] and "DSC_1.jpg" in lines[1] and "_MG_7.jpg" in lines[2], lines
        assert list(p["zip"]) == ["kix.a.jpg", "kix.b.jpg", "kix.c.jpg"] and p["body_media"] == list(p["zip"])
        assert [x["media"] for x in p["pairs"]] == list(p["zip"])
        assert p["original_names"] == {"kix.a.jpg": "20261203巨木 賴某攝_1", "kix.b.jpg": "DSC_1", "kix.c.jpg": "_MG_7"}
        for k in p["zip"]:
            up = Image.open(io.BytesIO(p["zip"][k]))
            assert up.width * up.height > 2048 * 1365 and not up.getexif(), k
        assert sorted(seen["full"]) == sorted(["A", LNK, "C"]) and sorted(seen["thumbs"]) == sorted(["A", LNK, "C"]), seen
        assert any("name contains '20261203巨木 賴某攝_1'" in q for q in seen["q"])        # the written name, as written
        assert any("vnd.google-apps.folder" in q and "name contains '1203'" in q for q in seen["q"])     # the date folders
        assert not any("OUT" in q or "oA" in q for q in seen["q"]) and not {"oA", OLNK, "oC"} & set(seen["full"] + seen["thumbs"])
        # A link to a file outside the root is dropped, and the date folders hold nothing like the picture: the copy stays, and the report says so
        reset()
        q = parsed("b", sources={"kix.b": "https://lh3.google.com/u/0/d/%s=w2048" % OLNK})
        assert swap(q, H, scopes, "ROOT") == [NO_MATCH % 1] and list(q["zip"]) == ["kix.b.jpg"]
        assert not {OLNK, "oA", "oC"} & set(seen["full"] + seen["thumbs"]), seen
        # A link to a file the account cannot see (404) is not an error; the date folder still finds the picture
        reset()
        q = parsed("c", sources={"kix.c": "https://lh3.google.com/u/0/d/%s=w2048" % ("gone" + "x" * 20)})
        assert len(swap(q, H, scopes, "ROOT")) == 1 and seen["full"] == ["C"], seen
        # More candidates than the thumbnail limit: the ones found by link and name come first, the report says it stopped
        for i in range(70):
            nodes["bulk%d" % i] = N("bulk%d.jpg" % i, "EV")
            thumbs["bulk%d" % i] = small(other)
        reset()
        p = parsed("a", "b", "c", sources={"kix.b": link})
        lines = swap(p, H, scopes, "ROOT")
        assert len(lines) == 4 and lines[-1] == LIMIT and "20261203巨木 賴某攝_1.jpg" in lines[0], lines
        assert len(seen["thumbs"]) == MAX_THUMBS and {"A", LNK, "C"} <= set(seen["thumbs"]), len(seen["thumbs"])
        for i in range(70):
            del nodes["bulk%d" % i]
        # The same picture stored twice under a matching name: the larger file wins, no ambiguity
        nodes["burst"] = N("20261203巨木 賴某攝_1 b.jpg", "AR")
        thumbs["burst"] = jpeg(orig.transpose(Image.FLIP_LEFT_RIGHT).resize((220, 147)).transpose(Image.FLIP_LEFT_RIGHT))
        fulls["burst"] = fulls["A"]
        q = parsed("a")
        assert swap(q, H, scopes, "ROOT")[0].startswith("「20261203巨木 賴某攝_1」改用")
        del nodes["burst"]
        # A tab with no date and images with no written name: the folders a "照片資料夾：" line links to are searched, one level of
        # sub-folders too, only under ROOT (a linked folder outside it is not read, and the report says so)
        nodes.update({"FOL": N("20261115 海洋", "PH", True), "SUBF": N("某某", "FOL", True), "F": N("IMG_1.jpg", "SUBF"),
                      "OFOL": N("別人的資料夾", "OUT", True), "oF": N("IMG_1.jpg", "OFOL", w=4800, h=3200)})
        thumbs.update({"F": small(third), "oF": small(third)})
        fulls["F"] = jpeg(third, 95)
        nodate = lambda folders: {"tab_title": "分頁 8", "zip": {"kix.f.jpg": cp(third)}, "body_media": ["kix.f.jpg"], "sources": {},
                                  "folders": folders, "pairs": [{"name": "20261207分頁 8_1", "media": "kix.f.jpg", "caption": ""}]}
        reset()
        lines = swap(nodate(["OFOL", "FOL"]), H, scopes, "ROOT")
        assert len(lines) == 2 and "改用交稿區原檔 IMG_1.jpg" in lines[0] and lines[1] == FOLDER_OUT and seen["full"] == ["F"], (lines, seen)
        assert "oF" not in seen["full"] + seen["thumbs"] and not any("OFOL" in x for x in seen["q"]), seen
        # Nothing to search by (no link, no folder, no written name, no date): nothing is searched and the report says why and what to add
        reset()
        q = nodate([])
        assert swap(q, H, scopes, "ROOT") == [NO_CLUE % 1] and not seen["q"] and list(q["zip"]) == ["kix.f.jpg"], seen
        # A dry run searches nothing: it says so, and counts the images with no clue
        assert preview(nodate([])) == [DRY, NO_CLUE % 1] and preview(nodate(["FOL"])) == [DRY]
        assert preview({"tab_title": "分頁 8", "pairs": []}) == []
        # A written name with no such file, and nothing else to go by: no file of the right size was found
        reset()
        q = nodate([])
        q["pairs"][0]["name"] = "沒有這張圖"
        assert swap(q, H, scopes, "ROOT") == [NOT_FOUND % 1], seen
        for k in ("FOL", "SUBF", "F", "OFOL", "oF"):
            del nodes[k]
        # Past the time budget no lookup or download starts: the copies stay and the report says why
        reset()
        globals()["BUDGET"] = 0
        try:
            q = parsed("a", "c")
            assert swap(q, H, scopes, "ROOT") == [LATE] and list(q["zip"]) == ["kix.a.png", "kix.c.jpg"] and not seen["full"], seen
        finally:
            globals()["BUDGET"] = 25
        # No scope: nothing is searched; any error keeps the copies
        reset()
        q = parsed("a")
        assert swap(q, H, "x", "ROOT") == [NO_SCOPE] and not seen["q"] and list(q["zip"]) == ["kix.a.png"]
        httpx.get = lambda *a, **k: (_ for _ in ()).throw(httpx.ConnectError("x"))
        q = parsed("a")
        assert swap(q, H, scopes, "ROOT") == ["找交稿區原圖時出錯（ConnectError），這次用文件裡的圖"]
        assert list(q["zip"]) == ["kix.a.png"]
    finally:
        httpx.get = saved
    # Naming images that have no written file name
    named = {"tab_title": "巨木", "original_names": {"m3": "20260605巨木 等身照 翔攝1", "m4": "_MG_9375"}, "pairs": [
        {"name": "20261203巨木_1", "media": "m1", "caption": "樹冠。攝影：賴某某"},
        {"name": "20261203巨木_2", "media": "m2", "caption": "會議現場。圖片來源：某機構 提供"},
        {"name": "20261203巨木_3", "media": "m3", "caption": "等身照。攝影：某某"},
        {"name": "20261203巨木_4", "media": "m4", "caption": "（圖／某基金會）"},
        {"name": "20261203巨木_5", "media": "m5", "caption": "沒有出處"},
        {"name": "20260214光電 廢棄物 台北 H攝_1", "media": "m6", "caption": "攝影：某某"}]}
    name_defaults(named)
    assert [p["name"] for p in named["pairs"]] == [
        "20261203巨木 賴某某攝_1", "20261203巨木 某機構提供_2", "20260605巨木 等身照 翔攝1", "20261203巨木 某基金會_4",
        "20261203巨木_5", "20260214光電 廢棄物 台北 H攝_1"], [p["name"] for p in named["pairs"]]
    dated = {"tab_title": "1201 山椒魚", "pairs": [{"name": "202612031201 山椒魚_1", "media": "m", "caption": "攝影：某某"},
                                                   {"name": "202612031201 山椒魚_2", "media": "n", "caption": ""}]}
    name_defaults(dated)
    assert [p["name"] for p in dated["pairs"]] == ["20261203山椒魚 某某攝_1", "20261203山椒魚_2"], dated
    for tab, want in (("20260421鯨豚擱淺研究", "20261204鯨豚擱淺研究_1"), ("20260730-沃旭報告", "20261204沃旭報告_1"),
                      ("2026年回顧", "202612042026年回顧_1"), ("1103無人艇演示", "20261204無人艇演示_1"),
                      ("1384 我們的島", "202612041384 我們的島_1")):  # a year or an episode number is part of the topic
        one = {"tab_title": tab, "pairs": [{"name": "20261204%s_1" % tab, "media": "m", "caption": ""}]}
        name_defaults(one)
        assert one["pairs"][0]["name"] == want, (tab, one["pairs"][0]["name"])


if __name__ == "__main__":
    _selfcheck()
    print("gdoc_originals selfcheck ok")
