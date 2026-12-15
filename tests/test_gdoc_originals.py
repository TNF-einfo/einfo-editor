"""Selftests of gdoc_originals.py, moved out of it (spec 022). The module is M; names it rebinds at run time are always
read and written as M.<name>, never imported by name."""
import io
import re
import time

import gdoc_originals as M
from gdoc_originals import (  # noqa: F401
    DRIVE_READ,
    DRY,
    FILES,
    FOLDER_OUT,
    LATE,
    LIMIT,
    MAX_THUMBS,
    NEAR,
    NOT_FOUND,
    NO_CLUE,
    NO_MATCH,
    NO_SCOPE,
    NOT_LARGER,
    SAME_PCT,
    SOURCE,
    UNCHECKED,
    _date_terms,
    _quote,
    apart,
    clean,
    dhash,
    fits,
    name_defaults,
    pct,
    pick,
    preview,
    swap,
)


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
    assert SAME_PCT == 90 and pct(0) == 100 and pct(NEAR) >= SAME_PCT - 1 and pct(NEAR + 1) < SAME_PCT, (pct(NEAR), pct(NEAR + 1))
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
            return R(content=thumbs[url[2:]]) if url[2:] in thumbs else R(status=404)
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
        assert not any("壓到" in x for x in lines), lines          # no original is over the upload limit: nothing to say about size
        # An original over the upload limit says how far it was compressed, in the words the upload uses; the two steps are timed
        reset()
        raw = len(fulls["A"])
        M.sd.MAX_BYTES, timed = raw * 9 // 10, {}               # a limit the file is just over: quality drops, the size in pixels stays
        try:
            lines = swap(parsed("a"), H, scopes, "ROOT", timed)
        finally:
            M.sd.MAX_BYTES = 2_000_000
        got = re.search(r"，原 ([\d.]+) MB 壓到 ([\d.]+) MB；文件裡 2048×1365）", lines[0])
        assert got and got.group(1) == "%.1f" % (raw / 1e6) and float(got.group(2)) * 1e6 <= raw * 9 // 10 + 5e4, (raw, lines)
        assert list(timed) == ["找原檔", "下載原檔並壓縮"] and all(isinstance(v, float) for v in timed.values()), timed
        timed.clear()
        swap(parsed("a"), H, "x", "ROOT", timed)                    # no scope: nothing is searched or downloaded, nothing is timed
        assert not timed, timed
        # A link to a file outside the root is dropped, and the date folders hold nothing like the picture: the copy stays, and the report says so
        reset()
        q = parsed("b", sources={"kix.b": "https://lh3.google.com/u/0/d/%s=w2048" % OLNK})
        lines = swap(q, H, scopes, "ROOT")
        assert len(lines) == 1 and lines[0].startswith("「202612041203 巨木_2」在交稿區比對了 1 個") and "最像的 _MG_7.jpg" in lines[0], lines
        assert "要 %d%% 以上" % SAME_PCT in lines[0] and SAME_PCT == 90 and list(q["zip"]) == ["kix.b.jpg"], lines
        assert not {OLNK, "oA", "oC"} & set(seen["full"] + seen["thumbs"]), seen
        # The linked file is the same picture at the copy's own size (the doc already holds the original's full size): the report
        # says so with both sizes, not that the other candidates (here _MG_7 in the date folder) failed to match
        SAME = "SAME" + "x" * 20
        nodes[SAME] = N("都市林.jpg", "AR", w=2048, h=1365)
        thumbs[SAME] = small(other)
        reset()
        q = parsed("b", sources={"kix.b": "https://lh3.google.com/u/0/d/%s=w2048" % SAME})
        assert swap(q, H, scopes, "ROOT") == [NOT_LARGER % ("202612041203 巨木_2", "都市林.jpg", 2048, 1365, 2048, 1365)], seen
        assert not seen["full"] and SAME in seen["thumbs"], seen
        # Past the thumbnail limit as well: that file is fetched outside the limit, so it neither pushes a candidate out nor
        # leaves the limit in the report, every image having an answer
        for i in range(70):
            nodes["far%d" % i] = N("far%d.jpg" % i, "EV")
            thumbs["far%d" % i] = small(third)
        reset()
        lines = swap(parsed("b", sources={"kix.b": "https://lh3.google.com/u/0/d/%s=w2048" % SAME}), H, scopes, "ROOT")
        assert lines == [NOT_LARGER % ("202612041203 巨木_2", "都市林.jpg", 2048, 1365, 2048, 1365)], lines
        assert len(seen["thumbs"]) == MAX_THUMBS + 1 and SAME in seen["thumbs"], len(seen["thumbs"])
        for i in range(70):
            del nodes["far%d" % i], thumbs["far%d" % i]
        thumbs[SAME] = small(third)               # the same size but another picture: the search result is reported as before
        reset()
        assert "比對了 1 個" in swap(parsed("b", sources={"kix.b": "https://lh3.google.com/u/0/d/%s=w2048" % SAME}), H, scopes, "ROOT")[0]
        del nodes[SAME], thumbs[SAME]
        # A link to a file the account cannot see (404) is not an error; the date folder still finds the picture
        reset()
        q = parsed("c", sources={"kix.c": "https://lh3.google.com/u/0/d/%s=w2048" % ("gone" + "x" * 20)})
        assert len(swap(q, H, scopes, "ROOT")) == 1 and seen["full"] == ["C"], seen
        # More candidates than the thumbnail limit: the ones found by link and name come first. Every image found its original,
        # so the limit is not reported; with C listed after the others it is not compared, and then the report says so
        for i in range(70):
            nodes["bulk%d" % i] = N("bulk%d.jpg" % i, "EV")
            thumbs["bulk%d" % i] = small(other)
        reset()
        p = parsed("a", "b", "c", sources={"kix.b": link})
        lines = swap(p, H, scopes, "ROOT")
        assert len(lines) == 3 and LIMIT not in lines and "20261203巨木 賴某攝_1.jpg" in lines[0], lines
        assert len(seen["thumbs"]) == MAX_THUMBS and {"A", LNK, "C"} <= set(seen["thumbs"]), len(seen["thumbs"])
        nodes["C"] = nodes.pop("C")
        reset()
        lines = swap(parsed("c"), H, scopes, "ROOT")
        assert len(lines) == 2 and "比對了 %d 個" % MAX_THUMBS in lines[0] and lines[1] == LIMIT and "C" not in seen["thumbs"], lines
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
        # A candidate whose thumbnail cannot be had is not compared, and the report says that instead of a failed match
        del thumbs["F"]
        reset()
        assert swap(nodate(["FOL"]), H, scopes, "ROOT") == [UNCHECKED % ("20261207分頁 8_1", 1)] and not seen["full"], seen
        thumbs["F"] = small(third)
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
        # The written name finds the same picture at the copy's size and nothing else is found: only that is said
        nodes["SAMEN"] = N("海岸同尺寸.jpg", "AR", w=2048, h=1365)
        thumbs["SAMEN"] = small(third)
        reset()
        q["pairs"][0]["name"] = "海岸同尺寸"
        assert swap(q, H, scopes, "ROOT") == [NOT_LARGER % ("海岸同尺寸", "海岸同尺寸.jpg", 2048, 1365, 2048, 1365)], seen
        del nodes["SAMEN"], thumbs["SAMEN"]
        for k in ("FOL", "SUBF", "F", "OFOL", "oF"):
            del nodes[k]
        # Past the time budget no lookup or download starts: the copies stay and the report says why
        reset()
        vars(M)["BUDGET"] = 0
        try:
            q = parsed("a", "c")
            assert swap(q, H, scopes, "ROOT") == [LATE] and list(q["zip"]) == ["kix.a.png", "kix.c.jpg"] and not seen["full"], seen
        finally:
            vars(M)["BUDGET"] = 25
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
                      ("1384 我們的島", "202612041384 我們的島_1"),  # a year or an episode number is part of the topic
                      ("261125大地藝術季", "20261204大地藝術季_1"), ("261325 專題", "20261204261325 專題_1"),
                      ("2611251大地", "202612042611251大地_1"),    # six digits count only as a date (YYMMDD), and not inside a longer run
                      ("12015 專題", "2026120412015 專題_1"), ("121325 專題", "20261204121325 專題_1"),
                      ("202604211大地", "20261204202604211大地_1"), ("121125大地", "20261204大地_1")):
        one = {"tab_title": tab, "pairs": [{"name": "20261204%s_1" % tab, "media": "m", "caption": ""}]}
        name_defaults(one)
        assert one["pairs"][0]["name"] == want, (tab, one["pairs"][0]["name"])
