"""Opt-in image watermark (spec 025): the white EIC logo in the bottom-right corner (or, when the editor asks, bottom-left: spec 031),
applied to the bytes just before upload.

Geometry is what the 11-13 COP17 article used, measured from a picture carrying the official watermark: the logo is 22.75% of
the image width, the side and bottom margins are 3.75% of the width, no shadow. Bottom-left mirrors the position, not the logo. The result keeps the picture's format: JPEG at
quality 92 with no chroma subsampling (EXIF and colour profile kept), other formats in their own format.
The logo is assets/eic-logo-white.png (white, alpha kept), found next to this file or, in the frozen binary, in its bundle folder.

`process` is what the upload calls: it decodes the picture once, says whether it already carries the logo, and otherwise puts it on.
`apply` and `detect` are the two halves on their own.
"""
import functools
import io
import math
import os
import sys
from operator import itemgetter, mul

LOGO_W, MARGIN_R, MARGIN_B = 0.2275, 0.0375, 0.0375
ALREADY = "already"            # the state a caller records for a picture that already carries the logo
OK_FORMATS = ("JPEG", "MPO", "PNG", "GIF", "WEBP")
MAX_PIXELS = 64_000_000        # larger pictures are not decoded (a decompression bomb, or simply too big to hold several copies of)
MAX_BYTES = 100_000_000        # a larger file is not decoded either
MIN_W, MIN_H = 200, 80        # smaller pictures are left alone: the logo would be a few pixels
MAX_LOGO_H = 0.4               # the logo is at most this share of the picture's height (a very low, wide picture)


def _logo_path():
    for base in (os.path.dirname(os.path.abspath(__file__)), getattr(sys, "_MEIPASS", None)):
        path = os.path.join(base, "assets", "eic-logo-white.png") if base else ""
        if os.path.exists(path):
            return path
    raise FileNotFoundError("assets/eic-logo-white.png")


@functools.lru_cache(maxsize=1)
def _logo():
    from PIL import Image
    with Image.open(_logo_path()) as im:
        return im.convert("RGBA")


# ---------- Reading and writing a picture ----------
def _icc_space(icc):
    """The colour space of an embedded profile ('RGB', 'CMYK', 'GRAY'), or None when it cannot be read."""
    try:
        from PIL import ImageCms
        return ImageCms.ImageCmsProfile(io.BytesIO(icc)).profile.xcolor_space.strip()
    except Exception:
        return None


def _normal(im, alpha):
    """(8-bit RGB or RGBA picture, ICC profile to write back or None). A 16-bit grey picture is scaled to 8 bits, not clamped. A CMYK or grey
    picture with a profile is converted to sRGB through it (the colours would be wrong under the old profile); without lcms, or with a profile
    that cannot be read, the profile is dropped."""
    icc = im.info.get("icc_profile")
    if im.mode.startswith("I"):
        im = im.convert("I").point(lambda v: v * (1 / 256)).convert("L")
    if icc and _icc_space(icc) != "RGB":
        if not alpha and im.mode in ("CMYK", "L"):
            try:
                from PIL import ImageCms
                return ImageCms.profileToProfile(im, ImageCms.ImageCmsProfile(io.BytesIO(icc)), ImageCms.createProfile("sRGB"),
                                                 outputMode="RGB"), None
            except Exception:
                pass
        icc = None
    pic = im.convert("RGBA" if alpha else "RGB")
    if alpha and pic.getchannel("A").getextrema()[0] == 255:       # an opaque picture saved with an alpha channel
        pic = pic.convert("RGB")
    return pic, icc


def _decode(data):
    """(picture upright in RGB or RGBA, format, EXIF bytes, ICC profile). Raises ValueError for what cannot be marked: a format other than
    JPEG, PNG, GIF and WebP, an animation (an MPO is a still: its second frame is a preview), a GIF with transparency, a picture over
    MAX_PIXELS (judged from the header, before it is decoded) or smaller than MIN_W x MIN_H. The orientation tag is applied, so the logo lands
    in the corner the viewer sees, and is gone afterwards."""
    from PIL import Image, ImageOps
    if len(data) > MAX_BYTES:
        raise ValueError("檔案太大（%d MB），不加浮水印" % (len(data) // 1_000_000))
    with Image.open(io.BytesIO(data)) as im:
        fmt = im.format
        if fmt not in OK_FORMATS:
            raise ValueError("不認得的圖片格式：%s" % fmt)
        if im.width * im.height > MAX_PIXELS:
            raise ValueError("圖太大（%d 萬像素），不加浮水印" % (im.width * im.height // 10000))
        if im.width < MIN_W or im.height < MIN_H:
            raise ValueError("圖太小（%d×%d），不加浮水印" % im.size)
        if fmt != "MPO" and getattr(im, "is_animated", False):
            raise ValueError("動畫圖不能加浮水印")
        if fmt == "GIF" and "transparency" in im.info:
            raise ValueError("透明的 GIF 不能加浮水印")
        alpha = im.mode in ("RGBA", "LA", "PA") or "transparency" in im.info
        im.load()
        upright = ImageOps.exif_transpose(im)
        pic, icc = _normal(upright, alpha)
        return pic, fmt, upright.info.get("exif"), icc


def _save(pic, fmt, exif, icc):
    kw = {"icc_profile": icc} if icc else {}
    out = io.BytesIO()
    if fmt in ("JPEG", "MPO"):
        pic.save(out, "JPEG", quality=92, subsampling=0, optimize=True, **kw, **({"exif": exif} if exif else {}))
    elif fmt == "WEBP":
        pic.save(out, "WEBP", quality=92, **kw, **({"exif": exif} if exif else {}))
    elif fmt == "PNG":
        pic.save(out, "PNG", **kw)
    else:                                          # a still GIF without transparency: back to a 256-colour palette, dithered
        pic.convert("RGB").quantize(256).save(out, "GIF")
    return out.getvalue()


def _paste(pic, left=False):
    """Put the logo on `pic` (RGB or RGBA) in place, bottom-right or bottom-left. Only the corner is composited, so nothing the size of the
    picture is copied."""
    from PIL import Image
    w, h = pic.size
    logo = _logo()
    lw = max(1, round(w * LOGO_W))
    lh = max(1, round(lw * logo.height / logo.width))
    if lh > round(h * MAX_LOGO_H):                 # a very low picture: the logo shrinks instead of being cut off
        lh = max(1, round(h * MAX_LOGO_H))
        lw = max(1, round(lh * logo.width / logo.height))
    x, y = round(w * MARGIN_R) if left else w - round(w * MARGIN_R) - lw, h - min(round(w * MARGIN_B), round(h * 0.25)) - lh
    corner = pic.crop((x, y, x + lw, y + lh)).convert("RGBA")
    corner.alpha_composite(logo.resize((lw, lh), Image.LANCZOS))
    pic.paste(corner if pic.mode == "RGBA" else corner.convert("RGB"), (x, y))


def apply(data, left=False):
    """The image bytes with the logo on them (bottom-left when `left`), in the same format. Raises ValueError for what cannot be marked (see
    _decode); the caller decides what to do (the upload tells the editor and sends the file as it is)."""
    pic, fmt, exif, icc = _decode(data)
    _paste(pic, left)
    return _save(pic, fmt, exif, icc)


def process(data, left=False):
    """(bytes, state) with one decode for both steps: state is ALREADY when the picture already carries the logo in either bottom corner (the
    bytes come back as they were), True when the logo was put on (bottom-left when `left`). Raises ValueError as apply does."""
    pic, fmt, exif, icc = _decode(data)
    if _looks_marked(pic):
        return data, ALREADY
    _paste(pic, left)
    return _save(pic, fmt, exif, icc), True


# ---------- Is the logo already on the picture? ----------
# By shape, not by brightness: the logo's strokes lie over whatever the picture has there (light paving, patterned clothing), so the check
# compares the picture's local detail with the logo's. Both are high-passed (the value minus its box blur, so only strokes and edges are left)
# and compared by normalised correlation. Whiteness is the darkest of the three channels, which a coloured stroke or background cannot fake.
# The logo is tried at nearby scales and offsets (a mark put on by hand is never exactly ours): a coarse pass on a 400 px wide corner at 1 px
# steps, then the best few candidates on an 800 px corner, so a full search takes about 0.1 s.
SCALES = (0.2275, 0.20, 0.2125, 0.225, 0.2375, 0.25)    # coarse logo widths as a share of the picture's width, the usual one first
COARSE, FINE = (400, 2), (800, 4)                       # corner width and blur radius of the two passes
OFFSET = 0.025                                         # how far the margins may differ from ours, as a share of the width
TOP = 4                                                 # coarse candidates refined
STRIDE, PARTS = 2, 4                                    # every second pixel of the logo is sampled; the logo is cut into this many vertical strips
WHITE = 190                                             # a stroke pixel at least this white counts as white
MIN_NCC, MIN_STRIP, GOOD_STRIP, GOOD_STRIPS = 0.5, 0.3, 0.45, 3   # whole-logo correlation; every strip at least MIN_STRIP, GOOD_STRIPS of them at least GOOD_STRIP
MIN_SLOPE, MIN_WHITE = 0.12, 0.8                        # logo strength in grey levels per grey level of the logo (0 on a flat white wall); share of stroke pixels that are white


@functools.lru_cache(maxsize=64)
def _template(lw, blur):
    """(logo height, [(item getter, template values, their squared sum, count, stroke indexes) per strip]) of the logo at width lw."""
    from PIL import Image, ImageChops, ImageFilter
    logo = _logo()
    lh = max(1, round(lw * logo.height / logo.width))
    alpha = logo.getchannel("A").resize((lw, lh), Image.LANCZOS)
    detail = ImageChops.subtract(alpha, alpha.filter(ImageFilter.BoxBlur(blur)), 1, 128).tobytes()
    solid = alpha.tobytes()
    groups = [[] for _ in range(PARTS)]
    for y in range(0, lh, STRIDE):
        for x in range(0, lw, STRIDE):
            groups[min(PARTS - 1, x * PARTS // lw)].append(y * lw + x)
    out = []
    for g in groups:
        t = tuple(detail[i] - 128 for i in g)
        out.append((itemgetter(*g), t, sum(v * v for v in t), len(g), tuple(i for i in g if solid[i] > 230)))
    return lh, out


def _corner(reg, full_w, work, blur):
    """(whiteness, detail, width, height) of the corner `reg` (RGB) of a picture `full_w` wide, scaled to a picture width of `work`;
    detail is whiteness minus its blur, plus 128."""
    from PIL import Image, ImageChops, ImageFilter
    k = work / full_w
    nw, nh = max(1, round(reg.width * k)), max(1, round(reg.height * k))
    r, g, b = reg.resize((nw, nh), Image.BOX if k < 1 else Image.BICUBIC).split()
    white = ImageChops.darker(ImageChops.darker(r, g), b)
    return white, ImageChops.subtract(white, white.filter(ImageFilter.BoxBlur(blur)), 1, 128), nw, nh


def _correlate(detail, box, tmpl):
    """(correlation of the whole logo, of each strip, slope) of the corner's detail inside box with the logo's. The slope is the logo's strength
    in grey levels per grey level of the logo itself: a white stroke over a mid-grey background is large, over a white wall it is zero."""
    buf = detail.crop(box).tobytes()
    num = den = tt = 0
    per = []
    for getter, t, ttq, n, _ in tmpl:
        xs = getter(buf)                                                  # detail values are stored plus 128; the sums below remove it
        nn = sum(map(mul, xs, t)) - 128 * sum(t)
        dd = sum(map(mul, xs, xs)) - 256 * sum(xs) + n * 16384
        per.append(nn / math.sqrt(dd * ttq) if dd > 0 and ttq else 0.0)
        num, den, tt = num + nn, den + dd, tt + ttq
    return (num / math.sqrt(den * tt) if den > 0 and tt else 0.0), per, (num / tt if tt else 0.0)


def _scan(pic, left=False):
    """(correlation, strips, slope, share of stroke pixels that are white) of the best place and size for the logo in the bottom-right (or, with
    `left`, bottom-left) corner of `pic`, or None when the picture cannot hold it. On the left only the position is mirrored, not the logo."""
    from PIL import Image
    W, H = pic.size
    if W < MIN_W or H < MIN_H:
        return None
    cw = min(W, round(0.34 * W))
    reg = pic.crop((0 if left else W - cw, H - min(H, round(0.13 * W)), cw if left else W, H))
    at = lambda nw, work, lw: round(work * MARGIN_R) if left else nw - round(work * MARGIN_R) - lw    # the logo's left edge at the standard place
    if reg.mode == "RGBA":                                                # transparent pixels show black, as on a dark page
        bg = Image.new("RGB", reg.size, (0, 0, 0))
        bg.paste(reg, mask=reg.getchannel("A"))
        reg = bg
    elif reg.mode != "RGB":
        reg = reg.convert("RGB")
    work, blur = COARSE
    white, detail, nw, nh = _corner(reg, W, work, blur)
    span = round(OFFSET * work)
    cands = []
    for scale in SCALES:
        lw = round(work * scale)
        lh, tmpl = _template(lw, blur)
        for dx in range(-span, span + 1):
            for dy in range(-span, span + 1):
                x, y = at(nw, work, lw) + dx, nh - round(work * MARGIN_B) + dy - lh
                if 0 <= x and 0 <= y and x + lw <= nw and y + lh <= nh:
                    cands.append((_correlate(detail, (x, y, x + lw, y + lh), tmpl)[0], scale, dx / work, dy / work))
    cands.sort(reverse=True)
    top = []
    for c in cands:                                                       # the best few that are not neighbours of each other
        if all(abs(c[1] - t[1]) > 0.012 or abs(c[2] - t[2]) > 0.006 or abs(c[3] - t[3]) > 0.006 for t in top):
            top.append(c)
        if len(top) >= TOP:
            break
    work, blur = FINE
    white, detail, nw, nh = _corner(reg, W, work, blur)
    best = None
    for _, scale, dx, dy in top:
        for ds in (-0.005, -0.0025, 0, 0.0025, 0.005):
            lw = round(work * (scale + ds))
            lh, tmpl = _template(lw, blur)
            for a in range(-3, 4):
                for b in range(-3, 4):
                    x = at(nw, work, lw) + round(dx * work) + a
                    y = nh - round(work * MARGIN_B) + round(dy * work) + b - lh
                    if 0 <= x and 0 <= y and x + lw <= nw and y + lh <= nh:
                        ncc, per, slope = _correlate(detail, (x, y, x + lw, y + lh), tmpl)
                        if best is None or ncc > best[0]:
                            best = (ncc, per, slope, (x, y, lw, lh))
    if best is None:
        return None
    x, y, lw, lh = best[3]
    buf = white.crop((x, y, x + lw, y + lh)).tobytes()
    core = [i for ix in _template(lw, blur)[1] for i in ix[4]]
    return best[0], best[1], best[2], (sum(buf[i] >= WHITE for i in core) / len(core) if core else 0.0)


def _is_mark(s):
    ncc, strips, slope, white = s
    return (ncc >= MIN_NCC and min(strips) >= MIN_STRIP and sum(v >= GOOD_STRIP for v in strips) >= GOOD_STRIPS
            and slope >= MIN_SLOPE and white >= MIN_WHITE)


def _looks_marked(pic):
    """Either bottom corner carries the logo (the right one first: it is where the logo usually is)."""
    for left in (False, True):
        try:
            s = _scan(pic, left)
            if s and _is_mark(s):
                return True
        except Exception:
            pass
    return False


def score(data, left=False):
    """(correlation, weakest strip, slope, white share) of the best place and size in one bottom corner, for measuring; None when the picture
    cannot hold the logo."""
    try:
        s = _scan(_decode(data)[0], left)
    except Exception:
        return None
    return s and (s[0], min(s[1]), s[2], s[3])


def detect(data):
    """True when the picture looks as if it already carries the logo in either bottom corner (see the rule above); False when unsure, including a picture that cannot be read.
    shortcut: a faint mark, a picture under about 400 px wide or a mark placed very differently is not recognised; it is a safety net, and
    the editor is still told not to mark pictures that already have the logo."""
    try:
        return _looks_marked(_decode(data)[0])
    except Exception:
        return False
