"""Selftests of watermark.py and of the watermark markers in einfo_submit.py / submit_gdoc.py (spec 025). No network."""
import io
import os
import sys

import einfo_submit as M
import watermark
from einfo_submit import extract_watermark


def _img(fmt, size=(400, 300), mode="RGB", color=(30, 90, 60), **kw):
    from PIL import Image
    out = io.BytesIO()
    Image.new(mode, size, color if mode in ("RGB", "RGBA") else 0).save(out, fmt, **kw)
    return out.getvalue()


def _animation():
    from PIL import Image
    out = io.BytesIO()
    Image.new("RGB", (20, 20), (255, 0, 0)).save(out, "GIF", save_all=True, append_images=[Image.new("RGB", (20, 20), (0, 0, 255))])
    return out.getvalue()


def _photo(size=(1200, 900), light=False):
    """A picture with texture, so the check meets more than flat colour; `light` is pale paving, where the logo has little to stand out from."""
    from PIL import Image
    off = (170, 185, 175) if light else (20, 50, 30)
    return Image.merge("RGB", [Image.effect_noise(size, 40).point(lambda v, o=o: min(255, v // (4 if light else 2) + o)) for o in off])


def _jpg(im, q=90):
    out = io.BytesIO()
    im.save(out, "JPEG", quality=q)
    return out.getvalue()


def _corner_box(w, h, left=False):
    """The box the logo should cover, from the same ratios (side and bottom margins are a fraction of the width)."""
    lw = round(w * watermark.LOGO_W)
    lh = round(lw * 376 / 1818)
    x1, y1 = (round(w * watermark.MARGIN_R) + lw) if left else w - round(w * watermark.MARGIN_R), h - round(w * watermark.MARGIN_B)
    return x1 - lw, y1 - lh, x1, y1


def _refused(data, fn=None):
    try:
        (fn or watermark.apply)(data)
    except ValueError as e:
        return str(e)
    return None


def _selfcheck_apply():
    from PIL import Image, ImageChops
    # a JPEG keeps its size and format, changes only the logo's corner, and keeps its EXIF
    ex = Image.Exif()
    ex[271] = "TestCam"
    src = _img("JPEG", (800, 600), exif=ex.tobytes())
    out = watermark.apply(src)
    a, b = Image.open(io.BytesIO(src)), Image.open(io.BytesIO(out))
    assert b.format == "JPEG" and b.size == a.size == (800, 600), (b.format, b.size)
    assert b.getexif().get(271) == "TestCam", dict(b.getexif())
    diff = ImageChops.difference(a.convert("RGB"), b.convert("RGB")).convert("L").point(lambda v: 255 if v > 40 else 0)
    x0, y0, x1, y1 = _corner_box(800, 600)
    assert diff.getbbox() and x0 - 3 <= diff.getbbox()[0] and diff.getbbox()[2] <= x1 + 3 and y0 - 3 <= diff.getbbox()[1] \
        and diff.getbbox()[3] <= y1 + 3, (diff.getbbox(), (x0, y0, x1, y1))
    assert abs((diff.getbbox()[2] - diff.getbbox()[0]) / 800 - watermark.LOGO_W) < 0.01, "logo width is 22.75% of the image width"
    assert b.convert("RGB").getpixel((5, 5)) == a.convert("RGB").getpixel((5, 5)), "outside the corner nothing changes"
    # spec 031: bottom-left is the same logo, size and margins, mirrored in position only
    c = Image.open(io.BytesIO(watermark.apply(src, left=True)))
    box = ImageChops.difference(a.convert("RGB"), c.convert("RGB")).convert("L").point(lambda v: 255 if v > 40 else 0).getbbox()
    x0, y0, x1, y1 = _corner_box(800, 600, left=True)
    assert box and x0 - 3 <= box[0] and box[2] <= x1 + 3 and y0 - 3 <= box[1] and box[3] <= y1 + 3, (box, (x0, y0, x1, y1))
    rbox = diff.getbbox()
    assert abs(box[0] - (800 - rbox[2])) <= 3 and abs(box[2] - box[0] - (rbox[2] - rbox[0])) <= 2 and abs(box[3] - rbox[3]) <= 1, (box, rbox)
    flat_l = ImageChops.difference(Image.open(io.BytesIO(watermark.apply(_img("JPEG", (4000, 100)), left=True))).convert("RGB"),
                                   Image.new("RGB", (4000, 100), (30, 90, 60))).convert("L").point(lambda v: 255 if v > 60 else 0).getbbox()
    assert flat_l and flat_l[0] < 2000 and flat_l[3] <= 100, flat_l
    # a rotated phone photo is turned upright first and no longer carries the orientation tag, so the logo lands where the viewer sees the corner
    ex = Image.Exif()
    ex[274] = 6
    rot = Image.open(io.BytesIO(watermark.apply(_img("JPEG", (300, 200), exif=ex.tobytes()))))
    assert rot.size == (200, 300) and not rot.getexif().get(274), (rot.size, dict(rot.getexif()))
    # PNG: its alpha channel stays; one without alpha stays without
    t = Image.open(io.BytesIO(watermark.apply(_img("PNG", (400, 300), "RGBA", (10, 20, 30, 0)))))
    assert t.format == "PNG" and t.mode == "RGBA" and t.getpixel((5, 5))[3] == 0 and t.getchannel("A").getbbox() is not None, t.mode
    assert Image.open(io.BytesIO(watermark.apply(_img("PNG")))).mode == "RGB"
    # WebP: an opaque one is saved without an alpha channel, a transparent one keeps it
    assert Image.open(io.BytesIO(watermark.apply(_img("WEBP")))).mode == "RGB"
    assert Image.open(io.BytesIO(watermark.apply(_img("WEBP", (400, 300), "RGBA", (10, 20, 30, 0))))).mode == "RGBA"
    # a still GIF without transparency stays a GIF; one with transparency is refused with a reason instead of losing it
    assert Image.open(io.BytesIO(watermark.apply(_img("GIF")))).format == "GIF"
    clear = io.BytesIO()
    Image.new("P", (400, 300), 0).save(clear, "GIF", transparency=0)
    assert "透明" in (_refused(clear.getvalue()) or ""), "a transparent GIF"
    # an MPO (a phone's JPEG with a preview frame) is a still picture, not an animation
    mpo = io.BytesIO()
    Image.new("RGB", (400, 300), (30, 90, 60)).save(mpo, "MPO", save_all=True, append_images=[Image.new("RGB", (100, 75))])
    assert Image.open(io.BytesIO(mpo.getvalue())).n_frames == 2 and Image.open(io.BytesIO(watermark.apply(mpo.getvalue()))).format == "JPEG"
    # a 16-bit grey PNG is scaled to 8 bits (it used to clamp to white), a CMYK JPEG becomes RGB, a profile of another colour space is dropped
    g16 = io.BytesIO()
    Image.new("I;16", (400, 300), 40000).save(g16, "PNG")
    g = Image.open(io.BytesIO(watermark.apply(g16.getvalue())))
    assert g.mode == "RGB" and abs(g.getpixel((5, 5))[0] - 156) <= 2, (g.mode, g.getpixel((5, 5)))
    cmyk = io.BytesIO()
    Image.new("CMYK", (400, 300), (0, 0, 0, 0)).save(cmyk, "JPEG")
    assert Image.open(io.BytesIO(watermark.apply(cmyk.getvalue()))).mode == "RGB"
    from PIL import ImageCms
    lab = ImageCms.ImageCmsProfile(ImageCms.createProfile("LAB")).tobytes()
    srgb = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    assert not Image.open(io.BytesIO(watermark.apply(_img("JPEG", icc_profile=lab)))).info.get("icc_profile"), "a profile that is not RGB is not written back"
    assert Image.open(io.BytesIO(watermark.apply(_img("JPEG", icc_profile=srgb)))).info.get("icc_profile"), "an RGB profile is kept"
    # a very low, wide picture: the logo shrinks to fit and is never cut off; too small, over the pixel cap, too big a file: left alone with a reason
    flat = Image.open(io.BytesIO(watermark.apply(_img("JPEG", (4000, 100)))))
    cover = ImageChops.difference(flat.convert("RGB"), Image.new("RGB", flat.size, (30, 90, 60))).convert("L").point(lambda v: 255 if v > 60 else 0).getbbox()
    assert cover and 0 <= cover[1] and cover[3] <= flat.height and cover[3] - cover[1] >= 0.3 * flat.height, cover
    assert "太小" in _refused(_img("JPEG", (150, 100))), "too small"
    saved = watermark.MAX_PIXELS, watermark.MAX_BYTES
    try:
        watermark.MAX_PIXELS = 100_000
        assert "太大" in _refused(_img("JPEG", (800, 600))), "over the pixel cap, judged from the header"
        watermark.MAX_PIXELS, watermark.MAX_BYTES = saved[0], 1000
        assert "太大" in _refused(_img("JPEG", (800, 600)))
    finally:
        watermark.MAX_PIXELS, watermark.MAX_BYTES = saved
    # what cannot be marked is refused, for the caller to say so
    for bad in (_animation(), _img("BMP"), b"not an image"):
        try:
            watermark.apply(bad)
        except Exception:
            continue
        raise AssertionError("an animation, an unknown format and a non-image must be refused")
    # the logo is found next to the module or, in a frozen binary, in its bundle folder
    here, meipass = watermark.__file__, getattr(sys, "_MEIPASS", None)
    try:
        watermark.__file__ = os.path.join(os.path.dirname(here), "nowhere", "watermark.py")
        sys._MEIPASS = os.path.dirname(here)
        assert os.path.exists(watermark._logo_path())
    finally:
        watermark.__file__ = here
        if meipass is None:
            del sys._MEIPASS
        else:
            sys._MEIPASS = meipass


def _selfcheck_detect():
    """Our own output is found (also on pale, busy ground and when placed a little differently by hand); bright corners, white text and white
    patches are not."""
    from PIL import Image, ImageDraw
    plain = _jpg(_photo())
    assert not watermark.detect(plain), "an unmarked picture"
    assert watermark.detect(watermark.apply(plain)), "our own output"
    for size in ((800, 600), (4000, 3000)):
        assert watermark.detect(watermark.apply(_jpg(_photo(size)))), size
    light = _jpg(_photo(light=True))
    assert not watermark.detect(light) and watermark.detect(watermark.apply(light)), "pale ground: the check goes by the logo's shape, not by brightness"
    assert watermark.detect(watermark.apply(_img("PNG", (1200, 900), "RGBA", (0, 0, 0, 0)))), "a transparent picture is read on black"
    logo = watermark._logo()
    for scale, mr, mb in ((0.21, 0.03, 0.04), (0.245, 0.043, 0.033)):          # put on by hand, not at our geometry
        im = _photo().convert("RGBA")
        lg = logo.resize((round(1200 * scale), round(1200 * scale * logo.height / logo.width)), Image.LANCZOS)
        im.alpha_composite(lg, (1200 - round(1200 * mr) - lg.width, 900 - round(1200 * mb) - lg.height))
        assert watermark.detect(_jpg(im.convert("RGB"))), (scale, mr, mb)
    assert watermark.detect(watermark.apply(plain)[:-3000]) in (True, False)    # a truncated file does not raise
    # negatives: a corner that is bright all over, white text that is not the logo, a white patch the size of the logo
    sky = Image.new("RGB", (1200, 900))
    d = ImageDraw.Draw(sky)
    for y in range(900):
        d.line([(0, y), (1200, y)], fill=(200 + y // 18, 225 + y // 40, 250))
    text = _photo()
    ImageDraw.Draw(text).text((700, 760), "Environmental Information Center\n" * 3, fill=(255, 255, 255))
    patch = _photo()
    ImageDraw.Draw(patch).rectangle((1200 - 45 - 273, 900 - 45 - 56, 1155, 855), fill=(255, 255, 255))
    for name, im in (("all white", Image.new("RGB", (1200, 900), (255, 255, 255))), ("bright sky", sky), ("white text", text), ("white patch", patch),
                     ("snow", Image.effect_noise((1200, 900), 12).point(lambda v: 230 + v // 10).convert("RGB")),
                     ("flat grey", Image.new("RGB", (1200, 900), (120, 120, 120)))):
        assert not watermark.detect(_jpg(im)), name
    for bad in (b"not an image", _animation(), _img("JPEG", (100, 80))):      # unreadable, animated, too small to hold the logo
        assert watermark.detect(bad) is False
    assert watermark.score(_img("JPEG", (150, 100))) is None and watermark.score(b"x") is None, "score() on what cannot hold the logo does not raise"
    # one decode for both steps: process says ALREADY and hands the bytes back untouched, or marks
    marked = watermark.apply(plain)
    assert watermark.process(marked) == (marked, watermark.ALREADY)
    out, state = watermark.process(plain)
    assert state is True and out != plain and watermark.detect(out)
    # spec 031: a logo in the bottom-left corner is found too, whichever corner was asked for; the other corner alone does not count
    for size in ((1200, 900), (800, 600), (4000, 3000)):
        left = watermark.apply(_jpg(_photo(size)), left=True)
        assert watermark.detect(left), size
        assert watermark.process(left) == (left, watermark.ALREADY) and watermark.process(left, left=True) == (left, watermark.ALREADY), size
    assert watermark.detect(watermark.apply(light, left=True)), "pale ground, bottom-left"
    im = _photo().convert("RGBA")                                              # put on by hand on the left, not at our geometry
    lg = logo.resize((round(1200 * 0.215), round(1200 * 0.215 * logo.height / logo.width)), Image.LANCZOS)
    im.alpha_composite(lg, (round(1200 * 0.045), 900 - round(1200 * 0.035) - lg.height))
    assert watermark.detect(_jpg(im.convert("RGB"))), "by hand, bottom-left"
    s_left, s_right = watermark.score(watermark.apply(plain, left=True), left=True), watermark.score(watermark.apply(plain, left=True))
    assert watermark._is_mark((s_left[0], [s_left[1]] * 4, s_left[2], s_left[3])) and s_right[0] < watermark.MIN_NCC, (s_left, s_right)
    mirrored = Image.open(io.BytesIO(watermark.apply(plain))).transpose(Image.FLIP_LEFT_RIGHT)   # a mirrored logo is not ours
    assert watermark.score(_jpg(mirrored), left=True)[0] < watermark.MIN_NCC
    out, state = watermark.process(plain, left=True)
    assert state is True and out == watermark.apply(plain, left=True)


def _selfcheck_markers():
    items = [("p", "正文。"), ("p", "【圖片】a"), ("p", "【圖說】甲。（加浮水印）攝影：某某"), ("h3", "小標"),
             ("p", "【圖片】b"), ("p", "【圖說】乙。攝影：某某"), ("p", "【圖片】c"), ("p", "【圖說】(加浮水印)")]
    pairs = M._pair_images(items, ["m1", "m2", "m3"])
    base = {"items": items, "pairs": pairs, "spans": {3: [(0, 2, "link", "x")]}}
    one = extract_watermark(base)
    assert [p["watermark"] for p in one["pairs"]] == [True, False, True], one["pairs"]
    assert [p["caption"] for p in one["pairs"]] == ["甲。攝影：某某", "乙。攝影：某某", ""], one["pairs"]
    assert one["items"] == [("p", "正文。"), ("p", "【圖片】a"), ("p", "【圖說】甲。攝影：某某"), ("h3", "小標"),
                            ("p", "【圖片】b"), ("p", "【圖說】乙。攝影：某某"), ("p", "【圖片】c")], one["items"]   # a caption that was only the marker is gone
    assert items[2] == ("p", "【圖說】甲。（加浮水印）攝影：某某") and "watermark" not in pairs[0], "the input is not changed"
    assert [one["items"][p["idx"]][1] for p in one["pairs"]] == ["【圖片】a", "【圖片】b", "【圖片】c"], "idx still points at the image lines"
    # spaces inside the brackets are allowed
    sp = extract_watermark({"items": [("p", "【圖片】a"), ("p", "【圖說】甲（ 加浮水印 ）乙")], "pairs": [{"idx": 0, "name": "a", "caption": "甲（ 加浮水印 ）乙", "media": "m"}]})
    assert sp["pairs"][0]["watermark"] and sp["items"][1] == ("p", "【圖說】甲乙"), sp["items"]
    # a style on a caption line shifts with the text: what follows the marker keeps its place
    text = "【圖說】甲（加浮水印）乙丙。攝影：某"
    shift = extract_watermark({"items": [("p", "【圖片】a"), ("p", text)], "spans": {1: [(text.index("乙"), text.index("乙") + 2, "link", "u")]},
                               "pairs": [{"idx": 0, "name": "a", "caption": text[4:], "media": "m"}]})
    s0, e0, _, _ = shift["spans"][1][0]
    assert shift["items"][1][1][s0:e0] == "乙丙", shift
    # a body line marks every picture and leaves the body; indexes, spans and pairs shift with it
    items2 = [("p", "正文。"), ("p", "全文圖片加浮水印"), ("p", "【圖片】a"), ("p", "【圖說】甲。攝影：某某"), ("p", "尾。"), ("p", "【圖片】b")]
    two = extract_watermark({"items": items2, "pairs": M._pair_images(items2, ["m1", "m2"]), "spans": {4: [(0, 1, "link", "x")]}})
    assert [t for _, t in two["items"]] == ["正文。", "【圖片】a", "【圖說】甲。攝影：某某", "尾。", "【圖片】b"], two["items"]
    assert [(p["idx"], p["watermark"]) for p in two["pairs"]] == [(1, True), (4, True)] and list(two["spans"]) == [3], (two["pairs"], two["spans"])
    assert extract_watermark({"items": [("p", "　＃全文圖片加浮水印：\v"), ("p", "x")], "pairs": []})["items"] == [("p", "x")], "spaces and a colon around the line do not matter"
    # the line counts only above the writer's workspace: what is below never reaches the draft and must not decide for the part that does
    items3 = [("p", "正文。"), ("p", "【圖片】a"), ("p", "【圖說】甲。攝影：某某"), ("p", "備用標"), ("p", "全文圖片加浮水印")]
    three = extract_watermark({"items": items3, "pairs": M._pair_images(items3, ["m1"])})
    assert not three["pairs"][0].get("watermark") and ("p", "全文圖片加浮水印") in three["items"], three
    # without a marker the manuscript comes back as it was, and a sentence that only mentions the words is body text
    plain = {"items": [("p", "他說全文圖片加浮水印很好。"), ("p", "【圖片】a"), ("p", "【圖說】攝影：某某")], "pairs": []}
    plain["pairs"] = M._pair_images(plain["items"], ["m"])
    assert extract_watermark(plain) is plain
    # what still says 加浮水印 after the markers were taken out is reported (a full stop after the line, a marker in the wrong place)
    left = M._watermark_left([("p", "正文。"), ("p", "全文圖片加浮水印。"), ("p", "【圖說】甲，浮水印加浮水印"), ("table", "[表格：請人工處理]")])
    assert len(left) == 2 and "全文圖片加浮水印。" in left[0], left
    assert not M._watermark_left(one["items"])
    assert "watermark_left" not in str(one["pairs"]), "without 左 every mark is bottom-right"
    # spec 031: 左 (or 左下, with or without a comma) after the words puts the logo bottom-left; the marker still leaves the caption
    caps = ["甲（加浮水印，左）", "乙(加浮水印 左下)", "丙（ 加浮水印、右 ）", "丁（加浮水印）", "戊（加浮水印,左）"]
    side = {"items": [x for i, c in enumerate(caps) for x in (("p", "【圖片】%d" % i), ("p", "【圖說】" + c))],
            "pairs": [{"idx": 2 * i, "name": str(i), "caption": c, "media": "m%d" % i} for i, c in enumerate(caps)]}
    got = extract_watermark(side)
    assert [(p["watermark"], bool(p.get("watermark_left"))) for p in got["pairs"]] == [(True, True), (True, True), (True, False), (True, False), (True, True)], got["pairs"]
    assert [p["caption"] for p in got["pairs"]] == ["甲", "乙", "丙", "丁", "戊"] and not M._watermark_left(got["items"]), got["items"]
    # a body line with 左 sends every picture left; a picture's own 右 wins, a picture's plain marker follows the line
    for line in ("全文圖片加浮水印，左", "全文圖片加浮水印（左）", "＃全文圖片加浮水印 左下："):
        items4 = [("p", line), ("p", "【圖片】a"), ("p", "【圖說】甲（加浮水印，右）"), ("p", "【圖片】b"), ("p", "【圖說】乙（加浮水印）"), ("p", "【圖片】c")]
        four = extract_watermark({"items": items4, "pairs": M._pair_images(items4, ["m1", "m2", "m3"])})
        assert [(p["name"], bool(p.get("watermark_left"))) for p in four["pairs"]] == [("a", False), ("b", True), ("c", True)], (line, four["pairs"])
        assert all(p["watermark"] for p in four["pairs"]) and four["items"][0] == ("p", "【圖片】a"), four["items"]
    assert not extract_watermark({"items": [("p", "全文圖片加浮水印左邊"), ("p", "x")], "pairs": []}).get("pairs"), "other words after it are not a marker"
    # a dry run reports which ones go bottom-left
    p2 = {"title": "題", "meta": {}, "spans": {}, "body_media": [], "zip": None, "items": [("p", "正文。"), ("p", "【圖片】a"), ("p", "【圖片】b")],
          "pairs": [{"idx": 1, "name": "a", "caption": "", "media": "m", "watermark": True, "watermark_left": True},
                    {"idx": 2, "name": "b", "caption": "", "media": "n", "watermark": True}]}
    rep2 = M.submit_parsed(p2, {"warnings": [], "todo": []}, dry_run=True)
    assert rep2["watermark"] == ["a", "b"] and rep2["watermark_left"] == ["a"] and rep2["images"][0]["watermark_left"] and "watermark_left" not in rep2["images"][1], rep2
    # a dry run on that manuscript reports it, and lists only the marked pictures that have a file
    parsed = {"title": "題", "meta": {}, "spans": {}, "body_media": [], "zip": None,
              "items": [("p", "正文。"), ("p", "全文圖片加浮水印。"), ("p", "【圖片】a"), ("p", "【圖片】b")],
              "pairs": [{"idx": 2, "name": "a", "caption": "", "media": "m", "watermark": True},
                        {"idx": 3, "name": "b", "caption": "", "media": None, "watermark": True}]}
    rep = M.submit_parsed(parsed, {"warnings": [], "todo": []}, dry_run=True)
    assert rep["watermark"] == ["a"] and [bool(i.get("watermark")) for i in rep["images"]] == [True, False] and "watermark_left" not in rep, rep
    assert any("全文圖片加浮水印。" in w for w in rep["warnings"]), rep["warnings"]


def _selfcheck_parse():
    """Both inputs take the markers out while parsing, so file names, the report and the draft never see them."""
    import zipfile
    import tempfile
    import submit_gdoc
    w = M.W.strip("{}")
    para = lambda t, style="": ('<w:p>%s<w:r><w:t>%s</w:t></w:r></w:p>' % ('<w:pPr><w:pStyle w:val="%s"/></w:pPr>' % style if style else "", t))
    pic = '<w:p><w:r><w:drawing><a:blip xmlns:a="%s" xmlns:r="%s" r:embed="rId1"/></w:drawing></w:r></w:p>' % (M.A.strip("{}"), M.REL.strip("{}"))
    body = para("主標", "Heading2") + para("第一段。") + pic + para("【圖片】a") + para("【圖說】甲。（加浮水印）攝影：某某") + para("全文圖片加浮水印")
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "t.docx")
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("word/document.xml", '<w:document xmlns:w="%s"><w:body>%s</w:body></w:document>' % (w, body))
            z.writestr("word/styles.xml", '<w:styles xmlns:w="%s"><w:style w:styleId="Heading2"><w:name w:val="heading 2"/></w:style></w:styles>' % w)
            z.writestr("word/_rels/document.xml.rels", '<Relationships><Relationship Id="rId1" Target="media/a.png"/></Relationships>')
            z.writestr("word/media/a.png", _img("PNG"))
        got = M.parse_docx(path)
        got["zip"].close()
        r = M.submit(path, dry_run=True)
    assert [t for _, t in got["items"]] == ["第一段。", "【圖片】a", "【圖說】甲。攝影：某某"], got["items"]
    assert got["pairs"][0]["watermark"] and got["pairs"][0]["caption"] == "甲。攝影：某某", got["pairs"]
    assert r["watermark"] == ["a"] and r["images"][0]["watermark"] is True, r
    # a Google Doc: the layout with a title label and the loose one
    p = lambda t, img=None: {"paragraph": {"paragraphStyle": {"namedStyleType": "NORMAL_TEXT"},
                                           "elements": ([{"textRun": {"content": t + "\n", "textStyle": {}}}] if t else []) +
                                                       ([{"inlineObjectElement": {"inlineObjectId": img}}] if img else [])}}
    for lead in ([p("標題："), p("1.主標")], [p("主標")]):
        tab = {"tabProperties": {"tabId": "t.w", "title": "測試"},
               "documentTab": {"body": {"content": lead + [p("第一段。"), p("", img="k1"), p("【圖說】甲。（加浮水印）攝影：某某"),
                                                          p("尾。"), p("全文圖片加浮水印")]}, "inlineObjects": {"k1": {}}}}
        g = submit_gdoc.parse_gdoc({"tabs": [tab]}, "t.w", "20261210")
        assert [t for _, t in g["items"]][-3:] == ["【圖片】20261210測試_1", "【圖說】甲。攝影：某某", "尾。"], g["items"]
        assert g["pairs"][0]["watermark"] and g["pairs"][0]["caption"] == "甲。攝影：某某", g["pairs"]


def _selfcheck_loose():
    """spec 031: looser wording for the markers, with sentences that only mention a watermark left as text, and the report's source per picture."""
    def one(cap):
        got = extract_watermark({"items": [("p", "【圖片】a"), ("p", "【圖說】" + cap)], "pairs": [{"idx": 0, "name": "a", "caption": cap, "media": "m"}]})
        p = got["pairs"][0]
        return (p.get("watermark", False), "左" if p.get("watermark_left") else "右", p["caption"], p.get("watermark_from")), got["items"]
    for cap, side, rest, words in [("甲（浮水印）", "右", "甲", "（浮水印）"), ("甲（要浮水印）", "右", "甲", "（要浮水印）"),
                                   ("甲(請加浮水印)乙", "右", "甲乙", "(請加浮水印)"), ("甲（左下浮水印）", "左", "甲", "（左下浮水印）"),
                                   ("甲（加浮水印，右）", "右", "甲", "（加浮水印，右）"), ("甲。攝影：某，加浮水印", "右", "甲。攝影：某", "加浮水印"),
                                   ("甲，要浮水印 攝影：某", "右", "甲 攝影：某", "要浮水印"), ("甲，放浮水印，左", "左", "甲", "放浮水印，左"),
                                   ("甲，上浮水印。", "右", "甲。", "上浮水印"), ("甲，加浮水印左", "左", "甲", "加浮水印左"),
                                   ("加浮水印，左。攝影：某", "左", "攝影：某", "加浮水印，左"), ("甲（某提供，加浮水印）", "右", "甲（某提供）", "加浮水印"),
                                   # the way colleagues write it: the marker after the credit, with or without brackets or a verb
                                   ("策展人在展覽現場。攝影：王小明（加浮水印）", "右", "策展人在展覽現場。攝影：王小明", "（加浮水印）"),
                                   ("策展人在展覽現場。攝影：王小明 加浮水印", "右", "策展人在展覽現場。攝影：王小明", "加浮水印"),
                                   ("策展人在展覽現場。攝影：王小明浮水印", "右", "策展人在展覽現場。攝影：王小明", "浮水印"),
                                   ("攝影：林無忌加浮水印", "右", "攝影：林無忌", "加浮水印"), ("甲。攝影：某（Watermark）", "右", "甲。攝影：某", "（Watermark）"),
                                   ("甲，打浮水印", "右", "甲", "打浮水印"), ("甲，壓浮水印 左下", "左", "甲", "壓浮水印 左下"),
                                   ("左邊是河，右邊是堤。攝影：某（加浮水印）", "右", "左邊是河，右邊是堤。攝影：某", "（加浮水印）"),
                                   ("甲，加浮水印左邊", "右", "甲左邊", "加浮水印"), ("甲（浮水印由某提供）", "右", "甲（由某提供）", "浮水印")]:
        (wm, s, c, src), items = one(cap)
        assert (wm, s, c, src) == (True, side, rest, ["圖說「%s」" % words]), (cap, wm, s, c, src)
        assert items[1] == ("p", "【圖說】" + rest), (cap, items)
    for cap in ("原圖已有浮水印", "去除浮水印", "去浮水印", "無浮水印", "沒有浮水印", "不要浮水印", "不要加浮水印", "不加浮水印", "別加浮水印", "已加浮水印",
                "（原圖已有浮水印）", "（不要浮水印）", "浮水印已移除", "他寫了「加浮水印」三個字", "加過浮水印的版本"):
        (wm, _, c, _), items = one(cap)
        assert not wm and c == cap and items[1] == ("p", "【圖說】" + cap), (cap, wm, c)
        assert M._watermark_left(items), "a caption that only mentions it is named in the warnings: " + cap
    # a marker written on the file-name line, as colleagues do: it marks the picture and leaves the name and the 【圖片】 line
    items = [("p", "【圖片】IMG_3989 請上浮水印"), ("p", "【圖說】甲。攝影：某"), ("p", "【圖片】加浮水印，左"), ("p", "【圖片】c")]
    got = extract_watermark({"items": items, "pairs": M._pair_images(items, ["m1", "m2", "m3"])})
    assert [(x["name"], x.get("watermark", False), bool(x.get("watermark_left")), x.get("watermark_from")) for x in got["pairs"]] == [
        ("IMG_3989", True, False, ["檔名「請上浮水印」"]), ("加浮水印，左", True, True, ["檔名「加浮水印，左」"]), ("c", False, False, None)], got["pairs"]
    assert [t for _, t in got["items"]] == ["【圖片】IMG_3989", "【圖說】甲。攝影：某", "【圖片】加浮水印，左", "【圖片】c"], got["items"]   # a name that was only the marker stays
    # the body line: nothing but marker words, with a word for every picture
    for line, side in (("全部加浮水印", None), ("所有圖片要浮水印，左", "左"), ("每張圖都加浮水印", None), ("全文圖片加浮水印。", None), ("＃全文照片加浮水印（右下）", "右"),
                       ("本文照片請一律壓浮水印，左", "左"), ("所有圖片 watermark", None)):
        items = [("p", "正文。"), ("p", line), ("p", "【圖片】a")]
        got = extract_watermark({"items": items, "pairs": M._pair_images(items, ["m1"])})
        assert got["items"] == [("p", "正文。"), ("p", "【圖片】a")] and got["pairs"][0]["watermark"], (line, got)
        assert bool(got["pairs"][0].get("watermark_left")) == (side == "左") and got["pairs"][0]["watermark_from"] == ["全文「%s」" % M._bare(line)], (line, got["pairs"])
    for line in ("所有照片都有浮水印", "全文圖片加浮水印左邊", "他說全文圖片加浮水印很好。", "全部不加浮水印", "加浮水印", "「全部加浮水印」"):
        items = [("p", line), ("p", "【圖片】a")]
        got = extract_watermark({"items": items, "pairs": M._pair_images(items, ["m1"])})
        assert got["items"] == items and not got["pairs"][0].get("watermark"), (line, got)
    # the warnings stop at three lines and count the rest
    many = M._watermark_left([("p", "浮水印第%d段" % i) for i in range(5)])
    assert len(many) == 4 and "另有 2 段" in many[-1], many
    # alt text: the clause with 浮水印 decides, negation keeps it out
    assert M.wm_alt("加浮水印") == (None, "加浮水印") and M.wm_alt("加浮水印，左")[0] == "左" and M.wm_alt("左下浮水印")[0] == "左"
    assert M.wm_alt("左下角有人，加浮水印")[0] is None and M.wm_alt("浮水印 右")[0] == "右" and M.wm_alt("河口空拍，watermark")
    assert not M.wm_alt("原圖已有浮水印") and not M.wm_alt("不加浮水印") and not M.wm_alt("河口的照片") and not M.wm_alt("") and not M.wm_alt(None)
    # a dry run carries each picture's sources
    rep = M.submit_parsed({"title": "題", "meta": {}, "spans": {}, "body_media": [], "zip": None, "items": [("p", "正文。"), ("p", "【圖片】a")],
                           "pairs": [{"idx": 1, "name": "a", "caption": "", "media": "m", "watermark": True, "watermark_from": ["替代文字「加浮水印」"]}]},
                          {"warnings": [], "todo": []}, dry_run=True)
    assert rep["images"][0]["watermark_from"] == ["替代文字「加浮水印」"], rep["images"]


def _selfcheck_alt():
    """spec 031: a Google Doc picture's alt text (Docs API inlineObjects -> embeddedObject.description / title) marks it, and the order of the
    three sources: the caption's corner, then the alt text's, then the body line's."""
    import submit_gdoc
    p = lambda t, img=None: {"paragraph": {"paragraphStyle": {"namedStyleType": "NORMAL_TEXT"},
                                           "elements": ([{"textRun": {"content": t + "\n", "textStyle": {}}}] if t else []) +
                                                       ([{"inlineObjectElement": {"inlineObjectId": img}}] if img else [])}}
    obj = lambda **alt: {"inlineObjectProperties": {"embeddedObject": dict(alt, imageProperties={"contentUri": "https://x/y"})}}

    def parse(objects, captions, extra=()):
        content = [p("標題："), p("1.主標"), p("第一段。")] + list(extra)
        for k, cap in zip(objects, captions):
            content += [p("", img=k), p("【圖說】" + cap)]
        tab = {"tabProperties": {"tabId": "t.a", "title": "替代"}, "documentTab": {"body": {"content": content}, "inlineObjects": objects}}
        return submit_gdoc.parse_gdoc({"tabs": [tab]}, "t.a", "20261211")
    g = parse({"k1": obj(description="加浮水印"), "k2": obj(title="加浮水印，左"), "k3": obj(description="浮水印", title="加浮水印，左"),
               "k4": obj(description="加浮水印 左下"), "k5": obj(description="河口", title="空拍"), "k6": obj(description="原圖已有浮水印"), "k7": obj()},
              ["攝影：某"] * 7)
    got = [(x["media"], x.get("watermark", False), bool(x.get("watermark_left")), x.get("watermark_from")) for x in g["pairs"]]
    assert got == [("k1", True, False, ["替代文字「加浮水印」"]), ("k2", True, True, ["替代文字「加浮水印，左」"]),
                   ("k3", True, False, ["替代文字「浮水印」"]),                   # the description is read first; the title then does not count
                   ("k4", True, True, ["替代文字「加浮水印 左下」"]), ("k5", False, False, None), ("k6", False, False, None), ("k7", False, False, None)], got
    assert all(x["caption"] == "攝影：某" for x in g["pairs"]) and "浮水印" not in str(g["items"]), g["items"]
    # the caption's corner beats the alt text's, the alt text's beats the line's; every source that applied is listed
    g2 = parse({"k1": obj(description="加浮水印，左"), "k2": obj(description="加浮水印，左"), "k3": obj(description="加浮水印")},
               ["攝影：某（加浮水印，右）", "攝影：某（加浮水印）", "攝影：某"], [p("全部加浮水印，左")])
    got2 = [(bool(x.get("watermark_left")), x["watermark_from"]) for x in g2["pairs"]]
    assert got2 == [(False, ["圖說「（加浮水印，右）」", "替代文字「加浮水印，左」", "全文「全部加浮水印，左」"]),
                    (True, ["圖說「（加浮水印）」", "替代文字「加浮水印，左」", "全文「全部加浮水印，左」"]),
                    (True, ["替代文字「加浮水印」", "全文「全部加浮水印，左」"])], got2
    g3 = parse({"k1": obj(description="加浮水印，右")}, ["攝影：某"], [p("全文圖片加浮水印，左")])
    assert not g3["pairs"][0].get("watermark_left"), "the alt text's 右 beats the line's 左"


def _selfcheck_upload():
    """Only a marked picture gets other bytes, the pHash look-up sees the same bytes as the upload, and the report says what happened."""
    saved = (M._upload_photo, M._find_photo, M._same_photo, M._same_named)
    env = os.environ.get("EINFO_UPLOAD_WORKERS")
    os.environ["EINFO_UPLOAD_WORKERS"] = "1"
    sent, seen, reads, looked = {}, {}, [], []
    src = _img("JPEG", (1000, 700))
    anim = _animation()
    done = watermark.apply(src)                  # a picture that already carries the logo
    real_process = watermark.process

    class Zip:
        def read(self, media):
            reads.append(media)
            return {"j": src, "a": anim, "d": done, "r": src}[media[0]]

    def upload(z, media, name, desc, headers=None):
        sent[name] = z.read(media)
        return {"id": "N-" + name}, None

    def same(gql, z, media, ph):
        seen[media] = z.read(media)
        return ({"id": "SAME"}, "note") if media == "r1" else (None, None)

    def named(gql, z, media, name, ph=None):      # #92: a same-name Photo counts only when it keeps the bytes the upload would send
        if name != "old":
            return None, None, None
        seen[media] = z.read(media)
        return {"id": "OLD"}, {"id": "OLD"}, None
    try:
        M._upload_photo, M._same_photo = upload, same
        M._find_photo = lambda gql, name: {"id": "OLD"} if name == "old" else None
        M._same_named = named
        watermark.process = lambda data, left=False: (looked.append(1), real_process(data, left))[1]
        mk = lambda i, name, media, wm: {"idx": i, "name": name, "caption": "攝影：x", "media": media, **({"watermark": True} if wm else {}),
                                         **({"watermark_left": True} if wm == "left" else {})}
        parsed = {"pairs": [mk(0, "marked", "j1", True), mk(2, "plain", "j2", False), mk(4, "old", "j3", True), mk(6, "moving", "a1", True),
                            mk(8, "had", "d1", True), mk(10, "reused", "r1", True), mk(12, "left", "j4", "left")],
                  "body_media": ["j1", "j2", "j3", "a1", "d1", "r1", "j4"], "zip": Zip()}
        photos, actions, warnings = M.resolve_photos(parsed, None)
    finally:
        M._upload_photo, M._find_photo, M._same_photo, M._same_named = saved
        watermark.process = real_process
        if env is None:
            os.environ.pop("EINFO_UPLOAD_WORKERS")
        else:
            os.environ["EINFO_UPLOAD_WORKERS"] = env
    assert sent["marked"] != src and sent["marked"] == watermark.apply(src) and seen["j1"] == sent["marked"], "the look-up sees what is uploaded"
    assert reads.count("j1") == 1, "the look-up and the upload read the file once between them"
    assert sent["plain"] == src and seen["j2"] == src, "no marker, no change: the bytes are the ones in the document"
    # old matched by name and by its bytes, which were the watermarked ones: the Photo used carries the mark
    assert [a.get("watermark") for a in actions] == [True, None, True, None, None, True, True], actions
    assert "old" not in sent and seen["j3"] == watermark.apply(src) and actions[2]["action"] == "既有", actions[2]
    assert sent["left"] == watermark.apply(src, left=True) and [bool(a.get("watermark_left")) for a in actions] == [False] * 6 + [True], actions
    assert not any("沒加浮水印" in w for w in warnings), warnings
    assert any("浮水印沒加上" in w and "moving" in w for w in warnings) and sent["moving"] == anim, warnings
    # a marked picture that already has the logo goes up as it is, with a warning and its own flag; only marked pictures are looked at
    assert sent["had"] == done and actions[4].get("watermark_existing") and not actions[4].get("watermark"), actions[4]
    assert any("已經有環資浮水印，沒有再壓" in w and "had" in w for w in warnings), warnings
    assert len(looked) == 6, "marked, old, moving, had, reused and left were read for marking; plain was not: %d" % len(looked)
    # reused from the site: the site's file is only taken when it is byte for byte the watermarked file the look-up was shown, so the flag is true
    assert "reused" not in sent and seen["r1"] == watermark.apply(src) and actions[5]["action"] == "既有（站上同一張）", (sent.keys(), actions[5])


def _selfcheck():
    _selfcheck_apply()
    _selfcheck_detect()
    _selfcheck_markers()
    _selfcheck_parse()
    _selfcheck_loose()
    _selfcheck_alt()
    _selfcheck_upload()
    print("watermark selfcheck ok")
