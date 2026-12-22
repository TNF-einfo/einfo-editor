"""Submission `.docx` -> CMS draft: a **deterministic pipeline**.

Publishing is transport, not authoring: the manuscript text goes verbatim from the docx into the CMS, **with no
model in between**. This can run as a plain CLI (no model involved); the MCP tools are only a thin shell around it.

    python einfo_submit.py <file.docx>            # parse + submit (state is hard-coded to draft)
    python einfo_submit.py <file.docx> --dry-run  # parse only, no network, print the report
    python einfo_submit.py --selfcheck            # golden test (uses templates/交稿模板.docx, no network)
    python einfo_submit.py --dupes 137968,137969  # look up similar-image matches for these images (computed asynchronously by the site, available after a few minutes)
    python einfo_submit.py --tool list_posts '{"n": 5}'   # for the MCP shell: the four tools in cms.TOOLS (including submit_gdoc), prints one line of JSON
    python einfo_submit.py --list-tools           # for the shell: tool list, descriptions and input JSON Schemas, one line of JSON
    python einfo_submit.py --version              # this binary's version (separate from the shell's version)
    python einfo_submit.py --watch-login <profile> <Chrome|Edge> <GraphQL URL>   # internal: the detached watcher that closes the login window after the sign-in (Windows)

The format rules are based on real submissions and articles on the production site: see templates/README.md.
Exceptions outside the format (tables, several hero images, image count not matching marker count) are
**never guessed**; they are listed in the report for manual handling.
An image whose caption has no credit is still uploaded, and the report reminds the editor to fill it in in the back end.
"""
import contextlib
import datetime
import hashlib
import json
import math
import os
import re
import sys
import threading
import time
import zipfile
from collections import Counter
from xml.etree import ElementTree as ET

import style_check

# The submit binary's version: this is what latest.json on einfo-dist states, and the shell compares against it. The shell's version is the manifest's version; the two are separate
VERSION = "0.21.0"

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"

# Leading noise in the submission area (carried in by copying a web page or the template)
NOISE = ("收藏文章", "複製連結", "編輯紀錄", "代表圖（編輯選")
# Credit wording in captions. A missing credit is still uploaded; the report only reminds the editor to fill it in
CREDIT = ("攝影", "圖片來源", "來源", "提供")
# Size cap before upload: anything over 2 MB is compressed below 2 MB first. Decimal, stricter than 2 MiB, so it passes under both definitions
MAX_BYTES = 2_000_000
# Optional template fields: used when filled in, listed as to-do when blank; the tool never guesses
FIELDS = ("【記者】", "【攝影】", "【分類】", "【標籤】", "【前言】")
HEAD = {"h2": "header-two", "h3": "header-three", "h4": "header-four"}
# Fields selected for Photo queries: the entity needs resized/resizedWebp/imageFile, and without them the image does not display
PHOTO_SEL = ("__typename id name resized{__typename original w480 w800 w1200 w1600 w2400} "
             "resizedWebp{__typename original w480 w800 w1200 w1600 w2400} imageFile{__typename url}")
# The site's similar-image matching (computed by an asynchronous Keystone hook), reported after submitting to avoid uploading duplicate images
DUP_SEL = "id name phash imageVectorStatus possibleDuplicates"


# ---------- Parsing (local only, no network) ----------
def _media_of(el, rels):
    out = []
    for blip in el.iter(A + "blip"):
        tgt = rels.get(blip.get(REL + "embed"))
        if tgt:
            out.append(tgt if tgt.startswith("word/") else "word/" + tgt)
    return out


def _heading_levels(z):
    """styleId -> heading level ("2" / "3" ...).

    Matching styleId alone misses cases: Word and Google exports write `Heading2`, but a file saved by a localized
    Word may replace the styleId with another string (the style name is what reads "標題 2"). So the `w:name` in
    styles.xml is matched too.
    The `$` anchor is required, or a character style like `Heading2Char` would be mistaken for a heading.
    """
    levels = {}
    try:
        styles = ET.fromstring(z.read("word/styles.xml"))
    except KeyError:                       # without styles.xml only the styleId is left to go on
        return levels
    for st in styles.findall(W + "style"):
        sid = st.get(W + "styleId") or ""
        name_el = st.find(W + "name")
        for s in (sid, name_el.get(W + "val") if name_el is not None else ""):
            m = re.match(r"(?:[Hh]eading|標題)\s*(\d)$", (s or "").strip())
            if m:
                levels[sid] = m.group(1)
                break
    return levels


def parse_docx(path):
    """Returns a dict: title / items / pre_media / body_media / meta / pairs / styles_seen.

    The body starts at the first Heading2 (that line is the title); everything before it is the submission area's leading block.
    """
    z = zipfile.ZipFile(path)
    levels = _heading_levels(z)
    styles_seen = []
    rels = {r.get("Id"): r.get("Target")
            for r in ET.fromstring(z.read("word/_rels/document.xml.rels"))}
    body = ET.fromstring(z.read("word/document.xml")).find(W + "body")

    in_body, title, meta = False, None, {}
    pre_media, found, items = [], [], []     # found: (body picture, index of the item it sits in or under)
    for el in body:
        if el.tag == W + "tbl":
            # Tables are not forced into body text; a leading table (the hero-image cell) only yields its images
            if in_body:
                found += [(m, len(items)) for m in _media_of(el, rels)]
                items.append(("table", "[表格：請人工處理]"))
            else:
                pre_media.extend(_media_of(el, rels))
            continue
        if el.tag != W + "p":
            continue
        text = "".join(t.text or "" for t in el.iter(W + "t")).strip()
        style_el = el.find("./" + W + "pPr/" + W + "pStyle")
        style = style_el.get(W + "val") if style_el is not None else ""
        if style and style not in styles_seen:
            styles_seen.append(style)      # when no title is found, list them truthfully instead of making people guess style names
        level = levels.get(style)
        if not in_body:
            for f in FIELDS:
                if text.startswith(f):
                    meta[f.strip("【】")] = text[len(f):].strip()
            if level == "2" and text:
                in_body, title = True, text
                continue
            pre_media.extend(_media_of(el, rels))
            continue
        skip = not text or any(x in text[:12] for x in NOISE)
        found += [(m, len(items) - skip) for m in _media_of(el, rels)]
        if skip:
            continue           # drop empty paragraphs (a Google export can have dozens) and noise
        kind = ("h" + level if level else
                "list" if el.find("./" + W + "pPr/" + W + "numPr") is not None else "p")
        items.append((kind, text))

    # Spare pictures (#122) leave here, by position and before pairing: they often have no 【圖片】 line, and counting them would leave
    # every body picture unpaired
    gone = _spare_items(items)
    body_media = [m for m, at in found if at not in gone]
    spare = (len({m for m, at in found if at in gone} - set(body_media)), _text_count(items, {x for x in gone if not _spare(*items[x])}))
    items = [x for i, x in enumerate(items) if i not in gone]

    # The image count is the deduplicated order of appearance and **counts body images only** (the leading hero image is not in the count)
    parsed = {
        "title": title,
        "items": items,
        "meta": meta,
        "pre_media": list(dict.fromkeys(pre_media)),
        "body_media": list(dict.fromkeys(body_media)),
        "styles_seen": styles_seen,
        "spare": spare,
        "zip": z,
    }
    parsed["pairs"] = _pair_images(items, parsed["body_media"])
    return extract_watermark(parsed)


def _pair_images(items, body_media):
    """【圖片】file name + 【圖說】caption form a two-line group; one-to-one pairing is attempted only when "marker count == image count"."""
    pairs, i = [], 0
    while i < len(items):
        text = items[i][1]
        if text.startswith("【圖片】"):
            cap = ""
            if i + 1 < len(items) and items[i + 1][1].startswith("【圖說】"):
                cap = items[i + 1][1].replace("【圖說】", "").strip()
            pairs.append({"idx": i, "name": text.replace("【圖片】", "").strip(),
                          "caption": cap, "media": None})
            i += 2 if cap else 1
            continue
        i += 1
    if len(pairs) == len(body_media):
        for p, media in zip(pairs, body_media):
            p["media"] = media
    return pairs


# ---------- Draft.js assembly ----------
def _key(seed, n):
    return hashlib.md5(("%d:%s" % (n, seed)).encode("utf-8")).hexdigest()[:5]


SOURCE_TEXT = re.compile(r"(?:圖片來源|資料來源|來源)\s*[:：]\s*")


def source_span(line):
    """(offset, length) of the source name in a caption line ("圖片來源：某某" -> the 某某), or None when the line has none or the name is
    itself a web address (not guessed). Closing sentence marks are not part of the name."""
    m = SOURCE_TEXT.search(line)
    if not m:
        return None
    end = len(line.rstrip("。.，,；;、 　"))
    if end <= m.end() or re.match(r"https?://", line[m.end():], re.I):
        return None
    return m.end(), end - m.end()


def build_content(items, photos, spans=None, markers=True):
    """items + {item index: (photo, caption[, image link])} -> Draft.js raw state.

    The image link is the editor's image hyperlink (entity data `url`, which eic-web's image-block wraps around the picture). The caption
    stays plain text; the link is also set on the source name in the caption ("圖片來源：某某") when the caption has one (#107).

    spans = {item index: [(start, end, kind, value)]} in code points, kind "link" (value = checked URL) or "italic".
    Each link becomes a LINK entity sharing the `ei` counter with the images; the docx path passes no spans."""
    spans = spans or {}
    blocks, entity_map, ei, n, skip = [], {}, 0, 0, set()
    for idx, (kind, text) in enumerate(items):
        if idx in skip:
            continue
        n += 1
        if markers and text.startswith("【圖片】"):      # markers=False (the citations field): such text is plain text
            nxt = items[idx + 1][1] if idx + 1 < len(items) else ""
            if idx in photos:
                photo, caption, *more = photos[idx]
                link = more[0] if more else None
                caption = caption.replace("\v", "\n")
                # The editor's Image Caption box shows captionRichText whenever it is an object (desc only when it is null), and on a
                # caption edit it writes desc = the blocks' text joined by "\n"; so both carry the caption, one block per line
                rich, cap_links = [], {}
                for i, line in enumerate(caption.split("\n") if caption else []):
                    ranges, hit = [], source_span(line) if link and not cap_links else None
                    if hit:
                        ranges = [{"key": 0, "offset": hit[0], "length": hit[1]}]
                        cap_links["0"] = {"type": "LINK", "mutability": "MUTABLE", "data": {"url": link}}
                    rich.append({"key": _key("cap%d" % n, i), "text": line, "type": "unstyled", "depth": 0, "inlineStyleRanges": [],
                                 "entityRanges": ranges, "data": {}})
                entity_map[str(ei)] = {
                    "type": "image",
                    "mutability": "IMMUTABLE",
                    "data": {"id": photo["id"], "desc": caption, "name": photo.get("name"),
                             "resized": photo.get("resized") or {},
                             "resizedWebp": photo.get("resizedWebp") or {},
                             "imageFile": photo.get("imageFile") or {},
                             "__typename": "Photo",
                             "captionRichText": {"blocks": rich, "entityMap": cap_links},
                             **({"url": link} if link else {})},
                }
                blocks.append({"key": _key("img", n), "text": " ", "type": "atomic", "depth": 0,
                               "inlineStyleRanges": [],
                               "entityRanges": [{"key": ei, "offset": 0, "length": 1}], "data": {}})
                ei += 1
            else:                          # an image that failed to upload: the caption stays in the placeholder text, so even a wrongly guessed caption does not vanish from the draft
                cap = nxt.replace("【圖說】", "").strip() if nxt.startswith("【圖說】") else ""
                blocks.append({"key": _key("ph", n), "text": "[圖片待處理] " + text + ("｜圖說：" + cap if cap else ""),
                               "type": "unstyled", "depth": 0, "inlineStyleRanges": [],
                               "entityRanges": [], "data": {}})
            if nxt.startswith("【圖說】"):
                skip.add(idx + 1)
            continue
        # A caption with no image right before it stays as written (submit_parsed warns), instead of vanishing from the draft
        btype = HEAD.get(kind, "unordered-list-item" if kind == "list" else "unstyled")
        styles, ranges = [], []
        for s, e, k, v in sorted(spans.get(idx, []), key=lambda x: x[:2]):
            if k == "italic":
                styles.append({"offset": s, "length": e - s, "style": "ITALIC"})
            elif k in ("link", "annotation"):          # any other kind (the underline used to find anchors) never reaches the draft
                entity_map[str(ei)] = ({"type": "LINK", "mutability": "MUTABLE", "data": {"url": v}} if k == "link"
                                       else {"type": "ANNOTATION", "mutability": "MUTABLE", "data": v})
                ranges.append({"key": ei, "offset": s, "length": e - s})
                ei += 1
        blocks.append({"key": _key(text[:8], n), "text": text, "type": btype, "depth": 0,
                       "inlineStyleRanges": styles, "entityRanges": ranges, "data": {}})
    # An image as the first or last block, or two images in a row, leave no paragraph to put the cursor in next to the image.
    # The editor keeps an empty paragraph around every image it inserts (Draft.js AtomicBlockUtils), so add one where it is missing
    def pad(i):
        return {"key": _key("pad", i), "text": "", "type": "unstyled", "depth": 0,
                "inlineStyleRanges": [], "entityRanges": [], "data": {}}
    out = [pad(-1)] if blocks and blocks[0]["type"] == "atomic" else []
    for i, b in enumerate(blocks):
        out.append(b)
        if b["type"] == "atomic" and (i + 1 == len(blocks) or blocks[i + 1]["type"] == "atomic"):
            out.append(pad(i))
    return {"blocks": out, "entityMap": entity_map}


CITE_NEAR = ("參考文獻", "延伸閱讀", "資料來源")      # lookalike headings: reported, never converted; they also end the references range
DROPDOWN = re.compile(r"^\s*[（(]\s*下拉註\s*[0-9０-９]+\s*[）)]")       # a dropdown note paragraph ends the references range
CITE_HEAD = re.compile(r"^[＃#\s]*參考資料(?:\s*[:：]\s*|\s+)\S")     # content on the heading's own paragraph, after a colon, a space or a soft line break
# The site's reference line: source（2026年11月2日），title. A run of these at the end of the body is taken as references without the heading
CITE_LINE = re.compile(r"^\s*[^\s（(][^（(]{0,80}[（(]\d{4}年[^）)]{0,10}[）)]\s*[，,]")
# The working area editors keep after the article: spare titles and photos, cut paragraphs, keywords. A short line starting so is its heading
WORKSPACE = re.compile(r"^(?:備用|刪掉|刪除|暫放|關鍵字)")
# Spare pictures kept after the references (#122). Unlike the working area this section ends at the next known one, so notes and
# references written after it stay. Its heading, text and pictures stay out of the draft and nothing under it is uploaded
SPARE = re.compile(r"^圖片備選")


def _bare(text):
    """A paragraph's text without subheading marks, and without surrounding whitespace (any kind, including U+00A0 and U+000B) and colons (full or half width)."""
    return re.sub(r"^[＃#\s:：]+|[\s:：]+$", "", text)


def _without(parsed, gone, items, spans):
    """A copy of parsed with the items in `gone` removed: items, spans and the image pairs' idx shifted to match (a pair whose image line
    is removed goes too)."""
    remap = {}
    for x in range(len(items)):
        if x not in gone:
            remap[x] = len(remap)
    return dict(parsed, items=[items[x] for x in sorted(remap)], spans={remap[x]: sp for x, sp in spans.items() if x in remap},
                pairs=[dict(p, idx=remap[p["idx"]]) for p in parsed.get("pairs", []) if p["idx"] in remap])


def _workspace(kind, text):
    return kind in ("p", "h2", "h3", "h4") and len(_bare(text)) <= 12 and WORKSPACE.match(_bare(text))


def _cite_end(items, head):
    """The index after the range of the "參考資料" heading at `head`: up to the next subheading, a lookalike heading, a dropdown note or the
    working area."""
    j = head + 1
    while j < len(items):
        k, t = items[j]
        if k in HEAD or (k in ("p", "h2", "h3", "h4") and _bare(t) in CITE_NEAR) or (k in ("p", "list") and DROPDOWN.match(t)) \
                or _workspace(k, t):
            break
        j += 1
    return j


def _refs_head(kind, text):
    return kind in ("p", "h2", "h3", "h4") and _bare(text) == "參考資料"


def _spare(kind, text):
    return kind in ("p", "h2", "h3", "h4") and len(_bare(text)) <= 12 and bool(SPARE.match(_bare(text)))


def _spare_items(items):
    """The indexes of every spare-pictures heading and what is under it: up to where a references range would end too (_cite_end), or a
    "參考資料" heading."""
    gone = set()
    for i, (k, t) in enumerate(items):
        if _spare(k, t):
            j = _cite_end(items, i)
            gone.update(range(i, next((x for x in range(i + 1, j) if _refs_head(*items[x])), j)))
    return gone


def _text_count(items, gone):
    """How many paragraphs in `gone` are text the writer may miss: not blank, not an image-marker or caption line."""
    return sum(1 for x in gone if items[x][1].strip() and not items[x][1].startswith(("【圖片】", "【圖說】")))


def _drop(parsed, gone):
    """(A copy of parsed without the items in `gone` and the pictures paired to them, those pictures' media ids)."""
    media = {p["media"] for p in parsed.get("pairs", []) if p["idx"] in gone and p.get("media")}
    out = _without(parsed, gone, parsed["items"], parsed.get("spans") or {})
    out["body_media"] = [m for m in parsed.get("body_media", []) if m not in media]
    if isinstance(parsed.get("images"), dict):          # a Google Doc's images before download: {object id: link}
        out["images"] = {o: u for o, u in parsed["images"].items() if o not in media}
    return out, media


def cut_spare(parsed):
    """`parsed` without its spare-pictures sections, with parsed["spare"] = (pictures left out, other paragraphs left out) for the report.
    Without such a heading it is returned as given."""
    items = parsed["items"]
    gone = _spare_items(items)
    if not gone:
        return parsed
    out, media = _drop(parsed, gone)
    out["spare"] = (len(media), _text_count(items, {x for x in gone if not _spare(*items[x])}))
    return out


def _cite_run(items, lo, media):
    """The first run of reference lines from items[lo] on (two or more, or list items; blank items inside it are skipped), else []."""
    run = []
    for x in range(lo, len(items) + 1):
        k, t = items[x] if x < len(items) else ("end", "end")
        if k in ("p", "list") and not t.strip():
            continue
        if k in ("p", "list") and x not in media and CITE_LINE.match(t):
            run.append(x)
            continue
        if len(run) >= 2 or (run and all(items[y][0] == "list" for y in run)):
            return run
        run = []
    return []


def cut_workspace(parsed):
    """Everything from the first working-area heading (備用標, 刪掉的段落, 備用照, 關鍵字 ...) to the end stays out of the draft, except a
    "參考資料" heading there and its range, or without the heading a run of reference lines: split_citations still moves them into the
    field. Images there are neither downloaded nor uploaded. Spare-pictures sections go first (cut_spare). Returns (warnings, parsed);
    `parsed` itself is never changed, and nothing found returns it as given."""
    parsed = cut_spare(parsed)
    items = parsed["items"]
    start = next((i for i, (k, t) in enumerate(items) if _workspace(k, t)), None)
    if start is None:
        return [], parsed
    heads = [i for i, x in enumerate(items) if _refs_head(*x)]
    if heads and heads[-1] > start:
        keep = set(range(heads[-1], _cite_end(items, heads[-1])))
    else:       # reference lines there without the heading are kept too: at the end of the body split_citations takes them
        pairs = parsed.get("pairs", [])
        keep = set(_cite_run(items, start, {p["idx"] for p in pairs} | {p["idx"] + 1 for p in pairs if p["caption"]}))
    gone = set(range(start, len(items))) - keep
    out, media = _drop(parsed, gone)
    return ["「%s」以下是寫稿的工作區（%d 段、%d 張圖），沒放進草稿，要用請自己貼進後台"
            % (_bare(items[start][1]), _text_count(items, gone), len(media))], out


# spec 025: a watermark goes on only what the editor marks. The marker is part of the manuscript, so it is taken out before anything
# else reads the caption or the body (file names, the draft, style reminders)
# spec 031: recognising the marker comes first, since a marker the tool misses means a picture published without its watermark:
#   - caption and alt text: any 浮水印 (or "watermark", any case) is a marker, in brackets or not, with or without a verb before it:
#     「攝影：王小明（加浮水印）」「攝影：王小明 加浮水印」「（浮水印）」「（左下浮水印）」「打浮水印，左」
#     except where the words right around it negate it or describe the original (已有、已加、去除、去、無、沒有、不要、不加、已移除 ...)
#   - body line: a line of nothing but marker words with 浮水印 and 全文、全部、所有、每張 ...: 全部加浮水印, 本文照片請一律壓浮水印，左
#     (a whole line leaves the body, so a sentence that also says other things stays text and shows in the warnings)
#   Words inside 「」 or 『』 never count. 左 or 右 counts only inside the marker's own words, so 「左邊是河」 elsewhere in a caption does not
#   move the logo; without one, bottom-right
WM_WORD = "浮水印"
_WM_KEY = r"(?:浮水印|watermark)"
_WM_FILL = re.compile(r"每一張|每張|全文|全篇|全部|所有|本文|這篇|文章|文中|文內|圖片|照片|相片|這張|此圖|圖|請|麻煩|記得|幫忙|一律|統一|需要|要"
                      r"|加上|加|放上|放|打上|打|壓上|壓|標上|上|都|皆|的|裡|內|中|" + _WM_KEY + r"|[左右]下?角?"
                      r"|[\s，,、；;：:。．.！!（）()＃#]", re.I)        # what a marker may consist of; anything left over makes it a sentence
_WM_SCOPE = re.compile(r"全文|全篇|全部|所有|每一?張|本文|這篇|一律|統一")
# right before the marker's words: 已有、沒有、原本就有、不（要）、已（加）、去除、拿掉、加過 ... Only the last character counts, so a
# photographer's name just before (「攝影：林無忌加浮水印」) does not hide the marker
_WM_NEG = re.compile(r"[不沒没無无別别勿免已有去除移刪删掉消擦過含]$")
_WM_NEG_AFTER = re.compile(r"^(?:已|移除|去除|除|拿掉|刪|删|不要|不用|免)")                  # right after: 「浮水印已移除」
_WM_PHRASE = re.compile(r"[\s，,、；;]*(?P<core>(?:(?P<pre>[左右])下?角?)?(?:請|麻煩)?(?:需要|要)?(?:加上?|放上?|打上?|壓上?|標上?|上)?" + _WM_KEY +
                        r"(?:[\s，,、；;]*(?P<side>[左右])下?角?(?![^\s，,。、；;.！!）)]))?)", re.I)
_WM_BRACKET = re.compile(r"\s*[（(]([^（）()]*)[）)]")
_WM_QUOTE = re.compile(r"「[^」]*」|『[^』]*』|“[^”]*”")
_WM_CLAUSE = re.compile(r"[\s，,。、；;.！!：:（）()「」『』】]")


def _wm_side(words):
    m = re.search(r"[左右]", words)
    return m and m.group()


def _wm_caption(text):
    """spec 031: the watermark markers in a caption, a caption line or an alt text, as [(start, end, corner or None, the words)] in order.
    A bracket holding nothing but marker words goes whole (「（加浮水印，左）」); otherwise only the words around 浮水印 go and the rest of the
    caption stays. A marker at the start also takes the separator after it, so 「加浮水印，左。攝影：某」 leaves 「攝影：某」."""
    quotes = [m.span() for m in _WM_QUOTE.finditer(text)]
    brackets = [(m.start(), m.end(), m.group(1)) for m in _WM_BRACKET.finditer(text)]
    out = []
    for m in _WM_PHRASE.finditer(text):
        c = m.start("core")
        before = _WM_CLAUSE.split(text[max(0, c - 4):c])[-1]
        if _WM_NEG.search(before) or _WM_NEG_AFTER.match(text[m.end():]) or any(a <= c < b for a, b in quotes):
            continue
        s, e, side, words = m.start(), m.end(), m.group("pre") or m.group("side"), m.group("core")
        box = next(((a, b, inner) for a, b, inner in brackets if a <= c < b), None)
        if box and not _WM_FILL.sub("", box[2]):
            s, e, side, words = box[0], box[1], _wm_side(box[2]), text[box[0]:box[1]].strip()
        if not any(s < b and a < e for a, b, *_ in out):
            out.append((s, e, side, words))
    fixed = []
    for s, e, side, words in sorted(out):
        if not re.sub(r"^【(?:圖說|圖片)】", "", text[:s]).strip():
            e += len(re.match(r"[\s，,、；;。．.]*", text[e:]).group())
        fixed.append((s, e, side, words))
    return fixed


def _wm_line(text):
    """spec 031: a body line as the whole-article marker: False, or its corner (左, 右 or None)."""
    b = _bare(text)
    return _wm_side(b) if re.search(_WM_KEY, b, re.I) and _WM_SCOPE.search(b) and not _WM_FILL.sub("", b) else False


def wm_alt(text):
    """spec 031: a picture's alt text as a marker: None, or (corner or None, the alt text). Same rule as a caption, and the corner likewise
    comes only from the marker's own words, so 「左下角有人，加浮水印」 stays bottom-right."""
    marks = _wm_caption(text or "")
    return (next((s for _, _, s, _ in marks if s), None), text.strip()) if marks else None


def extract_watermark(parsed, alt=None):
    """Take the watermark markers out of a parsed manuscript (shapes above): a marker in a picture's caption or file name (「【圖片】IMG_3989
    請上浮水印」, a way colleagues write it) marks that picture, a body line marks every picture, and `alt` ({media id: what `wm_alt` returned},
    from the pictures' alt text) marks the pictures it names. Each marked pair gets "watermark": True, "watermark_from" listing every marker
    that applied with its source and words (圖說「…」, 檔名「…」, 替代文字「…」, 全文「…」), and "watermark_left": True when the marker asks for
    the bottom-left corner (spec 031: the caption's or file name's 左／右 decides, else the alt text's, else the body line's, else
    bottom-right). Alt text never reaches the draft, so nothing is taken out of it. The markers are removed from the captions (a caption left
    empty goes, and the caption's styles and links shift with the text), from the file names and their 【圖片】 lines (a name that was only the
    marker keeps it, since the file needs a name, and the report shows why) and the line from the body, with items, spans
    and the pairs' idx shifted as `_without` does. A line below the first working-area heading (備用標, 刪掉的段落 ...) is left alone: that part
    never reaches the draft, so it must not decide what happens to it. `parsed` itself is never changed, and without a marker it comes back as
    it was."""
    items, spans, pairs = parsed["items"], parsed.get("spans") or {}, parsed.get("pairs", [])
    end = next((i for i, (k, t) in enumerate(items) if _workspace(k, t)), len(items))
    lines = {i: _wm_line(t) for i, (k, t) in enumerate(items) if i < end and k in ("p", "h2", "h3", "h4", "list")}
    every = {i: s for i, s in lines.items() if s is not False}
    alt = {m: a for m, a in (alt or {}).items() if m is not None and a}
    own = [_wm_caption(p["caption"]) for p in pairs]
    named = [_wm_caption(p.get("name") or "") for p in pairs]
    if not every and not any(own) and not any(named) and not any(p.get("media") in alt for p in pairs):
        return parsed
    all_side = next((s for s in every.values() if s), None)          # the first line that names a corner
    all_from = ["全文「%s」" % _bare(items[i][1]) for i in every]
    items, spans, gone, out = list(items), dict(spans), set(every), []
    for p, marks, nmarks in zip(pairs, own, named):
        a = alt.get(p.get("media")) if p.get("media") is not None else None
        q = dict(p, watermark=bool(marks or nmarks or a or every))
        if q["watermark"]:
            q["watermark_from"] = (["圖說「%s」" % w for _, _, _, w in marks] + ["檔名「%s」" % w for _, _, _, w in nmarks]
                                   + (["替代文字「%s」" % a[1]] if a else []) + all_from)
            if (next((s for _, _, s, _ in marks + nmarks if s), None) or (a and a[0]) or all_side) == "左":
                q["watermark_left"] = True
        name = p.get("name") or ""
        for s, e, _, _ in reversed(nmarks):
            name = name[:s] + name[e:]
        if nmarks and name.strip():
            q["name"] = name.strip()
            at = p["idx"]
            if at < len(items) and items[at][1].startswith("【圖片】"):
                text, sp = items[at][1], list(spans.get(at, []))
                for s, e, _, _ in reversed(_wm_caption(text)):
                    text, sp = _cut(text, sp, s, e, [])
                items[at] = (items[at][0], text.rstrip())
                if sp:
                    spans[at] = sp
        if marks:
            cap = p["caption"]
            for s, e, _, _ in reversed(marks):
                cap = cap[:s] + cap[e:]
            q["caption"] = cap.strip()
            at = p["idx"] + 1                         # the caption's own line, when the pair has one
            if at < len(items) and items[at][1].startswith("【圖說】"):
                if q["caption"]:
                    text, sp = items[at][1], list(spans.get(at, []))
                    for s, e, _, _ in reversed(_wm_caption(text)):
                        text, sp = _cut(text, sp, s, e, [])
                    items[at] = (items[at][0], text)
                    if sp:
                        spans[at] = sp
                else:
                    gone.add(at)
        out.append(q)
    return _without(dict(parsed, pairs=out), gone, items, spans)


def _watermark_left(items):
    """A note for body lines that still say 浮水印 after the markers were taken out: a marker mistyped (other words after the line ...) would
    otherwise be published as text without anyone noticing, and a sentence taken for not-a-marker shows here. At most three, then a count, so an
    article about watermarks is not buried in notes."""
    hits = [t for k, t in items if WM_WORD in t and k != "table"]
    out = ["內文裡還有「%s」，沒有當成標記（圖說寫「（加浮水印）」、內文單獨一行「全文圖片加浮水印」才算），這段會照原文進草稿，請核對：「%s」"
           % (WM_WORD, t.replace("\v", " ")[:24]) for t in hits[:3]]
    return out + (["另有 %d 段提到「%s」，同上，請核對" % (len(hits) - 3, WM_WORD)] if len(hits) > 3 else [])


URL_LINE = re.compile(r"^https?://\S+$")


def _cite_entries(text, spans):
    """One references paragraph -> [(entry text, link spans)]. Editors list several sources in one paragraph with soft line breaks
    (U+000B), so each line is an entry; a line that is only a web address belongs to the line before it (title, then its address),
    and the two are joined with a space. Blank lines go. Spans are cut to their line and moved to the entry's own offsets.
    shortcut: one source wrapped over two lines with no address on the second becomes two entries, the report says when a
    paragraph was split so the editor can check; upgrade if that wrapping turns out to be common."""
    lines, pos = [], 0
    for raw in text.split("\v"):
        a = pos + len(raw) - len(raw.lstrip())
        b = pos + len(raw.rstrip())
        pos += len(raw) + 1
        if b > a:
            lines.append([a, b])
    groups = []
    for a, b in lines:
        if groups and URL_LINE.match(text[a:b]):
            groups[-1][1] = b
        else:
            groups.append([a, b])
    return [(text[a:b].replace("\v", " "),
             [(max(s, a) - a, min(e, b) - a, k, v) for s, e, k, v in spans if max(s, a) < min(e, b)]) for a, b in groups]


def split_citations(parsed):
    """Move the paragraphs under the last top-level "參考資料" heading into a citations Draft.js state.
    Returns (citations content or None, warnings, parsed). `parsed` itself is never changed: on a hit the third value is a copy whose items, spans and
    image pairs' "idx" are shifted to the shorter body, and without a hit it is `parsed` as given.

    Range: the item after the heading up to the next subheading, the end, a lookalike heading (參考文獻 ...) or a paragraph that starts with a
    dropdown marker (that paragraph and what follows stay in the body). Every non-empty paragraph or list item becomes list items, one per
    line (`_cite_entries`: a soft line break starts a new entry, except before a line that is only a web address); empty
    paragraphs in the range go with them. Only links are carried (the field has no italic button). Tables and images (found through the image pairs, not through text) stay in the body. Nothing found: nothing changes."""
    items, spans, pairs = parsed["items"], parsed.get("spans") or {}, parsed.get("pairs", [])
    plain = ("p", "h2", "h3", "h4")
    hits = [i for i, (k, t) in enumerate(items) if k in plain and _bare(t) == "參考資料"]
    gone, cites, warns = set(), [], []
    media = {p["idx"] for p in pairs} | {p["idx"] + 1 for p in pairs if p["caption"]}      # image marker and caption lines
    if not hits:
        # No heading: a run of reference lines at the very end of the body (two or more, or list items) is taken as the references
        end = len(items)
        while end and items[end - 1][0] in ("p", "list") and not items[end - 1][1].strip():
            end -= 1
        run = end
        while run and items[run - 1][0] in ("p", "list") and run - 1 not in media and CITE_LINE.match(items[run - 1][1]):
            run -= 1
        if end - run >= 2 or (end > run and all(items[x][0] == "list" for x in range(run, end))):
            cites, gone = list(range(run, end)), set(range(run, len(items)))
            warns.append("沒有「參考資料」小標，文末 %d 段照參考資料的格式（來源（日期），篇名）放進「參考資料」欄位，請核對" % len(cites))
    if hits:
        head = hits[-1]
        j, blanks = _cite_end(items, head), []
        for x in range(head + 1, j):
            if x not in media and items[x][0] in ("p", "list"):
                (cites if items[x][1].strip() else blanks).append(x)
        if cites:
            gone = {head, *cites, *blanks}
            n_media = sum(1 for x in range(head + 1, j) if x in {p["idx"] for p in pairs} or items[x][0] == "table")
            if n_media:
                warns.append("「參考資料」範圍裡有 %d 張圖或表格，留在正文，請核對位置" % n_media)
        else:
            warns.append("「參考資料」小標後面沒有可放進欄位的段落，照原樣留在正文")
    for x, (k, t) in enumerate(items):          # what stays in the body and looks like a references heading is reported, once its place is known
        if x in gone:
            continue
        if k in plain and _bare(t) in CITE_NEAR:
            warns.append("有「%s」小標，工具只認「參考資料」，這一段留在正文" % _bare(t))
        elif k in plain + ("list",) and CITE_HEAD.match(t):
            warns.append("「%s」同一段就有內容，工具只認單獨成段的「參考資料」小標，這一段留在正文" % t[:20].replace("\v", " "))
    if not cites:
        return None, warns, parsed
    texts, cspans, split = [], {}, 0
    for x in cites:
        entries = _cite_entries(items[x][1], [sp for sp in spans.get(x, []) if sp[2] == "link"])
        split += len(entries) > 1
        for t, sp in entries:
            cspans[len(texts)] = sp
            texts.append(t)
    content = build_content([("list", t) for t in texts], {}, cspans, markers=False)
    rest = _without(parsed, gone, items, spans)
    note = "參考資料 %d 筆放進「參考資料」欄位（%d 個連結）" % (len(texts), len(content["entityMap"]))
    if split:
        note += "；%d 段裡有換行，一行當一筆（只有網址的那一行接在上一行後面），請核對筆數" % split
    if any(items[x][0] == "list" for x in cites):
        note += "；原本若是編號清單，編號不會保留"
    return content, warns + [note], rest


MARK = re.compile(r"[（(]\s*下拉註\s*([0-9０-９]+)\s*[）)]")          # int() reads full-width digits too
MARK_START = re.compile(r"^\s*" + MARK.pattern)
DROP_ANY = re.compile(r"[（(]\s*下拉")                                      # any dropdown marker, read or not
DROP_TEXT = re.compile(r"[（(][^）)]{0,12}[）)]?")                           # the marker as quoted in the report


def _esc(s):
    """The editor's escape (annotation button): & first, then " < > '. Not html.escape, which writes &#x27; for the apostrophe."""
    return s.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;").replace(">", "&gt;").replace("'", "&#39;")


def _html(text, spans):
    """One paragraph -> the HTML the editor stores for a dropdown: <p>, links as <a target="_blank" href>, italics as <em>; text and href escaped.
    Touching pieces with the same link share one <a>, touching italic pieces one <em>."""
    cuts = sorted({0, len(text)} | {x for s, e, _, _ in spans for x in (s, e)})
    segs = []
    for a, b in zip(cuts, cuts[1:]):
        url = next((v for s, e, k, v in spans if k == "link" and s <= a < e), None)
        segs.append((text[a:b], url, any(k == "italic" and s <= a < e for s, e, k, _ in spans)))
    out, i = "", 0
    while i < len(segs):
        j = i
        while j < len(segs) and segs[j][1] == segs[i][1]:
            j += 1
        inner, m = "", i
        while m < j:
            n = m
            while n < j and segs[n][2] == segs[m][2]:
                n += 1
            chunk = _esc("".join(x[0] for x in segs[m:n]))
            inner += "<em>%s</em>" % chunk if segs[m][2] else chunk
            m = n
        out += '<a target="_blank" href="%s">%s</a>' % (_esc(segs[i][1]), inner) if segs[i][1] else inner
        i = j
    return "<p>" + out + "</p>"


def _cut(text, spans, a, b, warns):
    """text without [a, b), spans shifted to match. A link or italic that crosses the cut is dropped whole and reported; one inside it just goes."""
    out = []
    for s, e, k, v in spans:
        if e <= a:
            out.append((s, e, k, v))
        elif s >= b:
            out.append((s - (b - a), e - (b - a), k, v))
        elif k == "annotation":                 # an anchor that is already placed is never removed with a marker: it keeps what is left of it
            if min(s, a) < (e - (b - a) if e >= b else a):
                out.append((min(s, a), e - (b - a) if e >= b else a, k, v))
        elif s >= a and e <= b or k == "underline":
            continue
        else:
            msg = "「%s」的%s樣式跨過下拉標記，整個拿掉" % (text[s:e].strip()[:20], "斜體" if k == "italic" else "連結")
            if msg not in warns:
                warns.append(msg)
    return text[:a] + text[b:], out


def extract_annotations(parsed):
    """Turn the dropdown notes of a Google Doc into ANNOTATION entities. Returns (parsed copy, warnings).

    A note paragraph starts with the marker （下拉註N）; the rest of it (links and italics kept, clipped at the marker) becomes the dropdown.
    The anchor is the underlined text that ends right before the same marker in a body paragraph (link text is never underlined here, so
    never an anchor); the marker text is removed and the anchor gets the entity. A note paragraph leaves the body only when its dropdown was built.
    With no anchor (or one that runs over another marker), no note, or a repeated number, the marker and the note stay in the body as written and
    the report says what to fix; the warnings are decided after the notes and markers are paired. Underline spans are only read here and are always
    removed. It runs after split_citations, which uses the note paragraphs as the end of the references range. The docx path has no spans: unchanged."""
    if "spans" not in parsed:
        return parsed, []
    items, spans, warns = parsed["items"], parsed["spans"], []
    note_idx, starts = {}, set()                  # N -> [item index of each note paragraph]
    for i, (k, t) in enumerate(items):
        m = MARK_START.match(t) if k in ("p", "list") else None
        if m:
            starts.add(i)
            note_idx.setdefault(int(m.group(1)), []).append(i)
    payload, used, many_notes, empty = {}, {}, set(), set()
    for n, idxs in note_idx.items():
        good = []                                 # (item, where the text after the marker starts)
        for i in idxs:
            t = items[i][1]
            tail = t[MARK_START.match(t).end():]
            lead = len(t) - len(tail.lstrip())
            if t[lead:].strip():
                good.append((i, lead))
        if not good:
            empty.add(n)
            warns.append("「（下拉註%d）」那一段只有標記、沒有說明文字，照原樣留在正文" % n)
            continue
        i, lead = good[0]
        desc = items[i][1][lead:].replace("\v", " ")      # one character for one, so spans stay in place
        dsp = [(max(s, lead) - lead, e - lead, k, v) for s, e, k, v in spans.get(i, []) if k in ("link", "italic") and e > lead]
        html = _html(desc, dsp)
        payload[n] = {"rawContentState": build_content([("p", desc)], {}, {0: dsp}, markers=False), "bodyHTML": html, "bodyEscapedHTML": _esc(html)}
        used[n] = i
        if len(idxs) > 1:                         # count empty notes too, so an empty one left in the body is reported
            many_notes.add(n)
    allm, markers = {}, {}                        # all markers per body paragraph; N -> [(item, start, end)] in reading order
    for i, (k, t) in enumerate(items):
        if k in ("p", "list") and i not in starts:
            allm[i] = [(m.start(), m.end(), int(m.group(1))) for m in MARK.finditer(t)]
            for ms, me, n in allm[i]:
                markers.setdefault(n, []).append((i, ms, me))

    def anchor(i, ms):
        """(start, end) of the anchor word before the marker at ms, or why not: "none" or "cross"."""
        sp = spans.get(i, [])
        ul = next(((s, e) for s, e, k, _ in sp if k == "underline" and e == ms), None)
        if ul is None:
            return None, "none"
        if any(s2 < ul[1] and e2 > ul[0] and s2 != ms for s2, e2, _ in allm[i]):      # the underline runs over another marker
            return None, "cross"
        a, b = ul
        for s, e, k, _ in sp:                      # a link inside the range is cut out: only the part after it is the anchor
            if k == "link" and s < b and e > a:
                a = max(a, e)
        return ((a, b), "ok") if a < b else (None, "none")

    seen, marks = set(), {}
    for n, where in markers.items():
        if n not in payload:
            if n not in empty:
                warns.append("「（下拉註%d）」找不到說明段（開頭是同一個標記的段落），標記留在正文" % n)
            continue
        got = [(x, anchor(x[0], x[1])) for x in where]
        ok = next(((x, a) for x, (a, why) in got if why == "ok"), None)
        if ok is None:
            why = got[0][1][1]
            warns.append("「（下拉註%d）」前面找不到加底線的錨點字，標記與說明留在正文；要做成下拉，請在 Google 文件把錨點字加底線" % n if why == "none"
                         else "「（下拉註%d）」前面的底線範圍包含另一個標記，認不出錨點字，標記與說明留在正文；請只把錨點字加底線" % n)
            continue
        (i, ms, me), a = ok
        seen.add(n)
        marks.setdefault(i, []).append((ms, me, a, n))
        if len(where) > 1:
            warns.append("「（下拉註%d）」的標記不只一個，只做成一個下拉，其餘標記留在正文" % n)
        if n in many_notes:
            warns.append("「（下拉註%d）」的說明段不只一段，用第一段有說明文字的，其餘留在正文" % n)
    for n in payload:
        if n not in markers:
            warns.append("「（下拉註%d）」的說明段在正文找不到對應的標記（前面要有加底線的錨點字），說明段留在正文" % n)
    new_items, new_spans = list(items), {i: list(sp) for i, sp in spans.items()}
    for i, ms in marks.items():
        text, sp = items[i][1], new_spans.get(i, [])
        for s, e, (a, b), n in sorted(ms, reverse=True):          # from the back, so earlier positions stay valid
            text, sp = _cut(text, sp, s, e, warns)
            sp.append((a, b, "annotation", payload[n]))
        new_items[i], new_spans[i] = (items[i][0], text), sorted(sp, key=lambda x: x[:2])
    gone = {used[n] for n in seen}
    new_spans = {i: [x for x in sp if x[2] != "underline"] for i, sp in new_spans.items()}
    rest = _without(parsed, gone, new_items, {i: sp for i, sp in new_spans.items() if sp})
    if seen:
        warns.append("草稿搬了 %d 個下拉" % len(seen))
    # Other ways of writing a dropdown (（下拉1）, （下拉註）, （下拉）, （下拉：note）) are left as written; say so, or they go out unnoticed.
    # In 940 cached tabs these outnumber the form read above about six to one.
    odd = [t[m.start():][:20] for _, t in rest["items"] for m in DROP_ANY.finditer(t) if not MARK.match(t, m.start())]
    if odd:
        cut = [DROP_TEXT.match(x).group(0) for x in odd]
        warns.append("%d 處下拉標記工具認不得（只認「（下拉註1）」這種寫法，說明另起一段），照原文留在正文，請到後台做成下拉：%s"
                     % (len(odd), "".join("「%s」" % x for x in list(dict.fromkeys(cut))[:3])))
    return rest, warns


def _orphan_captions(content):
    """Warn about captions that matched no image and were left in the body as written."""
    n = sum(1 for b in content["blocks"] if b["text"].startswith("【圖說】"))
    return ["%d 則「【圖說】」對不到圖，照原文留在正文，請核對" % n] if n else []


# ---------- CMS (network part) ----------
def _find_photo(gql, name):
    # Use equals only: submission file names share a long prefix, so contains would make several images all point to the same one
    q = "query($w: PhotoWhereInput!){ photos(where:$w, take:1){ " + PHOTO_SEL + " } }"
    rows = gql(q, {"w": {"name": {"equals": name}}})["photos"]
    return rows[0] if rows else None


PHASH_FLIP = 4          # bits nearest the median that may come out the other way on the site (#90): 2**4 = 16 values a query
PHASH_TIE = 1e-9        # this close to the median (share of the coefficient range), a coefficient ties exactly: a zero of a symmetric picture


def phash_candidates(data):
    """The values the site's pHash of an image file can take, 16 hex digits each (spec 024): upright by EXIF, grey, 32x32
    BILINEAR, the 2-D DCT-II unscaled, its top-left 8x8 against their median (mean of the 32nd and 33rd), row by row.
    The first is this computation; the others flip every combination of the PHASH_FLIP bits nearest the median (#90).
    The two middle coefficients are always equally far from the median, and in the 12-17 production check 13 of 14
    photos had them under 1e-3 of the range away. That close, the site's arithmetic can put them the other way round:
    Photo 143189 sat 2 bits from the value computed here, its two coefficients about 4e-5 of the range from the median.
    A pHash match only finds candidates: grey low frequencies are shared by a colour photo and its black-and-white
    version, or by a chart and its corrected year (_same_photo then compares the files).
    Empty when more than PHASH_FLIP coefficients tie exactly with the median (flat or mirror-symmetric pictures): the
    flips cannot cover them, so the hash cannot be matched. Near ties beyond the flipped bits are still looked up: a miss
    there costs only an upload."""
    from io import BytesIO
    from PIL import Image, ImageOps
    with Image.open(BytesIO(data)) as im:
        px = ImageOps.exif_transpose(im).convert("L").resize((32, 32), Image.BILINEAR).tobytes()
    cos = [[math.cos(math.pi * (2 * n + 1) * k / 64) for n in range(32)] for k in range(8)]
    rows = [[sum(cos[k][x] * px[y * 32 + x] for x in range(32)) for k in range(8)] for y in range(32)]
    d = [sum(cos[k][y] * rows[y][j] for y in range(32)) for k in range(8) for j in range(8)]
    mid = sorted(d)
    ref = (mid[31] + mid[32]) / 2
    near = sorted(range(64), key=lambda i: abs(d[i] - ref))
    if abs(d[near[PHASH_FLIP]] - ref) <= PHASH_TIE * (abs(mid[0]) + abs(mid[-1])):
        return []
    h = int("".join("1" if v > ref else "0" for v in d), 2)
    flips = [1 << (63 - i) for i in near[:PHASH_FLIP]]
    return ["%016x" % (h ^ sum(f for j, f in enumerate(flips) if m >> j & 1)) for m in range(1 << PHASH_FLIP)]


def phash(data):
    """This computation of the site's pHash (the first of phash_candidates), or None when it cannot be matched."""
    return (phash_candidates(data) or [None])[0]


SAME_SEL = PHOTO_SEL + " stored: imageFile{ filesize url width height }"    # an alias, so the draft's image entity never carries them
SAME_USED = ("站上 Photo %s「%s」跟這張是同一個檔案，直接引用、沒有重傳；文章裡的圖說照文件，後台這張照片的名稱與說明"
             "是舊的、工具不改，可點開核對：%s")
SAME_PICTURE = ("站上 Photo %s「%s」跟這張是同一張圖的另一個檔案（站上 %d×%d），直接引用、沒有重傳；文章裡的圖說照文件，"
                "後台這張照片的名稱與說明是舊的、工具不改，請點開核對：%s")
# spec 032 stage 1: after the byte check, a candidate may still be the same picture in another file (in practice another
# compression of the same size). Both are brought to the smaller long edge, up to PICTURE_SIDE, and compared pixel by pixel.
# The spec's first thresholds (mean 2.5, 32-pixel blocks 10) let +5% saturation and a changed small word through; these
# two measures keep them apart (spec 032 section 3)
PICTURE_TONE = 0.5        # largest mean difference (0-255, all channels) with both at PICTURE_LOW pixels: a colour shift
PICTURE_LOW = 64
PICTURE_BLOCK = 10        # largest mean difference of one channel in the worst PICTURE_GRID-pixel block: a changed word
PICTURE_GRID = 8
PICTURE_SIDE = 1024
PICTURE_ASPECT = 0.002    # aspect ratios further apart than this are another crop: never compared
PICTURE_TRIES = 3         # candidates compared per image, the oldest first
PICTURE_BUDGET = 15       # seconds from the start of the image step; after that nothing more is compared
PICTURE_LATE = "比對站上的圖超過 %d 秒，後面的圖沒有比，照常上傳" % PICTURE_BUDGET
SAME_LIKE = ("站上 Photo %s 的 pHash 跟這張相同，但不是同一個檔案（可能是同一張照片的另一個版本，也可能是很像的另一張），"
             "照傳這張；要改用站上那張，請到後台核對後換：%s")
PHASH_OFF = "站方的 pHash 不能拿來查（%s），這次沒找站上相同的照片，照常上傳"


def _same_photo(gql, z, media, ph):
    """spec 024: an existing Photo holding this very file. The site's pHash finds candidates; one is used only when the
    file it keeps has the bytes this upload would send (after shrink, which is deterministic), the oldest first, so a
    re-graded photo or a corrected chart is never taken for its older version. Returns (photo or None, note or None).
    The site hashes the file it keeps, so the hash is taken of the shrunk bytes (a big file can differ by a bit or two
    after shrink), and the upload then finds them in shrink's memory. The file is read at resized.original: imageFile.url
    is a path on the site's own host (seen on the test site, 12-09).
    A query the site refuses for pHash sets ph["off"]; another error skips only this image; a lost login goes up."""
    import cms
    try:
        up = shrink(z.read(media))[0]      # the bytes an upload sends, and the site keeps
        hs = phash_candidates(up)
    except Exception:                      # not an image Pillow reads: the upload says so
        return None, None
    if not hs:                             # a hash that rounding decides: never looked up
        return None, None
    try:                                   # `in` without mode: the form the production site answered on 12-17
        rows = gql("query($h: [String!]){ photos(where:{phash:{in:$h}}, orderBy:{id:asc}, take:20){ "
                   + SAME_SEL + " } }", {"h": hs})["photos"]
    except cms.LoginExpired:
        raise
    except RuntimeError as e:
        if re.search(r"phash|PhotoWhereInput|QueryMode", str(e), re.I):
            ph["off"] = PHASH_OFF % str(e)[:120]
        return None, None
    if not rows:
        return None, None
    rows = _oldest_first(rows)
    p, picture = _holding(rows, up, _picture_state(z, ph))
    if p:
        return p, _used_note(p, picture)
    return None, SAME_LIKE % (rows[0]["id"], _look(rows[0]))


def _used_note(p, picture):
    """The report's note on a Photo used instead of an upload: the same file, or the same picture in another, of the
    size `picture` (width, height) as downloaded."""
    if picture:
        return SAME_PICTURE % (p["id"], p.get("name") or "", picture[0], picture[1], _look(p))
    return SAME_USED % (p["id"], p.get("name") or "", _look(p))


def _look(p):
    """A link to look at a Photo: its w800, else its full file."""
    return (p.get("resized") or {}).get("w800") or (p.get("resized") or {}).get("original") or ""


def _oldest_first(rows):
    return sorted(rows, key=lambda p: int(p["id"]) if str(p["id"]).isdigit() else float("inf"))


def _src(p):
    """The full address of the file a Photo keeps, or "" (imageFile.url is a path on the site's host)."""
    src = (p.get("resized") or {}).get("original") or (p.get("stored") or {}).get("url") or ""
    return src if re.match(r"https?://", src) else ""


def _holding(rows, up, ph=None):
    """(Photo of rows to use for `up`, False) when it keeps the very file, (Photo, its (width, height)) when it keeps the
    same picture in another file, or (None, False). rows are selected with SAME_SEL, oldest first.
    First the oldest whose kept file is byte for byte `up`: only a file of the same size is downloaded. Then, with ph
    (resolve_photos' state, holding the deadline), spec 032: the oldest of the first PICTURE_TRIES that may hold the same
    picture in another file (_may_be_same) and does (_same_picture). A download or decode that fails skips that row only
    (a saving is lost, never a wrong picture used)."""
    import cms
    import httpx
    got = {}
    for p in rows:
        src = _src(p)
        if not (src and (p.get("stored") or {}).get("filesize") == len(up)):    # another size cannot be the same bytes
            continue
        try:
            r = httpx.get(src, headers={"User-Agent": cms.UA}, timeout=60, follow_redirects=True)
        except Exception:
            continue
        if r.status_code == 200 and r.content == up:
            return p, False
        if r.status_code == 200:
            got[p["id"]] = r.content       # the same size, other bytes: the picture check needs no second download
    if ph is None:
        return None, False
    try:
        mine = _picture_size(up)
    except Exception:
        return None, False
    if mine is None:
        return None, False
    tries = [p for p in rows if _may_be_same(p, mine)][:PICTURE_TRIES]
    for p in tries:
        if time.monotonic() >= ph["until"]:    # the clock checked before each download, as gdoc_originals does
            ph["late"] = True
            break
        data = None
        try:
            data = got.get(p["id"]) or _fetch_small(_src(p), ph["until"])
            size = _picture_size(data) if data else None
            # the record may be out of date: the file as downloaded is held to the same limits
            if size and len(data) <= MAX_BYTES and max(size) >= max(mine) and _same_picture(up, data):
                return p, size
        except Exception:
            pass
        if data is None and time.monotonic() >= ph["until"]:    # this download was cut off by the clock: say so
            ph["late"] = True
            break
    return None, False


def _fetch_small(url, until):
    """The file at url when it is at most MAX_BYTES and arrives before `until` (a time.monotonic deadline), else None.
    Read in pieces, so a file bigger than its record said is dropped early, and a slow server holds the run at most one
    read timeout (min(30 s, the time left at the start)) past the budget."""
    import cms
    import httpx
    left = until - time.monotonic()
    if left <= 0:
        return None
    with httpx.stream("GET", url, headers={"User-Agent": cms.UA}, timeout=min(30, left), follow_redirects=True) as r:
        if r.status_code != 200:
            return None
        buf = bytearray()
        for piece in r.iter_bytes():
            buf += piece
            if len(buf) > MAX_BYTES or time.monotonic() >= until:
                return None
        return bytes(buf)


def _picture_size(data):
    """(width, height) of an image file that can be compared pixel for pixel, or None. Not compared: a file with
    transparency (alpha, or a transparent palette colour), whose hidden pixels RGB would not show, and a file with an EXIF
    rotation, which the site may show another way than this tool. Reads the header only."""
    from io import BytesIO
    from PIL import Image
    with Image.open(BytesIO(data)) as im:
        if im.mode.endswith(("A", "a")) or "transparency" in im.info or im.getexif().get(0x0112, 1) != 1:
            return None
        return im.size


def _may_be_same(p, mine):
    """What a Photo's record says before any download (spec 032): its file is at most MAX_BYTES (decision 3: a cited
    picture stays around 2 MB, like an upload); its long edge is at least this upload's (a smaller one would lower the
    draft's quality); the ratio of its long and short edges is within PICTURE_ASPECT of this one's (another crop is
    never compared). Only the edges' ratio is checked here; the downloaded file is checked as it is."""
    s = p.get("stored") or {}
    w, h, size = s.get("width"), s.get("height"), s.get("filesize")
    if not (_src(p) and all(isinstance(v, int) and v > 0 for v in (w, h, size))) or size > MAX_BYTES:
        return False
    if max(w, h) < max(mine):
        return False
    return abs(max(w, h) / min(w, h) / (max(mine) / min(mine)) - 1) <= PICTURE_ASPECT


def _picture(data, side):
    """An image file in RGB, decoded no smaller than side x side where it can (a JPEG decodes at 1/2 to 1/8)."""
    from io import BytesIO
    from PIL import Image
    with Image.open(BytesIO(data)) as im:
        if im.format in ("JPEG", "MPO"):
            im.draft("RGB", (side, side))
        return im.convert("RGB")


def picture_diff(a_data, b_data):
    """spec 032: (tone, worst block), both 0-255, of two image files brought to the smaller long edge (at most
    PICTURE_SIDE): tone is the mean difference over all pixels and channels once both are brought down to PICTURE_LOW
    pixels, and block the largest mean of one channel in a PICTURE_GRID-pixel block (a whole number). None when the
    aspect ratios are more than PICTURE_ASPECT apart, or either file is not compared (_picture_size).
    Recompression noise is small and spreads, so it averages out at PICTURE_LOW; a colour change does not; a changed
    word or number stays in one block."""
    from PIL import Image, ImageChops, ImageStat
    sa, sb = _picture_size(a_data), _picture_size(b_data)
    if not (sa and sb):
        return None
    (aw, ah), (bw, bh) = sa, sb
    if abs((aw / ah) / (bw / bh) - 1) > PICTURE_ASPECT:
        return None
    side = min(max(aw, ah), max(bw, bh), PICTURE_SIDE)
    size = (side, max(1, round(side * ah / aw))) if aw >= ah else (max(1, round(side * aw / ah)), side)
    a = _picture(a_data, side).resize(size, Image.BOX)
    b = _picture(b_data, side).resize(size, Image.BOX)
    block = max(hi for lo, hi in ImageChops.difference(a, b).reduce(PICTURE_GRID).getextrema())   # a pixel per block
    low = (PICTURE_LOW, max(1, round(PICTURE_LOW * size[1] / size[0]))) if size[0] >= size[1] else \
        (max(1, round(PICTURE_LOW * size[0] / size[1])), PICTURE_LOW)
    tone = sum(ImageStat.Stat(ImageChops.difference(a.resize(low, Image.BOX), b.resize(low, Image.BOX))).mean) / 3
    return tone, block


def _same_picture(a_data, b_data):
    m = picture_diff(a_data, b_data)
    return m is not None and m[0] <= PICTURE_TONE and m[1] <= PICTURE_BLOCK


SAME_NAME = ("站上已有同名的 Photo %s，但比對不出跟這張是同一個檔案，這張改名「%s」上傳；要用站上那張，請到後台核對後換：%s")


def _same_named(gql, z, media, name, ph=None):
    """#92: the Photos named `name` are used only when one keeps the very file this upload would send (the oldest such),
    or, spec 032, the same picture in another file; so an image replaced under the same name, or another article's
    photo with a generic name, is never taken for this one. Returns (that Photo or None, the oldest Photo of that name
    or None, the report's note for a picture match or None). A file that is not an image is not looked up: the upload
    refuses it under the name the document gave."""
    if image_type(z.read(media)) is None:
        return None, None, None
    rows = gql("query($n: String!){ photos(where:{name:{equals:$n}}, orderBy:{id:asc}, take:20){ " + SAME_SEL + " } }",
               {"n": name})["photos"]
    if not rows:
        return None, None, None
    rows = _oldest_first(rows)
    try:
        up = shrink(z.read(media))[0]
    except Exception:                      # Pillow reads the header but not the picture: the upload refuses it
        return None, None, None
    p, picture = _holding(rows, up, _picture_state(z, ph))
    return p, rows[0], (_used_note(p, picture) if picture else None)


def _picture_state(z, ph):
    """ph for _holding's picture check, or None to skip it: an image that gets the watermark (spec 025) is used from the
    site only when the site keeps those very bytes, since a thin white logo on a light corner can stay under the
    thresholds and the report would then say the mark is on a picture that has none."""
    return None if getattr(z, "mark", False) else ph


def _free_name(gql, name, reserved, lock):
    """`name（n）` with the smallest n from 2 that is neither in `reserved` (this document's names and the ones already
    picked in this run) nor the name of a Photo on the site; it is added to `reserved` under `lock`, so an image of this
    document, run in another thread, never gets the same name (submit_gdoc names a repeated name the same way)."""
    n = 1
    while True:
        n += 1
        new = "%s（%d）" % (name, n)
        with lock:
            if new in reserved:
                continue
            reserved.add(new)
        if _find_photo(gql, new) is None:
            return new


_SHRUNK = {}            # (sha1, limit) -> result for the last few files shrunk: spec 024 shrinks a file before its upload does
_SHRUNK_LOCK = threading.Lock()         # uploads run in several threads


def shrink(data, limit=MAX_BYTES):
    """Compress an image over limit, staying as close to limit as possible to keep quality.
    For JPEG, first find the highest quality that fits at the original size (binary search over 70-95); only if it still does not fit at quality 70 is it
    scaled down proportionally, searching quality again at each step.
    A transparent PNG stays PNG (scaled only, never converted) and gets the largest size that fits. The scale is first estimated from file size being roughly proportional to pixel count, then reduced by a tenth each step.
    Returns (bytes, new extension); if not over the limit, returns the data unchanged with extension None.
    The result depends only on the bytes, so the last few are kept: a second call for the same file costs a hash."""
    if len(data) <= limit:
        return data, None
    key = (hashlib.sha1(data).digest(), limit)
    with _SHRUNK_LOCK:
        hit = _SHRUNK.get(key)
    if hit is None:
        hit = _shrink(data, limit)         # outside the lock: two threads may both compute it, never wait on each other
        with _SHRUNK_LOCK:
            _SHRUNK[key] = hit
            while len(_SHRUNK) > 4:        # dicts keep insertion order: drop the oldest
                del _SHRUNK[next(iter(_SHRUNK))]
    return hit


def _shrink(data, limit):
    from io import BytesIO
    from PIL import Image, ImageOps
    img = ImageOps.exif_transpose(Image.open(BytesIO(data)))    # re-encoding drops EXIF, so rotate upright first, or portrait shots end up lying on their side
    alpha = img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info)
    img = img.convert("RGBA" if alpha else "RGB")

    def encode(scale, quality=None):
        im = img if scale == 1.0 else img.resize(
            (max(1, round(img.width * scale)), max(1, round(img.height * scale))), Image.LANCZOS)
        out = BytesIO()
        im.save(out, "PNG" if alpha else "JPEG", optimize=True, **({} if alpha else {"quality": quality}))
        return out.getvalue()

    def fit(scale):                        # best result that fits at this size; if none fits, (None, size at the lowest quality)
        best = encode(scale, None if alpha else 70)
        if len(best) > limit or alpha:
            return (best if len(best) <= limit else None), len(best)
        lo, hi = 71, 95                    # quality 70 fits; search upward for the highest quality that fits
        while lo <= hi:
            q = (lo + hi) // 2
            b = encode(scale, q)
            if len(b) <= limit:
                best, lo = b, q + 1
            else:
                hi = q - 1
        return best, len(best)

    scale = 1.0
    while True:
        best, size = fit(scale)
        if best:
            return best, ".png" if alpha else ".jpg"
        scale = min(scale * 0.9, scale * (limit / size) ** 0.5 * 0.97)


# MPO is how Pillow names a JPEG carrying a second picture (the HDR gain map of many recent phone photos); it is still a JPEG to browsers
IMAGE_TYPES = {"JPEG": (".jpg", "image/jpeg"), "MPO": (".jpg", "image/jpeg"), "PNG": (".png", "image/png"), "GIF": (".gif", "image/gif"),
               "WEBP": (".webp", "image/webp")}
NOT_IMAGE = "「%s」不是 JPEG、PNG、GIF 或 WebP 圖片（或檔案壞了），沒有上傳：請換成這四種格式的圖再上稿。"


def image_type(data):
    """(extension, MIME type) of the format Pillow actually reads from the bytes, or None for anything else:
    SVG, HTML, a renamed file, a broken image, or a format the CMS does not take."""
    from io import BytesIO
    from PIL import Image
    try:
        with Image.open(BytesIO(data)) as img:
            img.verify()
            return IMAGE_TYPES.get(img.format)
    except Exception:
        return None


def _upload_photo(z, media, name, desc, headers=None):
    """Byte flow: docx -> this program -> CMS, never through a model or conversation.
    Anything over MAX_BYTES is compressed first; returns (photo, compression note or None).
    The file name's extension and the MIME type follow the format Pillow reads, never the extension the file came with.
    headers: identity headers read once by the caller (parallel uploads share them); None reads them here."""
    import httpx
    import cms
    data = z.read(media)
    size = len(data)
    kind = image_type(data)
    if not kind:
        raise RuntimeError(NOT_IMAGE % name)
    data, ext = shrink(data)
    note = None
    if ext:                                # compressed: shrink wrote JPEG or PNG
        kind = image_type(data)
        note = "原 %.1f MB 壓到 %.1f MB" % (size / 1e6, len(data) / 1e6)
    media = os.path.splitext(media)[0] + kind[0]
    mime = kind[1]
    q =("mutation($f: Upload!, $n: String!, $d: String!){ createPhoto(data:{name:$n,"
         " description:$d, imageFile:{upload:$f}}){ " + PHOTO_SEL + " } }")
    ops = {"query": q, "variables": {"f": None, "n": name, "d": desc}}
    r = httpx.post(cms.GQL, timeout=120,
                   files={"operations": (None, json.dumps(ops)),
                          "map": (None, json.dumps({"0": ["variables.f"]})),
                          "0": (os.path.basename(media), data, mime)},
                   # identity headers are the same set as gql (password = Bearer, browser login = Cookie)
                   # apollo-require-preflight is Apollo's CSRF preflight for multipart; without it the request fails with BAD_REQUEST
                   headers={**(headers if headers is not None else cms.auth_headers()), "apollo-require-preflight": "true"})
    try:
        body = r.json()
    except ValueError:
        body = None
        if not cms.login_expired(r.status_code, body):
            raise
    if cms.login_expired(r.status_code, body):
        raise cms.LoginExpired(cms.LOGIN_EXPIRED)
    if body.get("errors"):
        raise RuntimeError(str(body["errors"])[:300])
    return body["data"]["createPhoto"], note


def _upload_retry(gql, z, media, name, desc, headers=None, stop=None):
    """When the connection drops during an image upload (e.g. the server cuts it off at image 30 of a very long article): it may actually have arrived
    with only the response lost, so look the name up on the site first and re-upload once only if absent, to avoid uploading the same image twice.
    stop: once it is set (another image failed, or the run was interrupted) nothing more is sent, and the original error is raised."""
    import httpx
    kw = {} if headers is None else {"headers": headers}
    try:
        return _upload_photo(z, media, name, desc, **kw)
    except httpx.TransportError:
        if stop is not None and stop.is_set():
            raise
        found = _find_photo(gql, name)
        if found:
            return found, None
        if stop is not None and stop.is_set():
            raise
        return _upload_photo(z, media, name, desc, **kw)


def upload_workers():
    """How many images go at once: 3, or EINFO_UPLOAD_WORKERS (1 = one at a time, for when long articles get cut off); an invalid value means 3."""
    try:
        n = int(os.environ.get("EINFO_UPLOAD_WORKERS", ""))
    except ValueError:
        return 3
    return n if n >= 1 else 3


def _resume_hint(e, uploaded):
    """A failure after some images were already uploaded: say that calling again resumes (resolve_photos reuses an image
    the site already keeps, found by name or pHash and checked byte for byte, and does not re-upload it)."""
    why = (str(e) or type(e).__name__)[:200]
    return "（%s）。已經傳上去的 %d 張圖不會重傳：等網路或登入恢復後，對同一份文件再叫一次，會接著傳。" % (why, uploaded)


def resolve_photos(parsed, gql, headers=None):
    """Image find-or-upload: reuse an image if found, otherwise upload it from the docx. Returns (photos, actions, warnings).
    Up to `upload_workers()` images go at once. Images with the same name form one group that runs in document order inside one task, so a name is
    never sent from two threads and each image sees what the earlier one left behind, exactly as one at a time. With 1 worker the whole list runs in
    the calling thread, in order, as before. Results are put together in document order, so the output does not depend on which task finishes first.
    The first failure, a login failure, or an interrupt of the run stops everything that has not started and waits for the ones in flight; a login
    failure is reported in preference to the earliest failed image, with its type kept.
    headers: identity read once by the caller and shared by every thread, so no thread rereads the login cookie."""
    import threading
    from concurrent.futures import ThreadPoolExecutor, as_completed
    import watermark                       # spec 025
    photos, actions, warnings = {}, [], []
    if parsed["pairs"] and any(p["media"] is None for p in parsed["pairs"]):
        warnings.append("【圖片】標記 %d 組、正文圖檔 %d 張——數量不符，全部留佔位不猜"
                        % (len(parsed["pairs"]), len(parsed["body_media"])))
    pairs = parsed["pairs"]
    total = len(pairs)
    workers = upload_workers()
    lock, stop, uploaded = threading.Lock(), threading.Event(), [0]
    zlock = threading.Lock()
    # spec 024: why the site cannot be asked by pHash, once it said so; spec 032: when picture checks stop, and whether
    # one was left out for that
    ph = {"off": None, "until": time.monotonic() + PICTURE_BUDGET, "late": False}
    reserved = {p["name"] for p in pairs}  # #92: names a renamed upload must not take (guarded by `lock`)

    class _Zip:                            # one ZipFile object is not safe to read from several threads at once
        def __init__(self, mark=False, left=False):
            # spec 025: with mark the bytes come back with the watermark on (bottom-left with left, spec 031); `state` is None (not asked),
            # True (on) or the reason it could not be put on
            self.mark, self.left, self.state, self.kept = mark, left, None, {}

        def read(self, media):
            if media in self.kept:             # the same bytes for the pHash look-up and the upload, without reading the file again
                return self.kept[media]
            with zlock:
                data = parsed["zip"].read(media)
            if not self.mark:
                return data
            try:                               # one decode says whether the logo is already there and, if not, puts it on
                self.kept[media], self.state = watermark.process(data, self.left)
            except Exception as e:             # the file goes up as it is; a file that is no image is refused by the upload as before
                self.kept[media], self.state = data, (str(e) or type(e).__name__)[:80]
            return self.kept[media]

    def run(ks):
        out = {}
        for k in ks:
            if stop.is_set():
                break
            pair = pairs[k]
            z = _Zip(pair.get("watermark"), pair.get("watermark_left"))
            try:
                action, note, same, taken = "既有", None, None, None
                if pair["media"] is None:          # no file to compare: the name alone, as before
                    photo = _find_photo(gql, pair["name"])
                else:                              # #92: a same-name Photo only when it keeps this very file or picture
                    photo, taken, same = _same_named(gql, z, pair["media"], pair["name"], ph)
                if photo is None and pair["media"] is not None and not stop.is_set() and not ph["off"]:
                    photo, same = _same_photo(gql, z, pair["media"], ph)      # spec 024, before any upload
                    action = "既有（站上同一張）"
                if photo is None and pair["media"] is not None and not stop.is_set():
                    name = _free_name(gql, pair["name"], reserved, lock) if taken else pair["name"]
                    photo, note = _upload_retry(gql, z, pair["media"], name, pair["caption"], headers, stop)
                    with lock:
                        uploaded[0] += 1
                    action = "新上傳"
                    if taken:                      # said after the pHash note: that one names a picture like this one
                        same = "；".join(filter(None, [same, SAME_NAME % (taken["id"], name, _look(taken))]))
                elif photo is None and pair["media"] is not None:
                    break                  # stopped after the lookup: send nothing more
            except Exception as e:
                with lock:
                    failed[k] = e
                stop.set()                 # set here, before this worker can pick up another task
                break
            except BaseException:          # an interrupt: stop the others at once, then let it go up
                stop.set()
                raise
            out[k] = (photo, action, note, same, z.state)
        with lock:
            done.update(out)

    done, failed = {}, {}
    if workers == 1:
        run(range(total))
    else:
        groups = {}
        for k, pair in enumerate(pairs):
            groups.setdefault(pair["name"], []).append(k)
        ex = ThreadPoolExecutor(max_workers=workers)
        futs = []
        try:
            futs = [ex.submit(run, ks) for ks in groups.values()]
            for f in as_completed(futs):
                if f.cancelled():
                    continue
                f.result()                 # run() handles every Exception itself; this raises only an interrupt or a bug
                if failed:
                    for g in futs:         # not started: cancel; in flight: shutdown waits for them
                        g.cancel()
        except BaseException:
            stop.set()
            for g in futs:
                g.cancel()
            raise
        finally:
            ex.shutdown(wait=True)
    if failed:
        # a login failure outranks an ordinary one, even from a later image: it is the cause that stops the whole run and the one to fix first
        import cms
        login = [k for k, e in failed.items() if isinstance(e, cms.LoginExpired)]
        k = min(login or failed)
        e = failed[k]
        if not uploaded[0]:                # failed before any upload (e.g. not logged in): give the original error message
            raise e
        raise (cms.LoginExpired if login else RuntimeError)(
            "上稿到第 %d／%d 張圖時失敗" % (k + 1, total) + _resume_hint(e, uploaded[0])) from e
    for k, pair in enumerate(pairs):
        photo, action, note, same, wm = done[k]
        if photo is None:
            actions.append({"name": pair["name"], "action": "留佔位（無法配對圖檔）"})
            continue
        if pair.get("watermark"):          # spec 025: say what became of each mark, so no picture is left to guess
            # wm is None only when no bytes were read (a name match without a file): a Photo matched by its bytes keeps
            # exactly what the upload would send, mark included
            if wm is None:
                warnings.append("站上已有同名的圖，沒有重傳，所以沒加浮水印：" + pair["name"])
            elif wm == watermark.ALREADY:
                warnings.append("這張看起來已經有環資浮水印，沒有再壓，請核對：" + pair["name"])
            elif wm is not True:
                warnings.append("浮水印沒加上（%s），%s：%s" % (wm, "圖照原樣上傳" if action == "新上傳" else "引用的是站上同一個沒加浮水印的檔案",
                                                            pair["name"]))
        if action in ("新上傳", "既有（站上同一張）") and not any(c in pair["caption"] for c in CREDIT):   # only a reminder; the caption is this document's
            warnings.append("圖說沒寫出處，%s記得到後台補：%s" % ("已照傳，" if action == "新上傳" else "", pair["name"]))
        photos[pair["idx"]] = (photo, pair["caption"], pair["link"]) if pair.get("link") else (photo, pair["caption"])
        actions.append({"name": pair["name"], "photo_id": photo["id"], "action": action,
                        **({"shrunk": note} if note else {}), **({"same": same} if same else {}),
                        **({"watermark": True} if pair.get("watermark") and wm is True else {}),
                        **({"watermark_left": True} if pair.get("watermark_left") and wm is True else {}),
                        **({"watermark_existing": True} if pair.get("watermark") and wm == watermark.ALREADY else {}),
                        **({"watermark_from": pair["watermark_from"]} if pair.get("watermark_from") else {})})   # spec 031: which words marked it, so a misread shows
    if ph["off"]:
        warnings.append(ph["off"])
    if ph["late"]:
        warnings.append(PICTURE_LATE)
    return photos, actions, warnings


def check_duplicates(gql, photo_ids):
    """Look up the similar-image matches the site computed for these Photos (`possibleDuplicates`, mainly pHash distance).

    shortcut: no polling or waiting. The hook takes minutes and is usually unfinished at submit time, so pending is reported as is
    and the user looks it up later with `--dupes <id,id>`. Add polling only if answers are needed right at submit time (it would stall submission for minutes)."""
    if not photo_ids:
        return []
    q = "query($w: PhotoWhereInput!){ photos(where:$w){ " + DUP_SEL + " } }"
    rows = gql(q, {"w": {"id": {"in": [str(i) for i in photo_ids]}}})["photos"]
    out = [{"photo_id": r["id"], "name": r["name"], "phash": r.get("phash"),
            "status": r.get("imageVectorStatus"),
            "duplicates": [d.get("id") for d in (r.get("possibleDuplicates") or [])]}
           for r in rows]
    return [dict(r, note=_dupe_note(r)) for r in out]


def _dupe_note(r):
    """One row in words, for the report the host reads: right after upload the site has usually not computed yet, and the
    raw fields are then empty."""
    if r["duplicates"]:
        return "站上有 %d 張疑似重複（Photo %s），請到後台確認要不要改用既有的圖" % (len(r["duplicates"]), "、".join(r["duplicates"]))
    if r["status"] == "success":
        return "站方比對過，沒有相似圖"
    if r["status"]:
        return "站方比對的狀態是 %s，這次沒有結果" % r["status"]
    return "站方還在算（上傳後要幾分鐘），晚點說「查相似圖」再查一次"


def _dupe_lines(rows):
    """Similarity results -> lines for people to read (pure string handling, covered by selfcheck)."""
    lines, pending = [], []
    for r in rows:
        head = "Photo %s（%s）" % (r["photo_id"], r["name"])
        if r["duplicates"]:
            lines.append("⚠️ %s：站上有 %d 張疑似重複 → Photo %s（請人工確認是否該改引用既有圖）"
                         % (head, len(r["duplicates"]), "、".join(r["duplicates"])))
        elif r["status"] == "success":
            lines.append("%s：查無相似圖（phash %s）" % (head, r["phash"]))
        else:
            pending.append(r["photo_id"])
            lines.append("%s：站方尚未算完（imageVectorStatus=%s）" % (head, r["status"]))
    if pending:
        lines.append("↑ 比對是非同步的，數分鐘後回查：python einfo_submit.py --dupes " + ",".join(pending))
    if lines:
        lines.append("（站方比對＝pHash：調色／壓縮／縮放／浮水印抓得到，裁切／旋轉／大幅改構圖會漏，"
                     "QA 報告見 einfo-scratch/image-sim-test/）")
    return lines


def resolve_hero(parsed, photos):
    """Hero image: the first image in the leading block. If it is the same file as one in the body, reuse the Photo
    resolve_photos used for it (`photos`, by item index: an upload may have been renamed, #92); otherwise do not guess and
    list it as to-do."""
    hero, todo, _ = hero_choice(parsed, photos)
    return hero, todo


def _same_media(parsed, a, b):
    """The same file: the same media key, or for a Google Doc (`hero_gdoc`) the same downloaded bytes, because pasting one picture
    twice gives two inline objects; failing that, the same picture recompressed or resized (spec 032's comparison). A picture
    that was not downloaded (None) matches nothing."""
    if a is not None and a == b:
        return True
    if not parsed.get("hero_gdoc") or a is None or b is None:
        return False
    try:
        da, db = parsed["zip"].read(a), parsed["zip"].read(b)
        return da == db or _same_picture(da, db)
    except Exception:       # a file Pillow cannot read is not the same picture; nothing is guessed
        return False


def hero_choice(parsed, photos):
    """`resolve_hero` plus the rule that picked the image (spec 033): (hero, todo, rule). A Google Doc (`hero_gdoc`) whose leading
    table has no picture uses the first picture in the body; the rule is None when no image was chosen."""
    todo = []
    pre = parsed["pre_media"]
    if not pre:
        if not parsed.get("hero_gdoc"):
            return None, [], None
        if parsed.get("pre_objs"):         # the table has a picture that was not downloaded: do not replace the editor's choice with another picture
            return None, ["%s裡的圖沒有下載成功，請編輯自行設定 heroImage 與 og image" % parsed.get("hero_from", "代表圖表格")], None
        first = next((p["idx"] for p in parsed["pairs"] if p["idx"] in photos), None)
        if first is None:
            return None, [], None
        return photos[first][0], [], "內文第一張圖（沒有代表圖表格或表格沒有圖）"
    same = [p["idx"] for p in parsed["pairs"] if _same_media(parsed, p["media"], pre[0]) and p["idx"] in photos]
    hero = photos[same[0]][0] if same else None
    if hero is None:
        todo.append("代表圖（%s）在正文找不到對應的【圖片】→ 缺檔名與圖說，請編輯自行設定 heroImage 與 og image" % pre[0])
    if len(pre) > 1:
        todo.append("前置區塊還有 %d 張圖未處理（只取第一張當代表圖）" % (len(pre) - 1))
    return hero, todo, (parsed.get("hero_from", "代表圖表格") if hero else None)


def hero_fields(hero):
    """The new draft's hero image, and the same Photo as its OG image (a manuscript has no way to name another one).
    No hero, neither is set. A Google Doc has no leading block, so its drafts get neither and a person sets both."""
    if not hero:
        return {}
    return {"heroImage": {"connect": {"id": hero["id"]}}, "ogImage": {"connect": {"id": hero["id"]}}}


def _load_env():
    """Load the local .env into environment variables (server.py reads only from os.environ). Existing environment variables take precedence and are not overwritten."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    if not os.path.exists(path):
        return
    for line in open(path, encoding="utf-8"):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())


# ---------- Locating files ----------
# shortcut: only these three folders are searched, with no recursive scan; upgrade if users really keep manuscripts elsewhere.
# (Folder names on disk are always English; the Chinese names are only File Explorer's display, so there is no need to look for localized names.)
SEARCH_DIRS = ("Downloads", "Desktop", "Documents")
# Chat sandbox paths: the file lives on Claude's servers and a local program can never read it


def _user_dirs():
    """Where the user's Downloads / Desktop / Documents actually are.

    **Do not rely on a hard-coded `~/Downloads` alone**: once Windows OneDrive "known folder move" is on, Desktop and
    Documents are moved to `~/OneDrive/...` (for a company account, `~/OneDrive - <org>/...`), and a hard-coded path points to an empty
    old folder. The registry holds the real values, and `winreg` is in the standard library, so no dependency is needed.
    Both sets are collected, hard-coded first and then the registry, and returned deduplicated. macOS has no `winreg`, and the `~/...` set is correct there anyway.
    """
    home = os.path.expanduser("~")
    dirs = [os.path.join(home, d) for d in SEARCH_DIRS]
    try:
        import winreg
        key = r"Software\Microsoft\Windows\CurrentVersion\Explorer\Shell Folders"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
            # Downloads has no friendly name in the registry, only this KNOWNFOLDERID
            for name in ("{374DE290-123F-4565-9164-39C4925E467B}", "Desktop", "Personal"):
                try:
                    dirs.append(winreg.QueryValueEx(k, name)[0])
                except OSError:            # this machine does not set this entry; just skip it
                    pass
    except (ImportError, OSError):
        pass
    return list(dict.fromkeys(d for d in dirs if d))


def _docx_in(folder):
    if not os.path.isdir(folder):
        return []
    return [os.path.join(folder, f) for f in sorted(os.listdir(folder))
            if f.lower().endswith(".docx") and not f.startswith("~$")]


def resolve_path(path, search_dirs=None):
    """Turn what the user gave into a real file path.

    A full path is used directly; a bare file name (or part of one) is searched for in Downloads / Desktop / Documents.
    **Use it only when exactly one matches; with several or none, report and ask the user to specify**: submitting the wrong manuscript is far worse than not finding a file.
    """
    if os.path.isfile(path):
        return os.path.abspath(path)

    if search_dirs is None:
        search_dirs = _user_dirs()
    want = os.path.basename(path.replace("\\", "/"))
    stem = want[:-5] if want.lower().endswith(".docx") else want
    pool = [f for d in search_dirs for f in _docx_in(d)]
    hits = [f for f in pool if stem.lower() in os.path.basename(f).lower()] if stem else []

    if len(hits) == 1:
        return hits[0]
    listing = "\n".join("  - %s" % f for f in (hits or pool)[:20])
    if not hits:
        raise RuntimeError(
            "找不到「%s」。找過這些資料夾：%s。\n目前看得到的 .docx：\n%s\n"
            "請給完整路徑，或把檔案存到「下載」資料夾再說一次檔名。"
            % (want, "、".join(search_dirs), listing or "  （一個都沒有）"))
    raise RuntimeError(
        "「%s」對到 %d 個檔，我不猜是哪一個。請指定完整路徑：\n%s" % (want, len(hits), listing))


# ---------- Main flow ----------
def is_dev_endpoint(url):
    """Decide whether this is a dev/test site. Used to decide the [TEST] prefix and the production guard gate."""
    return ("dev" in (url or "")) or ("test" in (url or "")) or ("localhost" in (url or ""))


def submit(path, dry_run=False):
    """Returns a structured report. state is always draft: this program cannot publish.

    **Production guard**: when the endpoint is not a dev/test site, `EINFO_ALLOW_PROD=1` (set by the CLI's `--prod`) is required
    before anything is actually written. It is deliberately an environment variable rather than a tool parameter, so **the AI path cannot change it**; only a person can switch it on.
    """
    path = resolve_path(path)              # a bare file name works too; none found or several matched is explained right here
    timings = {}
    with timed(timings, "讀文件"):
        parsed = parse_docx(path)
    report = {
        "file": path,                      # print which file was actually used, so the user can check at a glance
        "title": parsed["title"],
        "meta": parsed["meta"],
        "images": [],
        "similar": [],
        "warnings": [],
        "todo": [],
        "draft_id": None,
        "timings": timings,
    }
    if not parsed["title"]:
        # A bare "not found" message leaves people and other AIs guessing style names and editing the manuscript.
        # List the styles actually used in the file, so the report itself is the diagnosis.
        report["warnings"].append(
            "找不到主標 → 無法判斷正文起點。主標那一行要套「標題 2 / Heading 2」樣式。"
            "這份檔案實際用到的段落樣式：%s（見 templates/README.md）"
            % ("、".join(parsed["styles_seen"]) if parsed["styles_seen"] else "完全沒有套任何樣式"))
        return report
    return submit_parsed(parsed, report, dry_run)


TAG_BUDGET = 40            # seconds into this call; later than this, skip tags so the call stays inside the host's ~60 s limit
CALL_START = time.monotonic()   # the binary runs once per call; start_call() resets it for a long-running server


def start_call():
    global CALL_START
    CALL_START = time.monotonic()


@contextlib.contextmanager
def timed(timings, step):
    """Add the seconds the block takes to timings[step], one decimal (the report's `timings`: step name -> seconds).
    A step that does not run is not listed; one that runs twice (the author lookup and attach) adds up."""
    t = time.monotonic()
    yield
    timings[step] = round(timings.get(step, 0) + time.monotonic() - t, 1)


def _short_err(e):
    a = e.args[0] if e.args else e
    if isinstance(a, list) and a and isinstance(a[0], dict):   # cms.gql raises the GraphQL errors list
        a = a[0].get("message", a[0])
    return str(a)[:120]


def attach_tags(q, post_id, text, cms):
    """spec 018: attach at most 5 existing tags to the draft just created. Never raises: the draft already exists."""
    out = {"attached": [], "dropped_new": [], "source": None, "note": None}
    spent = time.monotonic() - CALL_START
    if spent > TAG_BUDGET:
        out["note"] = "上稿已花 %d 秒，怕超過宿主的時間限制，這次沒掛標籤；請到後台按「AI 建議標籤」" % spent
        return out
    picked, why = [], []
    try:
        picked, out["dropped_new"] = cms.suggest_tags(post_id, q)
        out["source"] = "後台 AI 建議"
    except Exception as e:
        why.append("後台的 AI 標籤建議沒用上：%s" % _short_err(e))
    if not picked and time.monotonic() - CALL_START <= TAG_BUDGET:
        try:
            picked = cms.match_tags(text, q)
            out["source"] = "名稱比對（沒經過 AI）"
        except Exception as e:
            why.append("名稱比對也失敗：%s" % _short_err(e))
    if picked:
        try:
            out["attached"] = [t["name"] for t in cms.connect_tags(post_id, [t["id"] for t in picked], q)]
        except Exception as e:
            why.append("掛標籤失敗：%s" % _short_err(e))
    elif not why:
        why.append("找不到合適的既有標籤")
    out["note"] = "；".join(why) or None
    return out


def _selfcheck_tags():
    from tests.test_einfo_submit import _selfcheck_tags as run   # spec 022: the selftests live in tests/
    run()


def find_authors(q, people):
    """spec 019: the CMS authors whose names end with any of these names, in one query (each one costs seconds on the test site).
    A full page may have cut a namesake off, so then each name is asked on its own and one hit still means one author."""
    ask = "query($w: AuthorWhereInput!){ authors(where: $w, take: 50){ id name } }"
    names = list(dict.fromkeys(n for _, n in people))
    rows = q(ask, {"w": {"OR": [{"name": {"endsWith": n}} for n in names]}})["authors"]
    if len(rows) == 50:
        rows = list({r["id"]: r for n in names for r in q(ask, {"w": {"name": {"endsWith": n}}})["authors"]}.values())
    return rows


def _byline_at_top(parsed):
    """spec 019 §9: the index of the body's first paragraph (headings before it, such as spare titles, do not count) when it is the
    byline line the authors were read from, else None."""
    line = (parsed.get("byline_plan") or {}).get("line")
    first = next((i for i, (k, t) in enumerate(parsed["items"]) if k == "p" and t.strip()), None)
    if line and first is not None and parsed["items"][first][1].strip() == line:
        return first
    return None


def attach_byline(q, post_id, plan, cms, dry_run=False, rows=None):
    """spec 019: connect the draft's section, categories and the plan's authors, each to its field. Existing records only, `connect`
    only; never raises, because the draft already exists. A dry run sends nothing and lists what would be attached. An author the CMS
    does not have exactly once is listed in skipped, and once more under "todo" for the editor's list. rows: find_authors' answer,
    when the caller already asked."""
    from submit_gdoc import BYLINE_LABEL
    if dry_run:
        lines = ["大分類：" + plan["section"]] + ["中分類：" + c for c in plan["categories"]]
        lines += ["%s：名字以「%s」結尾的作者" % (BYLINE_LABEL[f], n) for f, n in plan["people"]]
        return {"planned": lines + plan["notes"] + ["正式上稿時才對到後台"]}
    out = {"attached": [], "skipped": list(plan["notes"])}
    data, missing = {}, []

    def find(kind, label, name):
        rows = q("query($n: String!){ %s(where: { name: { equals: $n } }, take: 10){ id name } }" % kind, {"n": name})[kind]
        if len(rows) == 1:
            return rows[0]
        out["skipped"].append(label % name + "有 %d 筆，沒有接" % len(rows) if rows else "找不到" + label % name)
    try:
        lines = []
        sec = find("sections", "大分類「%s」", plan["section"])
        if sec:
            data["section"] = {"connect": {"id": sec["id"]}}
            lines.append("大分類：" + sec["name"])
        cats = [c for c in (find("categories", "中分類「%s」", n) for n in plan["categories"]) if c]
        if cats:
            data["categories"] = {"connect": [{"id": c["id"]} for c in cats]}
            lines += ["中分類：" + c["name"] for c in cats]
        if plan["people"]:
            rows = find_authors(q, plan["people"]) if rows is None else rows
            for f, n in plan["people"]:
                hit = [r for r in rows if r["name"].endswith(n)]
                if len(hit) == 1:
                    data.setdefault(f, {"connect": []})["connect"].append({"id": hit[0]["id"]})
                    lines.append(BYLINE_LABEL[f] + "：" + hit[0]["name"])
                else:
                    out["skipped"].append("名字以「%s」結尾的作者有 %d 位，沒有接" % (n, len(hit)) if hit else "找不到名字以「%s」結尾的作者" % n)
                    missing.append("%s %s" % (BYLINE_LABEL[f], n))
        if data:
            cms.connect_byline(post_id, data, q)
            out["attached"] = lines
        if missing:
            out["todo"] = ["作者沒掛上（後台找不到或同名不只一位），請到後台確認：" + "、".join(missing)]
    except Exception as e:
        out["attached"] = []
        out["skipped"].append("掛分類與作者失敗：%s" % _short_err(e))
    return out


def _selfcheck_byline():
    from tests.test_einfo_submit import _selfcheck_byline as run   # spec 022: the selftests live in tests/
    run()


# spec 020: related posts are published posts that share this draft's tags, scored by how rare each shared tag is. Fixed code, no model.
# Values from the 12-08 back-test on 38 recent posts whose editors had picked related posts.
RELATED_N = 120000         # rough number of published posts on the site; only the ranking uses it
RELATED_FLOOR = 3.0        # a tag on more than ~6,000 posts (生物多樣性, 生態保育, 能源轉型) adds nothing
RELATED_MIN = 6.0          # lowest score attached: one shared tag on fewer than ~300 posts, or two on fewer than ~6,000
RELATED_YEARS = 5          # older posts are left out: without these, a quarter of the picks were older than five years
# Related posts take about 4 s at most (the tag pages in parallel, each cut off at RELATED_TIMEOUT, then one connect), so they may
# start later than tags. On the 12-08 test-site check, 4 images and the CMS tag suggestion took the call past 40 s and they were skipped.
RELATED_BUDGET = 48
RELATED_TIMEOUT = 3


def _ymd(s):
    d = [int(x) for x in re.findall(r"\d+", s or "")[:3]]
    return tuple(d) if len(d) == 3 else None


def rank_related(tags, pages, exclude, today=None):
    """[(post, shared tag names)], best first, at most cms.RELATED_MAX. pages: {tag: (estimated count, posts on its page 1)}."""
    import cms
    t0 = today or datetime.date.today()
    oldest = (t0.year - RELATED_YEARS, t0.month, t0.day)
    w = {t: math.log(RELATED_N / n) for t, (n, posts) in pages.items() if posts}
    w = {t: v for t, v in w.items() if v >= RELATED_FLOOR}
    cands = {p["id"]: p for t in w for p in pages[t][1] if p["id"] != str(exclude) and (_ymd(p["date"]) or (0,)) >= oldest}
    scored = []
    for p in cands.values():
        shared = [t for t in tags if t in w and t in p["tags"]]
        score = sum(w[t] for t in shared)
        if score >= RELATED_MIN:
            scored.append((score, _ymd(p["date"]), p, shared))
    scored.sort(key=lambda s: (s[0], s[1]), reverse=True)        # highest score, then the newest
    return [(p, shared) for _, _, p, shared in scored[:cms.RELATED_MAX]]


def attach_related(q, post_id, tags, cms):
    """spec 020: connect at most 3 published posts sharing this draft's rarest tags. Never raises: the draft already exists."""
    from concurrent.futures import ThreadPoolExecutor
    out = {"attached": [], "note": None}
    if not tags:
        out["note"] = "沒掛上標籤，沒有找相關文章"
        return out
    spent = time.monotonic() - CALL_START
    if spent > RELATED_BUDGET:
        out["note"] = "上稿已花 %d 秒，怕超過宿主的時間限制，這次沒找相關文章；請到後台接" % spent
        return out
    pages, why = {}, []
    with ThreadPoolExecutor(max_workers=len(tags)) as ex:
        for t, f in [(t, ex.submit(cms.tag_page, t, RELATED_TIMEOUT)) for t in tags]:
            try:
                pages[t] = f.result()
            except Exception as e:
                why.append("標籤「%s」的前台頁讀不到：%s" % (t, _short_err(e)))
    picks = rank_related(tags, pages, post_id)
    lines = ["%s（%s）：共用標籤 %s" % (p["title"], p["id"], "、".join(s)) for p, s in picks]
    if picks:
        try:
            cms.connect_related(post_id, [p["id"] for p, _ in picks], q)
            out["attached"] = lines
        except Exception as e:
            out["suggested"] = lines
            why.append("接相關文章失敗：%s；建議的幾篇請編輯到後台接" % _short_err(e))
    elif pages:
        why.append("沒有共用夠少見標籤的已刊文章，沒有接")
    out["note"] = "；".join(why) or None
    return out


def _selfcheck_related():
    from tests.test_einfo_submit import _selfcheck_related as run   # spec 022: the selftests live in tests/
    run()


def submit_parsed(parsed, report, dry_run=False):
    """The shared part after parsing (both the `.docx` and Google Doc inputs come through here): upload images, build Draft.js, create the draft, report.

    `parsed` has the shape of `parse_docx`; `parsed["zip"]` only needs a `read(media)` that returns the image bytes."""
    cut_warn, parsed = cut_workspace(parsed)                   # a Google Doc was already cut before its images were downloaded
    citations, cite_warn, parsed = split_citations(parsed)     # first: the shorter body shifts the item indexes that images and spans use
    parsed, ann_warn = extract_annotations(parsed)       # after the references: a note paragraph is where the references range ends
    if citations:
        report["citations"] = len(citations["blocks"])
    cite_warn = cut_warn + ann_warn + cite_warn + _watermark_left(parsed["items"])      # spec 025: a marker that was mistyped is still text
    pictures, paragraphs = parsed.get("spare", (0, 0))       # #122
    spare_todo = ["有 %d 張備選圖沒有上傳" % pictures] if pictures else []
    if paragraphs:
        cite_warn.append("「圖片備選」底下的 %d 段文字沒放進草稿，要用請自己貼進後台" % paragraphs)
    # spec 015: reminders only, the draft is not changed
    report["style"] = style_check.check(parsed.get("title") or report.get("title"), parsed["items"])
    if dry_run:
        content = build_content(parsed["items"], {}, parsed.get("spans"))
        report["warnings"] += cite_warn + _orphan_captions(content)
        if spare_todo:
            report.setdefault("todo", []).extend(spare_todo)
        report["blocks"] = dict(Counter(b["type"] for b in content["blocks"]))
        report["images"] = [{"name": p["name"], "media": p["media"],
                             "credit": any(c in p["caption"] for c in CREDIT),
                             **({"watermark": True} if p.get("watermark") and p["media"] is not None else {}),     # a picture with no file is a placeholder: nothing to mark
                             **({"watermark_left": True} if p.get("watermark_left") and p["media"] is not None else {}),
                             **({"watermark_from": p["watermark_from"]} if p.get("watermark_from") and p["media"] is not None else {})}
                            for p in parsed["pairs"]]
        if any(p.get("watermark") for p in parsed["pairs"]):      # spec 025: what a real run would mark
            report["watermark"] = [i["name"] for i in report["images"] if i.get("watermark")]
            if any(i.get("watermark_left") for i in report["images"]):     # spec 031: the ones bottom-left; the others are bottom-right
                report["watermark_left"] = [i["name"] for i in report["images"] if i.get("watermark_left")]
        report["dry_run"] = True
        if parsed.get("byline_plan"):
            report["byline"] = attach_byline(None, None, parsed["byline_plan"], None, dry_run=True)
            if _byline_at_top(parsed) is not None:      # spec 019 §9: what a real run does with the line
                report["byline"]["planned"].insert(-1, "內文第一段的署名「%s」：作者都掛上時從內文拿掉" % parsed["byline_plan"]["line"])
        return report

    _load_env()                        # the plain CLI must work too, so read the local .env itself (values are not printed)
    import cms                         # loaded only when the network is really needed (CLI dry-run is fully offline; and it must come after _load_env)
    gql = cms.gql
    title = parsed["title"]
    if is_dev_endpoint(cms.GQL):
        # Prefix test-site titles automatically, so test drafts do not mix in with real ones (the tools have no delete, so they cannot be cleaned up)
        title = "[TEST] " + title
    elif os.environ.get("EINFO_ALLOW_PROD") != "1":
        # The guard must come before the image upload: placed later, without the production switch the images would go into the production library before the draft is refused
        raise RuntimeError(
            "拒絕寫入：endpoint 看起來是正式站（%s）。確認要對正式站上稿再跑 "
            "`python einfo_submit.py <檔> --prod`，或在環境設 EINFO_ALLOW_PROD=1。" % cms.GQL)
    headers = cms.auth_headers()           # read once; every upload thread shares it instead of rereading the cookie
    timings = report.setdefault("timings", {})
    top, rows, removed = _byline_at_top(parsed), None, None
    if top is not None:                    # spec 019 §9: the byline line leaves the body only when every name on it has one author
        try:
            with timed(timings, "查作者"):
                rows = find_authors(gql, parsed["byline_plan"]["people"])
        except Exception:
            pass                           # the line stays; attach_byline asks again and reports what went wrong
        if rows is not None and all(sum(r["name"].endswith(n) for r in rows) == 1 for _, n in parsed["byline_plan"]["people"]):
            removed = parsed["byline_plan"]["line"]
            parsed = _without(parsed, {top}, parsed["items"], parsed.get("spans") or {})
    with timed(timings, "上傳圖片"):
        photos, actions, warnings = resolve_photos(parsed, cms.gql_with(headers), headers)
    hero, hero_todo, hero_rule = hero_choice(parsed, photos)
    if not hero and not hero_todo:     # no picture in the leading table and none in the body: a person sets both
        hero_todo = ["代表圖與 og image 請在後台設定（代表圖表格沒有圖，內文也沒有圖）"]
    content = build_content(parsed["items"], photos, parsed.get("spans"))

    now = datetime.datetime.now(datetime.timezone.utc)
    data = {"title": title, "state": "draft", "publishTime": now.isoformat(), "content": content}
    data.update(hero_fields(hero))
    if citations:
        data["citations"] = citations
    try:
        with timed(timings, "建草稿"):
            created = gql("mutation($d: PostCreateInput!){ createPost(data:$d){ id title state } }",
                          {"d": data})["createPost"]
    except Exception as e:
        new = sum(1 for a in actions if a.get("action") == "新上傳")
        if not new:
            raise
        raise RuntimeError("圖都處理好了，建草稿時失敗" + _resume_hint(e, new)) from e

    report["draft_id"] = created["id"]
    report["draft_title"] = created["title"]
    report["blocks"] = dict(Counter(b["type"] for b in content["blocks"]))
    report["images"] = actions
    if any(p.get("watermark") for p in parsed["pairs"]):          # spec 025: the pictures that really carry the watermark
        report["watermark"] = [a["name"] for a in actions if a.get("watermark")]
        if any(a.get("watermark_left") for a in actions):         # spec 031: the ones bottom-left; the others are bottom-right
            report["watermark_left"] = [a["name"] for a in actions if a.get("watermark_left")]
        if any(a.get("watermark_existing") for a in actions):     # marked, but the picture already carries the logo: left as it is, for the editor to check
            report["watermark_existing"] = [a["name"] for a in actions if a.get("watermark_existing")]
    # Check only newly uploaded images: existing ones were matched earlier
    with timed(timings, "相似度檢查"):
        report["similar"] = check_duplicates(
            gql, [a["photo_id"] for a in actions if a.get("action") == "新上傳"])
    report["hero_photo_id"] = hero["id"] if hero else None
    report["hero_rule"] = hero_rule
    with timed(timings, "標籤"):
        report["tags"] = attach_tags(gql, created["id"], title + "\n" + "\n".join(b.get("text", "") for b in content["blocks"]), cms)
    # Related posts before the byline: they have a time budget and the byline has none, so they get the earlier clock
    with timed(timings, "相關文章"):
        report["related"] = attach_related(gql, created["id"], report["tags"]["attached"], cms)
    if parsed.get("byline_plan"):
        with timed(timings, "分類作者"):
            report["byline"] = attach_byline(gql, created["id"], parsed["byline_plan"], cms, rows=rows)
        if removed:
            report["byline"]["removed"] = ["內文第一段的署名「%s」已從內文拿掉" % removed]
            if not report["byline"]["attached"]:       # the connect failed after the line had left the body
                report["byline"].setdefault("todo", []).append("作者沒掛上，內文拿掉的署名請貼回或到後台補作者：" + removed)
    report["warnings"] = warnings + cite_warn + _orphan_captions(content)
    done = _attached_fields(report)        # an empty field the tool filled is not left for the editor; a filled one stays, it may say more
    report["todo"] = hero_todo + spare_todo + [
        "%s：%s" % (k, v) if v else "%s（未填）" % k
        for k, v in ([(f.strip("【】"), parsed["meta"].get(f.strip("【】"), "")) for f in FIELDS]) if v or k not in done
    ] + (report.get("byline") or {}).pop("todo", []) + (
        [] if parsed.get("byline_plan") else ["section／categories（分類）"]) + ["publishTime 正式日期"]   # with a plan, byline says what is left
    return report


def _attached_fields(report):
    """The template fields the tool filled on the draft: 標籤, 分類 (section or categories) and 記者 (any byline person, not an outlet)."""
    by = (report.get("byline") or {}).get("attached") or []
    cat = [x for x in by if x.startswith(("大分類", "中分類"))]
    done = {"標籤"} if (report.get("tags") or {}).get("attached") else set()
    if cat:
        done.add("分類")
    if any(not x.startswith(("大分類", "中分類", "稿源")) for x in by):     # 記者, 特約記者, 編譯, 文 or 審校
        done.add("記者")
    return done


def _part_lines(report):
    """Tags, byline and related posts for the command-line report: attached, planned, skipped and why (the MCP host reads the JSON)."""
    t, b, r = (report.get(k) or {} for k in ("tags", "byline", "related"))
    lines = ["標籤：" + "、".join(t["attached"])] if t.get("attached") else []
    lines += b.get("attached", []) + b.get("removed", []) + b.get("planned", []) + b.get("skipped", [])
    lines += ["相關文章：" + x for x in r.get("attached", [])] + ["相關文章（建議，沒接）：" + x for x in r.get("suggested", [])]
    return lines + ["%s：%s" % (k, p["note"]) for k, p in (("標籤", t), ("相關文章", r)) if p.get("note")]


def _print_report(report):
    print("檔案：" + str(report["file"]))
    print("標題：" + str(report["title"]))
    if report.get("draft_id"):
        print("草稿：id=%s（state=draft）" % report["draft_id"])
    print("blocks：" + str(report.get("blocks")))
    if report.get("citations"):
        print("參考資料欄位：%d 筆" % report["citations"])
    if report["images"]:
        print("圖片：")
        for x in report["images"]:
            print("  - " + json.dumps(x, ensure_ascii=False))
    if "watermark" in report:
        left = set(report.get("watermark_left", []))
        print("浮水印（%s）：%s" % ("預計加在" if report.get("dry_run") else "已加在",
                                 "、".join("%s（%s下）" % (n, "左" if n in left else "右") for n in report["watermark"]) or "沒有"))
    if report.get("watermark_existing"):
        print("本來就有浮水印、沒再壓：" + "、".join(report["watermark_existing"]))
    if report.get("originals"):
        print("交稿區原圖：")
        for x in report["originals"]:
            print("  - " + x)
    if report.get("similar"):
        print("圖片相似度比對：")
        for x in _dupe_lines(report["similar"]):
            print("  - " + x)
    if report.get("hero_photo_id"):
        print("代表圖：Photo " + str(report["hero_photo_id"]) + "（og image 也設成同一張）"
              + ("，依據：" + report["hero_rule"] if report.get("hero_rule") else ""))
    if _part_lines(report):
        print("標籤、分類作者與相關文章：")
        for x in _part_lines(report):
            print("  - " + x)
    if report.get("timings"):
        print("各步驟耗時（秒）：" + "、".join("%s %.1f" % kv for kv in report["timings"].items()))
    for label, key in (("⚠️ 警告", "warnings"), ("編輯待補", "todo")):
        if report.get(key):
            print(label + "：")
            for x in report[key]:
                print("  - " + x)
    for level in ("確定", "建議"):                 # spec 015's style reminders (the article text for the AI is not printed)
        if (report.get("style") or {}).get(level):
            print("體例與錯字（%s）：" % level)
            for x in report["style"][level]:
                print("  - " + x)


def _emit_json(run):
    """For the MCP shell (mcpb/submit/run_submit.mjs): write the result as the last line of JSON, errors included, so the shell can relay it as is.
    Always write UTF-8 bytes: a Windows pipe defaults to cp950, which would garble Chinese for Node."""
    try:
        out, code = run(), 0
    except Exception as e:
        out, code = {"error": str(e)}, 1
    sys.stdout.buffer.write((json.dumps(out, ensure_ascii=False) + "\n").encode("utf-8"))
    sys.stdout.buffer.flush()
    if code:
        raise SystemExit(code)


def _selfcheck():
    from tests.test_einfo_submit import _selfcheck as run   # spec 022: the selftests live in tests/
    run()
    from tests.test_watermark import _selfcheck as watermark_check   # spec 025
    watermark_check()


def main():
    """The command line (usage in the module docstring). submit_docx.py, the file the shells run on Windows, calls this."""
    args = [a for a in sys.argv[1:]]
    if "--version" in args:
        print(VERSION)
    elif "--list-tools" in args:                   # for the shell: changing tools or descriptions only needs a new binary, with no shell reinstall
        import cms
        _emit_json(lambda: {"version": VERSION, "tools": cms.tool_list()})
    elif "--watch-login" in args:                  # started detached by browser_session.open_login_window on Windows (#113): closes the login window once the sign-in is done
        import browser_session
        i = args.index("--watch-login")
        if len(args) >= i + 4:
            browser_session.watch_main(*args[i + 1:i + 4])
    elif "--selfcheck" in args:
        _selfcheck()
        import submit_gdoc                       # the same binary's second input: check it together, which also verifies it was bundled into the binary
        submit_gdoc._selfcheck()
        import ga_report                           # spec 013's weekly GA4 numbers ship in this binary too
        ga_report._selfcheck()
        style_check._selfcheck()                   # spec 015
        submit_gdoc.gdoc_originals._selfcheck()    # spec 016
        _selfcheck_tags()                          # spec 018
        _selfcheck_byline()                        # spec 019
        _selfcheck_related()                       # spec 020
        import browser_session                    # browser login and the three --tool tools are also in this binary, for the same reason
        import cms
        browser_session._selftest()
        cms._selfcheck()
    elif "--tool" in args:                         # for the MCP shell: submit, open the login window, view drafts. Identity (password or cookie) is handled only here and never leaves this process
        _load_env()
        import cms
        name, raw = (args[args.index("--tool") + 1:] + ["", "{}"])[:2]
        _emit_json(lambda: cms.run_tool(name, raw))     # arguments are validated against the tool's JSON Schema (the shell does not validate)
    elif "--dupes" in args:                        # after submitting, look up the asynchronous similar-image matches
        _load_env()
        import cms
        for x in _dupe_lines(check_duplicates(cms.gql,
                                              args[args.index("--dupes") + 1].split(","))):
            print("- " + x)
    elif not args:
        print(__doc__)
    else:
        dry = "--dry-run" in args
        if "--prod" in args:                       # only an explicit human choice may touch the production site (the AI path cannot set this)
            os.environ["EINFO_ALLOW_PROD"] = "1"
        target = [a for a in args if not a.startswith("--")][0]
        run = submit
        if target.startswith("https://docs.google.com/"):   # Google Doc tabs go through submit_gdoc.py; there is only this one binary
            import submit_gdoc
            run = submit_gdoc.submit
        _print_report(run(target, dry_run=dry))


if __name__ == "__main__":
    main()
