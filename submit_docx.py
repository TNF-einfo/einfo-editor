"""Submission `.docx` -> CMS draft: a **deterministic pipeline**.

Publishing is transport, not authoring: the manuscript text goes verbatim from the docx into the CMS, **with no
model in between**. This can run as a plain CLI (no model involved); the MCP tools are only a thin shell around it.

    python submit_docx.py <file.docx>            # parse + submit (state is hard-coded to draft)
    python submit_docx.py <file.docx> --dry-run  # parse only, no network, print the report
    python submit_docx.py --selfcheck            # golden test (uses templates/交稿模板.docx, no network)
    python submit_docx.py --dupes 137968,137969  # look up similar-image matches for these images (computed asynchronously by the site, available after a few minutes)
    python submit_docx.py --tool list_posts '{"n": 5}'   # for the MCP shell: the four tools in cms.TOOLS (including submit_gdoc), prints one line of JSON
    python submit_docx.py --list-tools           # for the shell: tool list, descriptions and input JSON Schemas, one line of JSON
    python submit_docx.py --version              # this binary's version (separate from the shell's version)

The format rules are based on real submissions and articles on the production site: see templates/README.md.
Exceptions outside the format (tables, several hero images, image count not matching marker count) are
**never guessed**; they are listed in the report for manual handling.
An image whose caption has no credit is still uploaded, and the report reminds the editor to fill it in in the back end.
"""
import datetime
import hashlib
import json
import math
import os
import re
import sys
import time
import zipfile
from collections import Counter
from xml.etree import ElementTree as ET

import style_check

# The submit binary's version: this is what latest.json on einfo-dist states, and the shell compares against it. The shell's version is the manifest's version; the two are separate
VERSION = "0.13.0"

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
    pre_media, body_media, items = [], [], []
    for el in body:
        if el.tag == W + "tbl":
            # Tables are not forced into body text; a leading table (the hero-image cell) only yields its images
            (body_media if in_body else pre_media).extend(_media_of(el, rels))
            if in_body:
                items.append(("table", "[表格：請人工處理]"))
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
        body_media.extend(_media_of(el, rels))
        if not text or any(x in text[:12] for x in NOISE):
            continue           # drop empty paragraphs (a Google export can have dozens) and noise
        kind = ("h" + level if level else
                "list" if el.find("./" + W + "pPr/" + W + "numPr") is not None else "p")
        items.append((kind, text))

    # The image count is the deduplicated order of appearance and **counts body images only** (the leading hero image is not in the count)
    parsed = {
        "title": title,
        "items": items,
        "meta": meta,
        "pre_media": list(dict.fromkeys(pre_media)),
        "body_media": list(dict.fromkeys(body_media)),
        "styles_seen": styles_seen,
        "zip": z,
    }
    parsed["pairs"] = _pair_images(items, parsed["body_media"])
    return parsed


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


def build_content(items, photos, spans=None, markers=True):
    """items + {item index: (photo, caption)} -> Draft.js raw state.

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
                photo, caption = photos[idx]
                caption = caption.replace("\v", "\n")
                # The editor's Image Caption box shows captionRichText whenever it is an object (desc only when it is null), and on a
                # caption edit it writes desc = the blocks' text joined by "\n"; so both carry the caption, one block per line
                rich = [{"key": _key("cap%d" % n, i), "text": line, "type": "unstyled", "depth": 0, "inlineStyleRanges": [],
                         "entityRanges": [], "data": {}} for i, line in enumerate(caption.split("\n"))] if caption else []
                entity_map[str(ei)] = {
                    "type": "image",
                    "mutability": "IMMUTABLE",
                    "data": {"id": photo["id"], "desc": caption, "name": photo.get("name"),
                             "resized": photo.get("resized") or {},
                             "resizedWebp": photo.get("resizedWebp") or {},
                             "imageFile": photo.get("imageFile") or {},
                             "__typename": "Photo",
                             "captionRichText": {"blocks": rich, "entityMap": {}}},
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
    field. Images there are neither downloaded nor uploaded. Returns (warnings, parsed); `parsed` itself is never changed, and nothing
    found returns it as given."""
    items = parsed["items"]
    start = next((i for i, (k, t) in enumerate(items) if _workspace(k, t)), None)
    if start is None:
        return [], parsed
    heads = [i for i, (k, t) in enumerate(items) if k in ("p", "h2", "h3", "h4") and _bare(t) == "參考資料"]
    if heads and heads[-1] > start:
        keep = set(range(heads[-1], _cite_end(items, heads[-1])))
    else:       # reference lines there without the heading are kept too: at the end of the body split_citations takes them
        pairs = parsed.get("pairs", [])
        keep = set(_cite_run(items, start, {p["idx"] for p in pairs} | {p["idx"] + 1 for p in pairs if p["caption"]}))
    gone = set(range(start, len(items))) - keep
    media = {p["media"] for p in parsed.get("pairs", []) if p["idx"] in gone and p.get("media")}
    out = _without(parsed, gone, items, parsed.get("spans") or {})
    out["body_media"] = [m for m in parsed.get("body_media", []) if m not in media]
    if isinstance(parsed.get("images"), dict):          # a Google Doc's images before download: {object id: link}
        out["images"] = {o: u for o, u in parsed["images"].items() if o not in media}
    n = sum(1 for x in gone if items[x][1].strip() and not items[x][1].startswith(("【圖片】", "【圖說】")))
    return ["「%s」以下是寫稿的工作區（%d 段、%d 張圖），沒放進草稿，要用請自己貼進後台" % (_bare(items[start][1]), n, len(media))], out


def split_citations(parsed):
    """Move the paragraphs under the last top-level "參考資料" heading into a citations Draft.js state.
    Returns (citations content or None, warnings, parsed). `parsed` itself is never changed: on a hit the third value is a copy whose items, spans and
    image pairs' "idx" are shifted to the shorter body, and without a hit it is `parsed` as given.

    Range: the item after the heading up to the next subheading, the end, a lookalike heading (參考文獻 ...) or a paragraph that starts with a
    dropdown marker (that paragraph and what follows stay in the body). Every non-empty paragraph or list item becomes one list item; empty
    paragraphs in the range go with them. Only links are carried (the field has no italic button), and a soft line break (U+000B) becomes a space
    (same length, so spans stay in place). Tables and images (found through the image pairs, not through text) stay in the body. Nothing found: nothing changes."""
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
    texts = [items[x][1].replace("\v", " ") for x in cites]
    cspans = {n: [sp for sp in spans.get(x, []) if sp[2] == "link"] for n, x in enumerate(cites)}
    content = build_content([("list", t) for t in texts], {}, cspans, markers=False)
    rest = _without(parsed, gone, items, spans)
    note = "參考資料 %d 筆放進「參考資料」欄位（%d 個連結）" % (len(texts), len(content["entityMap"]))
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


def shrink(data, limit=MAX_BYTES):
    """Compress an image over limit, staying as close to limit as possible to keep quality.
    For JPEG, first find the highest quality that fits at the original size (binary search over 70-95); only if it still does not fit at quality 70 is it
    scaled down proportionally, searching quality again at each step.
    A transparent PNG stays PNG (scaled only, never converted) and gets the largest size that fits. The scale is first estimated from file size being roughly proportional to pixel count, then reduced by a tenth each step.
    Returns (bytes, new extension); if not over the limit, returns the data unchanged with extension None."""
    if len(data) <= limit:
        return data, None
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
    """A failure after some images were already uploaded: say that calling again resumes (resolve_photos reuses any image found by name and does not re-upload)."""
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
    photos, actions, warnings = {}, [], []
    if parsed["pairs"] and any(p["media"] is None for p in parsed["pairs"]):
        warnings.append("【圖片】標記 %d 組、正文圖檔 %d 張——數量不符，全部留佔位不猜"
                        % (len(parsed["pairs"]), len(parsed["body_media"])))
    pairs = parsed["pairs"]
    total = len(pairs)
    workers = upload_workers()
    lock, stop, uploaded = threading.Lock(), threading.Event(), [0]
    zlock = threading.Lock()

    class _Zip:                            # one ZipFile object is not safe to read from several threads at once
        def read(self, media):
            with zlock:
                return parsed["zip"].read(media)

    def run(ks):
        out = {}
        for k in ks:
            if stop.is_set():
                break
            pair = pairs[k]
            try:
                photo = _find_photo(gql, pair["name"])
                action, note = "既有", None
                if photo is None and pair["media"] is not None and not stop.is_set():
                    photo, note = _upload_retry(gql, _Zip(), pair["media"], pair["name"], pair["caption"], headers, stop)
                    with lock:
                        uploaded[0] += 1
                    action = "新上傳"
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
            out[k] = (photo, action, note)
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
        photo, action, note = done[k]
        if photo is None:
            actions.append({"name": pair["name"], "action": "留佔位（無法配對圖檔）"})
            continue
        if action == "新上傳" and not any(c in pair["caption"] for c in CREDIT):   # still uploaded; only a reminder
            warnings.append("圖說沒寫出處，已照傳，記得到後台補：" + pair["name"])
        photos[pair["idx"]] = (photo, pair["caption"])
        actions.append({"name": pair["name"], "photo_id": photo["id"], "action": action,
                        **({"shrunk": note} if note else {})})
    return photos, actions, warnings


def check_duplicates(gql, photo_ids):
    """Look up the similar-image matches the site computed for these Photos (`possibleDuplicates`, mainly pHash distance).

    shortcut: no polling or waiting. The hook takes minutes and is usually unfinished at submit time, so pending is reported as is
    and the user looks it up later with `--dupes <id,id>`. Add polling only if answers are needed right at submit time (it would stall submission for minutes)."""
    if not photo_ids:
        return []
    q = "query($w: PhotoWhereInput!){ photos(where:$w){ " + DUP_SEL + " } }"
    rows = gql(q, {"w": {"id": {"in": [str(i) for i in photo_ids]}}})["photos"]
    return [{"photo_id": r["id"], "name": r["name"], "phash": r.get("phash"),
             "status": r.get("imageVectorStatus"),
             "duplicates": [d.get("id") for d in (r.get("possibleDuplicates") or [])]}
            for r in rows]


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
        lines.append("↑ 比對是非同步的，數分鐘後回查：python submit_docx.py --dupes " + ",".join(pending))
    if lines:
        lines.append("（站方比對＝pHash：調色／壓縮／縮放／浮水印抓得到，裁切／旋轉／大幅改構圖會漏，"
                     "QA 報告見 einfo-scratch/image-sim-test/）")
    return lines


def resolve_hero(parsed, gql):
    """Hero image: the first image in the leading block. If it is the same file as one in the body, reuse that Photo; otherwise do not guess and list it as to-do."""
    if not parsed["pre_media"]:
        return None, []
    todo = []
    first = parsed["pre_media"][0]
    same = [p["name"] for p in parsed["pairs"] if p["media"] == first]
    hero = _find_photo(gql, same[0]) if same else None
    if hero is None:
        todo.append("代表圖（%s）在正文找不到對應的【圖片】→ 缺檔名與圖說，請編輯自行設定 heroImage" % first)
    if len(parsed["pre_media"]) > 1:
        todo.append("前置區塊還有 %d 張圖未處理（只取第一張當代表圖）" % (len(parsed["pre_media"]) - 1))
    return hero, todo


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
    """spec 018: only existing tags, at most 5, featured first, new ones dropped, tags.connect only, failures never raise."""
    import cms
    global CALL_START

    def ex(i, featured=False):
        return {"kind": "featured-existing" if featured else "existing", "suggestedName": "t%d" % i,
                "existingTag": {"id": str(i), "name": "t%d" % i, "isFeatured": featured}}
    cands = [ex(1), ex(2), ex(3, True), ex(4), ex(5), ex(6), ex(1),
             {"kind": "new", "suggestedName": "新詞"}, {"kind": "existing", "suggestedName": "沒有 id"}]

    def make(fail=()):
        sent = []

        def q(query, v=None):
            sent.append((query, v))
            name = next(k for k in ("suggestPostTagsWithAi", "tagsCount", "tags(", "updatePost") if k in query)
            if name in fail:
                raise RuntimeError([{"message": name + " 壞了"}])
            if name == "suggestPostTagsWithAi":
                return {"suggestPostTagsWithAi": {"candidates": cands}}
            if name == "tagsCount":
                return {"tagsCount": 3}
            if name == "tags(":
                return {"tags": [{"id": "7", "name": "合作 社", "isFeatured": False}, {"id": "8", "name": "農業", "isFeatured": True},
                                 {"id": "9", "name": "海", "isFeatured": False}]}
            return {"updatePost": {"tags": [{"id": c["id"], "name": "n" + c["id"]} for c in v["c"]]}}
        return q, sent

    def connects(sent):
        return [s for s in sent if "updatePost" in s[0]]
    CALL_START = time.monotonic()
    q, sent = make()
    r = attach_tags(q, "42", "文字", cms)
    up = connects(sent)
    assert len(up) == 1 and up[0][1]["id"] == "42" and [c["id"] for c in up[0][1]["c"]] == ["3", "1", "2", "4", "5"], up
    assert "connect" in up[0][0] and "create" not in up[0][0], up[0][0]
    assert r == {"attached": ["n3", "n1", "n2", "n4", "n5"], "dropped_new": ["新詞"], "source": "後台 AI 建議", "note": None}, r
    q, sent = make(fail=("suggestPostTagsWithAi",))      # AI suggestion fails: name matching, no AI, one-letter names ignored
    r = attach_tags(q, "42", "農業合作社的農業，臺灣海", cms)
    assert [c["id"] for c in connects(sent)[0][1]["c"]] == ["8", "7"] and r["source"].startswith("名稱比對"), (r, sent)
    assert "suggestPostTagsWithAi 壞了" in r["note"], r
    q, sent = make(fail=("updatePost",))                 # attaching fails: reported, the draft stands
    r = attach_tags(q, "42", "x", cms)
    assert r["attached"] == [] and "掛標籤失敗" in r["note"], r
    CALL_START = time.monotonic() - TAG_BUDGET - 1       # over the time budget: nothing is sent
    q, sent = make()
    r = attach_tags(q, "42", "x", cms)
    assert sent == [] and "沒掛標籤" in r["note"], r
    CALL_START = time.monotonic()
    print("tags selfcheck ok")


def attach_byline(q, post_id, plan, cms, dry_run=False):
    """spec 019: connect the draft's section, categories and one author field from the folder plan. Existing records only, `connect` only;
    never raises, because the draft already exists. A dry run sends nothing and lists what would be attached."""
    from submit_gdoc import BYLINE_LABEL
    who = "名字以「%s」結尾的作者" % plan["person"] if plan["person"] else None
    if dry_run:
        lines = ["大分類：" + plan["section"]] + ["中分類：" + c for c in plan["categories"]]
        lines += [BYLINE_LABEL[plan["field"]] + "：" + who] * bool(who)
        return {"planned": lines + plan["notes"] + ["正式上稿時才對到後台"]}
    out = {"attached": [], "skipped": list(plan["notes"])}
    data = {}

    def find(kind, label, name, op):
        rows = q("query($n: String!){ %s(where: { name: { %s: $n } }, take: 10){ id name } }" % (kind, op), {"n": name})[kind]
        if len(rows) == 1:
            return rows[0]
        if rows:
            out["skipped"].append(label % name + ("有 %d 位，沒有接" if kind == "authors" else "有 %d 筆，沒有接") % len(rows))
        else:
            out["skipped"].append("找不到" + (label % name))
    try:
        lines = []
        sec = find("sections", "大分類「%s」", plan["section"], "equals")
        if sec:
            data["section"] = {"connect": {"id": sec["id"]}}
            lines.append("大分類：" + sec["name"])
        cats = [c for c in (find("categories", "中分類「%s」", n, "equals") for n in plan["categories"]) if c]
        if cats:
            data["categories"] = {"connect": [{"id": c["id"]} for c in cats]}
            lines += ["中分類：" + c["name"] for c in cats]
        if who:
            au = find("authors", "名字以「%s」結尾的作者", plan["person"], "endsWith")
            if au:
                data[plan["field"]] = {"connect": [{"id": au["id"]}]}
                lines.append(BYLINE_LABEL[plan["field"]] + "：" + au["name"])
        if data:
            cms.connect_byline(post_id, data, q)
            out["attached"] = lines
    except Exception as e:
        out["attached"] = []
        out["skipped"].append("掛分類與作者失敗：%s" % _short_err(e))
    return out


def _selfcheck_byline():
    """spec 019: connect only, exactly one author, zero or several skipped, failures never raise, a dry run sends nothing."""
    import cms
    plan = {"section": "時事新聞", "categories": ["台灣新聞"], "field": "reporters", "person": "小明", "notes": []}

    def make(authors=(("5", "王小明"),), fail=()):
        sent = []

        def q(query, v=None):
            sent.append((query, v))
            name = next(k for k in ("sections(", "categories(", "authors(", "updatePost") if k in query)
            if name in fail:
                raise RuntimeError([{"message": name + " 壞了"}])
            if name == "updatePost":
                return {"updatePost": {"id": v["id"]}}
            key = name[:-1]
            return {key: [{"id": i, "name": n} for i, n in {"sections": [("1", "時事新聞")], "categories": [("2", "台灣新聞")],
                                                              "authors": list(authors)}[key]]}
        return q, sent
    q, sent = make()
    r = attach_byline(q, "42", plan, cms)
    up = [s for s in sent if "updatePost" in s[0]]
    assert len(up) == 1 and up[0][1] == {"id": "42", "d": {"section": {"connect": {"id": "1"}}, "categories": {"connect": [{"id": "2"}]},
                                                           "reporters": {"connect": [{"id": "5"}]}}}, up
    assert not any(w in s[0] for s in sent for w in ("create", "set:", "disconnect")), sent
    assert r == {"attached": ["大分類：時事新聞", "中分類：台灣新聞", "記者：王小明"], "skipped": []}, r
    for authors, want in (((), "找不到名字以「小明」結尾的作者"), ((("5", "王小明"), ("6", "李小明")), "名字以「小明」結尾的作者有 2 位，沒有接")):
        q, sent = make(authors)
        r = attach_byline(q, "42", plan, cms)
        d = [s for s in sent if "updatePost" in s[0]][0][1]["d"]
        assert "reporters" not in d and "section" in d and r["skipped"] == [want], (r, d)
        assert r["attached"] == ["大分類：時事新聞", "中分類：台灣新聞"], r
    q, sent = make(fail=("updatePost",))
    r = attach_byline(q, "42", plan, cms)
    assert r["attached"] == [] and "掛分類與作者失敗：updatePost 壞了" in r["skipped"], r
    q, sent = make(fail=("sections(",))
    assert attach_byline(q, "42", plan, cms)["skipped"] == ["掛分類與作者失敗：sections( 壞了"]
    q, sent = make()
    r = attach_byline(q, "42", plan, cms, dry_run=True)
    assert sent == [] and r == {"planned": ["大分類：時事新聞", "中分類：台灣新聞", "記者：名字以「小明」結尾的作者", "正式上稿時才對到後台"]}, r
    q, sent = make()                                      # no byline planned: nothing asked about authors
    attach_byline(q, "42", dict(plan, field=None, person=None), cms)
    assert not any("authors(" in s[0] for s in sent), sent
    print("byline selfcheck ok")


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
    """spec 020: relatedPosts.connect only, on the new draft, at most 3, rare tags first, common tags and old posts left out,
    failures never raise, no tags means no network."""
    import cms
    global CALL_START
    page = ('<html><script id="__NEXT_DATA__" type="application/json" nonce="n">{"props": {"pageProps": {"totalPages": %d, "posts": %s}}}'
            '</script></html>')
    n, posts = cms.parse_tag_page(page % (1, json.dumps([{"id": "post-12", "title": "甲‮乙​", "date": "2026年11月29日", "tags": ["稀有"]},
                                                         {"id": "post-x", "title": "壞"}, {"id": "13", "tags": [{"name": "稀有"}]}])))
    assert n == 2 and [p["id"] for p in posts] == ["12", "13"] and posts[0]["title"] == "甲乙" and posts[1]["tags"] == ["稀有"], (n, posts)
    assert cms.parse_tag_page(page % (40, json.dumps([{"id": "1"}] * 12)))[0] == 480
    assert cms.SITES.get(cms.httpx.URL("https://cms-dev.e-info.org.tw/api/graphql").host) == "https://dev.e-info.org.tw"

    def post(i, tags, days=30):
        d = datetime.date.today() - datetime.timedelta(days=days)
        return {"id": str(i), "title": "t%d" % i, "date": "%d年%d月%d日" % (d.year, d.month, d.day), "tags": tags}
    # 系列 10.1, 中 4.8, 次 4.1 points; 大 is under the floor; 6 is six years old; 42 is the draft itself
    pages = {"系列": (5, [post(1, ["系列", "大"], 20), post(2, ["系列"], 10), post(42, ["系列"]), post(6, ["系列"], 6 * 366)]),
             "中": (1000, [post(3, ["中", "次"]), post(4, ["中"])]),
             "次": (2000, [post(3, ["中", "次"])]),
             "大": (25000, [post(5, ["大"]), post(1, ["系列", "大"], 20)])}
    got = rank_related(["系列", "中", "次", "大"], pages, "42")
    assert [(p["id"], s) for p, s in got] == [("2", ["系列"]), ("1", ["系列"]), ("3", ["中", "次"])], got

    def make(fail=()):
        sent = []

        def q(query, v=None):
            sent.append((query, v))
            if "updatePost" in fail:
                raise RuntimeError([{"message": "updatePost 壞了"}])
            return {"updatePost": {"id": v["id"]}}
        return q, sent

    def fake_page(t, timeout=None):
        assert timeout == RELATED_TIMEOUT, timeout
        if t == "壞":
            raise RuntimeError("連不上")
        return pages[t]
    real, cms.tag_page = cms.tag_page, fake_page
    try:
        CALL_START = time.monotonic()
        q, sent = make()
        r = attach_related(q, "42", ["系列", "中", "次", "大", "壞"], cms)
        assert len(sent) == 1 and sent[0][1] == {"id": "42", "c": [{"id": "2"}, {"id": "1"}, {"id": "3"}]}, sent
        assert "relatedPosts: { connect" in sent[0][0] and not any(w in sent[0][0] for w in ("create", "set:", "disconnect")), sent
        assert r["attached"][0] == "t2（2）：共用標籤 系列" and "標籤「壞」的前台頁讀不到" in r["note"], r
        q, sent = make(fail=("updatePost",))
        r = attach_related(q, "42", ["系列"], cms)
        assert r["attached"] == [] and len(r["suggested"]) == 2 and "接相關文章失敗" in r["note"], r
        q, sent = make()
        assert attach_related(q, "42", ["大", "中"], cms) == {"attached": [], "note": "沒有共用夠少見標籤的已刊文章，沒有接"} and not sent
        CALL_START = time.monotonic() - TAG_BUDGET - 1        # past the tags' budget, still inside this one
        assert attach_related(q, "42", ["系列"], cms)["attached"] and len(sent) == 1, sent
        q, sent = make()
        cms.tag_page = None                                   # no tags, or over the time budget: nothing fetched, nothing sent
        assert attach_related(q, "42", [], cms)["note"] == "沒掛上標籤，沒有找相關文章" and not sent
        CALL_START = time.monotonic() - RELATED_BUDGET - 1
        assert "沒找相關文章" in attach_related(q, "42", ["系列"], cms)["note"] and not sent
    finally:
        cms.tag_page, CALL_START = real, time.monotonic()
    rep = {"tags": {"attached": ["甲", "乙"]}, "byline": {"attached": ["大分類：時事新聞", "記者：某某"], "skipped": []},
           "related": {"attached": [], "note": "上稿已花 50 秒"}}
    assert _attached_fields(rep) == {"標籤", "分類", "記者"}, _attached_fields(rep)
    assert _attached_fields({"byline": {"attached": ["中分類：台灣新聞"]}, "tags": {"attached": []}}) == {"分類"}
    assert _attached_fields({"byline": {"attached": ["特約記者：某某"]}}) == {"記者"} and _attached_fields({}) == set()
    assert _part_lines(rep) == ["標籤：甲、乙", "大分類：時事新聞", "記者：某某", "相關文章：上稿已花 50 秒"], _part_lines(rep)
    print("related selfcheck ok")


def submit_parsed(parsed, report, dry_run=False):
    """The shared part after parsing (both the `.docx` and Google Doc inputs come through here): upload images, build Draft.js, create the draft, report.

    `parsed` has the shape of `parse_docx`; `parsed["zip"]` only needs a `read(media)` that returns the image bytes."""
    cut_warn, parsed = cut_workspace(parsed)                   # a Google Doc was already cut before its images were downloaded
    citations, cite_warn, parsed = split_citations(parsed)     # first: the shorter body shifts the item indexes that images and spans use
    parsed, ann_warn = extract_annotations(parsed)       # after the references: a note paragraph is where the references range ends
    if citations:
        report["citations"] = len(citations["blocks"])
    cite_warn = cut_warn + ann_warn + cite_warn
    # spec 015: reminders only, the draft is not changed
    report["style"] = style_check.check(parsed.get("title") or report.get("title"), parsed["items"])
    if dry_run:
        content = build_content(parsed["items"], {}, parsed.get("spans"))
        report["warnings"] += cite_warn + _orphan_captions(content)
        report["blocks"] = dict(Counter(b["type"] for b in content["blocks"]))
        report["images"] = [{"name": p["name"], "media": p["media"],
                             "credit": any(c in p["caption"] for c in CREDIT)}
                            for p in parsed["pairs"]]
        report["dry_run"] = True
        if parsed.get("byline_plan"):
            report["byline"] = attach_byline(None, None, parsed["byline_plan"], None, dry_run=True)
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
            "`python submit_docx.py <檔> --prod`，或在環境設 EINFO_ALLOW_PROD=1。" % cms.GQL)
    headers = cms.auth_headers()           # read once; every upload thread shares it instead of rereading the cookie
    photos, actions, warnings = resolve_photos(parsed, cms.gql_with(headers), headers)
    hero, hero_todo = resolve_hero(parsed, gql)
    if not hero and not hero_todo:     # a Google Doc has no leading block, so the hero image always has to be set by a person
        hero_todo = ["代表圖請在後台設定（工具沒有設 heroImage）"]
    content = build_content(parsed["items"], photos, parsed.get("spans"))

    now = datetime.datetime.now(datetime.timezone.utc)
    data = {"title": title, "state": "draft", "publishTime": now.isoformat(), "content": content}
    if hero:
        data["heroImage"] = {"connect": {"id": hero["id"]}}
    if citations:
        data["citations"] = citations
    try:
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
    # Check only newly uploaded images: existing ones were matched earlier
    report["similar"] = check_duplicates(
        gql, [a["photo_id"] for a in actions if a.get("action") == "新上傳"])
    report["hero_photo_id"] = hero["id"] if hero else None
    report["tags"] = attach_tags(gql, created["id"], title + "\n" + "\n".join(b.get("text", "") for b in content["blocks"]), cms)
    # Related posts before the byline: they have a time budget and the byline has none, so they get the earlier clock
    report["related"] = attach_related(gql, created["id"], report["tags"]["attached"], cms)
    if parsed.get("byline_plan"):
        report["byline"] = attach_byline(gql, created["id"], parsed["byline_plan"], cms)
    report["warnings"] = warnings + cite_warn + _orphan_captions(content)
    done = _attached_fields(report)        # an empty field the tool filled is not left for the editor; a filled one stays, it may say more
    report["todo"] = hero_todo + [
        "%s：%s" % (k, v) if v else "%s（未填）" % k
        for k, v in ([(f.strip("【】"), parsed["meta"].get(f.strip("【】"), "")) for f in FIELDS]) if v or k not in done
    ] + ([] if parsed.get("byline_plan") else ["section／categories（分類）"]) + ["publishTime 正式日期"]   # with a plan, byline says what is left
    return report


def _attached_fields(report):
    """The template fields the tool filled on the draft: 標籤, 分類 (section or categories) and 記者 (any byline person)."""
    by = (report.get("byline") or {}).get("attached") or []
    cat = [x for x in by if x.startswith(("大分類", "中分類"))]
    done = {"標籤"} if (report.get("tags") or {}).get("attached") else set()
    if cat:
        done.add("分類")
    if len(by) > len(cat):             # 記者, 特約記者, 編譯 or 文
        done.add("記者")
    return done


def _part_lines(report):
    """Tags, byline and related posts for the command-line report: attached, planned, skipped and why (the MCP host reads the JSON)."""
    t, b, r = (report.get(k) or {} for k in ("tags", "byline", "related"))
    lines = ["標籤：" + "、".join(t["attached"])] if t.get("attached") else []
    lines += b.get("attached", []) + b.get("planned", []) + b.get("skipped", [])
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
    if report.get("originals"):
        print("交稿區原圖：")
        for x in report["originals"]:
            print("  - " + x)
    if report.get("similar"):
        print("圖片相似度比對：")
        for x in _dupe_lines(report["similar"]):
            print("  - " + x)
    if report.get("hero_photo_id"):
        print("代表圖：Photo " + str(report["hero_photo_id"]))
    if _part_lines(report):
        print("標籤、分類作者與相關文章：")
        for x in _part_lines(report):
            print("  - " + x)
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
    """Golden test: the parsed structure of the template docx stays fixed (no network). A regression makes it fail."""
    assert re.fullmatch(r"\d+\.\d+\.\d+", VERSION), "版本號格式不對，殼會整份丟掉：" + VERSION
    here = os.path.dirname(os.path.abspath(__file__))
    tpl = os.path.join(here, "templates", "交稿模板.docx")
    p = parse_docx(tpl)
    assert p["title"] and p["title"].startswith("主標寫在這一行"), p["title"]
    assert set(p["meta"]) == {"記者", "攝影", "分類", "標籤", "前言"}, p["meta"]
    assert len(p["pairs"]) == 2, p["pairs"]
    assert all(any(c in x["caption"] for c in CREDIT) for x in p["pairs"]), "模板圖說要有出處範例"
    got = dict(Counter(b["type"] for b in build_content(p["items"], {})["blocks"]))
    assert got == {"unstyled": 6, "header-three": 3, "unordered-list-item": 3}, got
    # Image bytes never enter the report or any context
    assert "base64" not in json.dumps(submit(tpl, dry_run=True), ensure_ascii=False)
    # Rule from real manuscripts: pair only when marker count equals image count
    assert _pair_images([("p", "【圖片】a"), ("p", "【圖說】攝影：x")], [])[0]["media"] is None
    # Heading level: when the styleId is not Heading2 it must be recognized by style name;
    # the character style Heading2Char must not be mistaken for a heading
    import io
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("word/styles.xml",
                    '<?xml version="1.0"?><w:styles xmlns:w="%s">'
                    '<w:style w:styleId="afb"><w:name w:val="標題 2"/></w:style>'
                    '<w:style w:styleId="Heading3"><w:name w:val="heading 3"/></w:style>'
                    '<w:style w:styleId="Heading2Char"><w:name w:val="Heading 2 Char"/></w:style>'
                    '</w:styles>' % W.strip("{}"))
    assert _heading_levels(zipfile.ZipFile(buf)) == {"afb": "2", "Heading3": "3"}, "標題樣式判定壞了"
    assert p["styles_seen"] and "Heading2" in p["styles_seen"], p["styles_seen"]
    # User folders must resolve to real paths: after a OneDrive move, a hard-coded ~/Desktop is an empty old folder.
    # Check once against the registry, so the winreg part cannot fail silently unnoticed.
    dirs = _user_dirs()
    assert dirs and all(os.path.isabs(d) for d in dirs), dirs
    if sys.platform == "win32":
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Explorer\Shell Folders") as k:
            real = winreg.QueryValueEx(k, "Desktop")[0]
        assert real in dirs, ("註冊表的桌面路徑沒被收進來", real, dirs)
    # File location: a bare file name must be found; several matches or none must be reported rather than picked arbitrarily
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        for name in ("202609_某某交稿區.docx", "202608_某某交稿區.docx", "別人的稿.docx", "~$暫存.docx"):
            open(os.path.join(d, name), "w").close()
        assert resolve_path("別人的稿", [d]) == os.path.join(d, "別人的稿.docx")
        assert resolve_path("202609_某某交稿區.docx", [d]).endswith("202609_某某交稿區.docx")
        for bad, want in (("某某", "不猜"), ("不存在的稿", "找不到")):
            try:
                resolve_path(bad, [d])
                raise AssertionError("該擋沒擋：" + bad)
            except RuntimeError as e:
                assert want in str(e), (bad, str(e))
                assert "~$暫存" not in str(e), "Word 暫存檔不該列進候選"
    # Production guard: dev/test/localhost count as dev, the rest as production (a wrong call would add or omit the [TEST] prefix wrongly)
    assert is_dev_endpoint("https://cms-dev.e-info.org.tw/api/graphql")
    assert not is_dev_endpoint("https://cms.e-info.org.tw/api/graphql")
    # Similar-image report: three states, matched / none found / not computed yet (pure strings, no network)
    lines = _dupe_lines([{"photo_id": "1", "name": "a", "phash": "h", "status": "success",
                          "duplicates": ["9", "8"]},
                         {"photo_id": "2", "name": "b", "phash": None, "status": "pending",
                          "duplicates": []},
                         {"photo_id": "3", "name": "c", "phash": "h3", "status": "success",
                          "duplicates": []}])
    assert lines[0].startswith("⚠️") and "Photo 9、8" in lines[0], lines
    assert "尚未算完" in lines[1] and "查無相似圖" in lines[2], lines
    assert lines[3].endswith("--dupes 2"), lines
    assert _dupe_lines([]) == []
    # An image that failed to upload: the caption stays in the placeholder text and does not vanish from the draft; the caption item does not become a separate paragraph
    ph = build_content([("p", "【圖片】a"), ("p", "【圖說】甲。攝影：乙"), ("p", "正文")], {})["blocks"]
    assert [b["text"] for b in ph] == ["[圖片待處理] 【圖片】a｜圖說：甲。攝影：乙", "正文"], ph
    assert not _orphan_captions({"blocks": ph})
    # An image at the start, two images in a row and an image at the end each get an empty paragraph next to them; an image between text does not
    pic = {"id": "1"}
    adj = build_content([("p", "【圖片】a"), ("p", "【圖片】b"), ("p", "正文"), ("p", "【圖片】c")],
                        {0: (pic, ""), 1: (pic, ""), 3: (pic, "")})["blocks"]
    types = [b["type"] for b in adj]
    assert types == ["unstyled", "atomic", "unstyled", "atomic", "unstyled", "atomic", "unstyled"], types
    assert [b["text"] for b in adj if b["type"] == "unstyled"] == ["", "", "正文", ""], adj
    assert len({b["key"] for b in adj}) == len(adj), adj
    mid = [b["type"] for b in build_content([("p", "前"), ("p", "【圖片】a"), ("p", "後")], {1: (pic, "")})["blocks"]]
    assert mid == ["unstyled", "atomic", "unstyled"], mid
    # The editor's Image Caption box reads captionRichText: one block per caption line, joined by "\n" it equals desc; no caption, no block
    em = build_content([("p", "【圖片】a"), ("p", "【圖片】b")], {0: (pic, "甲。\v攝影：乙"), 1: (pic, "")})["entityMap"]
    cap = em["0"]["data"]["captionRichText"]
    assert [b["text"] for b in cap["blocks"]] == ["甲。", "攝影：乙"] and em["0"]["data"]["desc"] == "甲。\n攝影：乙", em["0"]
    assert all(b["type"] == "unstyled" and b["entityRanges"] == [] for b in cap["blocks"]) and cap["entityMap"] == {}
    assert len({b["key"] for b in cap["blocks"]}) == 2 and em["1"]["data"]["captionRichText"] == {"blocks": [], "entityMap": {}}
    # A caption with no image before it stays in the body as written and is reported
    orphan = build_content([("p", "正文"), ("p", "【圖說】孤兒。攝影：丙")], {})
    assert [b["text"] for b in orphan["blocks"]] == ["正文", "【圖說】孤兒。攝影：丙"], orphan
    assert _orphan_captions(orphan) == ["1 則「【圖說】」對不到圖，照原文留在正文，請核對"], _orphan_captions(orphan)
    # Images over 2 MB are compressed first: a noise image barely compresses, forcing it to the downscaling step; a transparent PNG stays PNG; small files are untouched
    from PIL import Image
    for mode, side, want in (("RGB", 1600, ".jpg"), ("RGBA", 900, ".png")):
        raw = io.BytesIO()
        Image.frombytes(mode, (side, side), os.urandom(side * side * len(mode))).save(raw, "PNG")
        assert len(raw.getvalue()) > MAX_BYTES, (mode, len(raw.getvalue()))
        small, ext = shrink(raw.getvalue())
        assert ext == want and len(small) <= MAX_BYTES, (mode, ext, len(small))
    assert shrink(b"x" * 10) == (b"x" * 10, None)
    # It must stay close to the limit and not be compressed too small. A photo-like gradient plus noise, with the original PNG over 2 MB; after compression it must be above 1.6 MB
    side = 2400
    grad = Image.linear_gradient("L").resize((side, side)).convert("RGB")
    noise = Image.frombytes("RGB", (side, side), os.urandom(side * side * 3))
    photo = Image.blend(grad, noise, 0.12)
    raw = io.BytesIO()
    photo.save(raw, "PNG")
    small, ext = shrink(raw.getvalue())
    assert ext == ".jpg" and 1_600_000 <= len(small) <= MAX_BYTES, (len(raw.getvalue()), len(small))
    # Only what Pillow reads as JPEG, PNG, GIF or WebP is uploaded, named and typed by that format; SVG, HTML, BMP, a renamed or empty file are refused
    for fmt, want in (("JPEG", ".jpg"), ("MPO", ".jpg"), ("PNG", ".png"), ("GIF", ".gif"), ("WEBP", ".webp"), ("BMP", None)):
        raw = io.BytesIO()
        Image.new("RGB", (4, 4)).save(raw, fmt, **({"save_all": True, "append_images": [Image.new("RGB", (2, 2))]} if fmt == "MPO" else {}))
        assert (image_type(raw.getvalue()) or (None,))[0] == want, (fmt, image_type(raw.getvalue()))
    for bad in (b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>', b"<html><script>x</script></html>", b"x", b""):
        assert image_type(bad) is None, bad
    _selfcheck_resume()
    _selfcheck_parallel()
    print("ok")


def _selfcheck_parallel():
    """Parallel upload (no network; fake lookup and upload, with Barrier and Event so parallelism is proven, not timed): the result matches one at a time,
    the shared headers are used, a repeated name is never sent from two threads, a failure, a login failure or an interrupt stops what has not started,
    EINFO_UPLOAD_WORKERS=1 behaves exactly like the old one-at-a-time loop, and the login check, the zip read and the lookup are covered."""
    global _upload_photo, _find_photo
    import threading
    import time
    import types
    import cms
    import httpx
    saved, env = (_upload_photo, _find_photo), os.environ.get("EINFO_UPLOAD_WORKERS")
    site, calls, heads = {}, [], []
    lock = threading.Lock()
    H = {"Cookie": "fake"}
    plan = {}                                       # name -> exception to raise after the hook
    hooks = {}                                      # name -> function run inside the upload (waits on a Barrier or Event)

    def upload(z, media, name, desc, headers=None):
        with lock:
            calls.append(name)
            heads.append(headers)
        z.read(media)
        if name in hooks:
            hooks[name]()
        if name in plan:
            raise plan[name]
        site[name] = {"id": "N-" + name}
        return site[name], None

    def reset(workers):
        site.clear(), calls.clear(), heads.clear(), plan.clear(), hooks.clear()
        os.environ["EINFO_UPLOAD_WORKERS"] = str(workers)

    from io import BytesIO
    from PIL import Image
    png = BytesIO()
    Image.new("RGB", (2, 2)).save(png, "PNG")

    class Zip:                                      # a zip whose read must never overlap another read; it holds a real PNG, which the real upload checks
        busy = 0
        data = png.getvalue()

        def read(self, media):
            assert Zip.busy == 0, "兩條執行緒同時讀同一個 zip"
            Zip.busy += 1
            time.sleep(0.002)
            Zip.busy -= 1
            return self.data

    def late(evt, grace=0.2):                       # open `gate` a little after `evt`, so the stop flag is set before the held uploads finish
        gate = threading.Event()
        threading.Thread(target=lambda: (evt.wait(5), time.sleep(grace), gate.set()), daemon=True).start()
        return gate
    mk = lambda names, media="m": {"pairs": [{"idx": 10 + i, "name": n, "caption": "攝影：x", "media": media} for i, n in enumerate(names)],
                                   "body_media": ["m"] * len(names), "zip": Zip()}
    names = ["n%d" % i for i in range(6)]
    want = ({10 + i: ({"id": "N-n%d" % i}, "攝影：x") for i in range(6)},
            [{"name": "n%d" % i, "photo_id": "N-n%d" % i, "action": "新上傳"} for i in range(6)], [])

    def old_loop(parsed):                           # the one-at-a-time loop as it was before parallel upload: the reference for EINFO_UPLOAD_WORKERS=1
        photos, actions, uploaded = {}, [], 0
        for n, pair in enumerate(parsed["pairs"], 1):
            try:
                photo = _find_photo(None, pair["name"])
                action = "既有"
                if photo is None and pair["media"] is not None:
                    photo, _ = _upload_retry(None, parsed["zip"], pair["media"], pair["name"], pair["caption"])
                    uploaded += 1
                    action = "新上傳"
            except Exception as e:
                if not uploaded:
                    raise
                raise RuntimeError("上稿到第 %d／%d 張圖時失敗" % (n, len(parsed["pairs"])) + _resume_hint(e, uploaded)) from e
            if photo is None:
                actions.append({"name": pair["name"], "action": "留佔位（無法配對圖檔）"})
                continue
            photos[pair["idx"]] = (photo, pair["caption"])
            actions.append({"name": pair["name"], "photo_id": photo["id"], "action": action})
        return photos, actions

    def outcome(fn, parsed):
        try:
            return ("ok", fn(parsed))
        except BaseException as e:
            return (type(e).__name__, str(e))
    _upload_photo, _find_photo = upload, (lambda gql, name: site.get(name))
    try:
        for bad in ("", "0", "-2", "abc", "2.5"):
            os.environ["EINFO_UPLOAD_WORKERS"] = bad
            assert upload_workers() == 3, bad
        os.environ["EINFO_UPLOAD_WORKERS"] = "5"
        assert upload_workers() == 5
        # Three uploads are really in flight together (the Barrier would time out otherwise); the first image finishes last; the result is the same as one at a time
        reset(3)
        bar, done2 = threading.Barrier(3, timeout=5), threading.Event()
        hooks.update({"n0": lambda: (bar.wait(), done2.wait(5)), "n1": lambda: (bar.wait(), done2.wait(5)), "n2": lambda: (bar.wait(), done2.set())})
        assert resolve_photos(mk(names), None, H) == want, "並行結果的順序或內容跟逐張不一致"
        assert all(h is H for h in heads) and len(heads) == 6, heads
        reset(1)
        assert resolve_photos(mk(names), None, H) == want and calls == names
        # Repeated names: a group runs in document order inside one task, so each image sees what the one before it left behind
        for w in (1, 3):
            reset(w)
            got = resolve_photos(mk(["a", "b", "a"]), None, H)
            assert sorted(calls) == ["a", "b"] and [a["action"] for a in got[1]] == ["新上傳", "新上傳", "既有"], (w, calls, got)
            reset(w)                                # first one has no image file, a later one has: the placeholder stays, the later one uploads, the count is right
            pm = mk(["a", "b", "a"])
            pm["pairs"][0]["media"] = None
            got = resolve_photos(pm, None, H)
            assert calls == ["b", "a"] or calls == ["a", "b"], calls
            assert [a["action"] for a in got[1]] == ["留佔位（無法配對圖檔）", "新上傳", "新上傳"] and sorted(got[0]) == [11, 12], (w, got)
        # A failure: the three in flight finish, nothing else starts, the earliest failed image is reported with the count already uploaded
        reset(3)
        bar, failed_evt = threading.Barrier(3, timeout=5), threading.Event()
        gate = late(failed_evt)
        hooks.update({"n0": lambda: (bar.wait(), gate.wait(5)), "n1": lambda: (bar.wait(), gate.wait(5)), "n2": lambda: (bar.wait(), failed_evt.set())})
        plan["n2"] = RuntimeError("boom")
        r = outcome(lambda p: resolve_photos(p, None, H), mk(names))
        assert r[0] == "RuntimeError" and "第 3／6 張" in r[1] and "boom" in r[1] and "2 張圖不會重傳" in r[1], r
        assert sorted(calls) == ["n0", "n1", "n2"], calls
        # A login failure outranks an earlier ordinary failure, keeps its type, and still reports the uploads done; nothing else starts
        reset(3)
        bar, failed_evt = threading.Barrier(3, timeout=5), threading.Event()
        gate = late(failed_evt)
        hooks.update({"n0": lambda: (bar.wait(), failed_evt.set()), "n1": lambda: (bar.wait(), gate.wait(5)), "n2": lambda: (bar.wait(), failed_evt.set())})
        plan.update({"n0": RuntimeError("plain"), "n2": cms.LoginExpired(cms.LOGIN_EXPIRED)})
        r = outcome(lambda p: resolve_photos(p, None, H), mk(names))
        assert r[0] == "LoginExpired" and "第 3／6 張" in r[1] and "1 張圖不會重傳" in r[1] and "登入失效" in r[1] and "plain" not in r[1], r
        assert sorted(calls) == ["n0", "n1", "n2"] and all(h is H for h in heads), (calls, heads)
        reset(3)                                    # a login failure before anything was uploaded: the original error
        bar = threading.Barrier(3, timeout=5)
        hooks.update({n: bar.wait for n in names[:3]})
        plan.update({n: cms.LoginExpired(cms.LOGIN_EXPIRED) for n in names[:3]})
        r = outcome(lambda p: resolve_photos(p, None, H), mk(names))
        assert r == ("LoginExpired", cms.LOGIN_EXPIRED) and sorted(calls) == ["n0", "n1", "n2"], (r, calls)
        # An interrupt (KeyboardInterrupt, a timeout) stops what has not started and is raised again as it was
        reset(3)
        bar, failed_evt = threading.Barrier(3, timeout=5), threading.Event()
        gate = late(failed_evt)

        def boom():
            bar.wait()
            failed_evt.set()
            raise KeyboardInterrupt
        hooks.update({"n0": boom, "n1": lambda: (bar.wait(), gate.wait(5)), "n2": lambda: (bar.wait(), gate.wait(5))})
        assert outcome(lambda p: resolve_photos(p, None, H), mk(names))[0] == "KeyboardInterrupt"
        assert sorted(calls) == ["n0", "n1", "n2"], calls
        # EINFO_UPLOAD_WORKERS=1 matches the old loop (same result or same error, same calls): success, a failure after two uploads,
        # a dropped connection at the first image (retried once), an interrupt in the middle (raised as it was)
        for fail_at, err in ((None, None), ("n2", RuntimeError("boom")), ("n0", httpx.ReadError("cut")), ("n1", KeyboardInterrupt())):
            outs = []
            for fn in (old_loop, lambda p: resolve_photos(p, None, H)[:2]):
                reset(1)
                if err:
                    plan[fail_at] = err
                outs.append((outcome(fn, mk(names)), list(calls)))
            assert outs[0] == outs[1], (fail_at, outs)
        assert outs[0][0][0] == "KeyboardInterrupt" and outs[0][1] == ["n0", "n1"], outs[0]
        # Several threads reading one zip never overlap (the fake Zip asserts it)
        reset(3)
        assert resolve_photos(mk(names), None, H) == want
        # Login failure judgement, shared by the lookup (cms.gql_with) and the upload: HTTP 401 (even without a JSON body), or HTTP 200 whose errors
        # are access-denied; an ordinary error stays an ordinary error; the identity headers given are sent as they are and never read again
        old_post, old_auth = httpx.post, cms.auth_headers
        sent, reply, files = [], None, []

        def fake_post(url, **kw):
            sent.append(kw["headers"])
            files.append(kw.get("files"))
            def js():
                if reply[1] is None:
                    raise ValueError("no json")
                return reply[1]
            return types.SimpleNamespace(status_code=reply[0], json=js)

        def kind(fn):
            try:
                fn()
                return "ok"
            except cms.LoginExpired as e:
                assert "登入失效" in str(e), str(e)
                return "login"
            except RuntimeError:
                return "plain"
        cms.auth_headers = lambda: (_ for _ in ()).throw(AssertionError("不該重讀登入"))
        httpx.post = fake_post
        try:
            denied = {"errors": [{"message": "x", "extensions": {"code": "KS_ACCESS_DENIED"}}]}
            okbody = {"data": {"ok": 1, "createPhoto": {"id": "1"}}}
            for reply, want_kind in (((401, None), "login"), ((401, {"errors": []}), "login"), ((200, denied), "login"),
                                     ((200, {"errors": [{"message": "You do not have access to this resource"}]}), "login"),
                                     ((200, {"errors": [{"message": "名稱重複"}]}), "plain"), ((200, okbody), "ok")):
                assert kind(lambda: cms.gql_with(H)("query{x}")) == want_kind, ("gql", reply)
                assert kind(lambda: saved[0](Zip(), "m", "n", "d", headers=H)) == want_kind, ("upload", reply)
            assert sent and all(h is H or h.get("Cookie") == "fake" for h in sent), sent
            # The upload names and types the file by what Pillow reads (the media name "m" has no extension); a non-image is refused before anything is sent
            assert files[-1]["0"][0] == "m.png" and files[-1]["0"][2] == "image/png", files[-1]["0"][0::2]
            svg, n = Zip(), len(sent)
            svg.data = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
            assert kind(lambda: saved[0](svg, "m.png", "n", "d", headers=H)) == "plain" and len(sent) == n, sent
            reply = (500, None)                    # not JSON and not a login failure: the parse error is raised as it is
            for fn in (lambda: cms.gql_with(H)("query{x}"), lambda: saved[0](Zip(), "m", "n", "d", headers=H)):
                try:
                    fn()
                    raise AssertionError("該報錯沒報錯")
                except ValueError:
                    pass
        finally:
            httpx.post, cms.auth_headers = old_post, old_auth
    finally:
        _upload_photo, _find_photo = saved
        if env is None:
            os.environ.pop("EINFO_UPLOAD_WORKERS", None)
        else:
            os.environ["EINFO_UPLOAD_WORKERS"] = env


def _selfcheck_resume():
    """Upload disconnects: look up the name first and re-upload once; a failure after some uploads must say that calling again resumes; a failure before any upload gives the original error."""
    global _upload_photo, _find_photo
    import httpx
    saved = _upload_photo, _find_photo
    # This checks the resume message, so it runs one image at a time: with three at once, how many land before the failure
    # depends on timing. Parallel behaviour has its own test (_selfcheck_parallel)
    env = os.environ.get("EINFO_UPLOAD_WORKERS")
    os.environ["EINFO_UPLOAD_WORKERS"] = "1"
    calls, site = [], {}

    def upload(z, media, name, desc):
        calls.append(name)
        if name in fail and fail[name] > 0:
            fail[name] -= 1
            if name in lands:              # it actually arrived, only the response was cut
                site[name] = {"id": "S-" + name}
            raise httpx.ReadError("[Errno 10054] 遠端主機已強制關閉一個現存的連線。")
        site[name] = {"id": "N-" + name}
        return site[name], None

    _upload_photo, _find_photo = upload, (lambda gql, name: site.get(name))
    try:
        fail, lands = {"a": 1}, {"a"}
        assert _upload_retry(None, None, "m", "a", "") == ({"id": "S-a"}, None) and calls == ["a"], calls
        calls.clear()
        fail, lands = {"b": 1}, set()
        assert _upload_retry(None, None, "m", "b", "") == ({"id": "N-b"}, None) and calls == ["b", "b"], calls
        mk = lambda names: {"pairs": [{"idx": i, "name": n, "caption": "攝影：x", "media": "m"} for i, n in enumerate(names)],
                            "body_media": ["m"] * len(names), "zip": None}
        site.clear()
        fail, lands = {"z": 2}, set()      # the 3rd image fails both times: the first two are already uploaded
        try:
            resolve_photos(mk(["x", "y", "z"]), None)
            raise AssertionError("該報錯沒報錯")
        except RuntimeError as e:
            assert "第 3／3 張" in str(e) and "2 張圖不會重傳" in str(e) and "再叫一次" in str(e), str(e)
        photos, actions, _ = resolve_photos(mk(["x", "y", "z"]), None)     # call again: the first two are reused, only the 3rd is uploaded
        assert [a["action"] for a in actions] == ["既有", "既有", "新上傳"], actions
        fail, lands = {"w": 2}, set()      # fails on the first image: the original error
        try:
            resolve_photos(mk(["w"]), None)
            raise AssertionError("該報錯沒報錯")
        except httpx.ReadError:
            pass
    finally:
        _upload_photo, _find_photo = saved
        if env is None:
            os.environ.pop("EINFO_UPLOAD_WORKERS", None)
        else:
            os.environ["EINFO_UPLOAD_WORKERS"] = env


if __name__ == "__main__":
    args = [a for a in sys.argv[1:]]
    if "--version" in args:
        print(VERSION)
    elif "--list-tools" in args:                   # for the shell: changing tools or descriptions only needs a new binary, with no shell reinstall
        import cms
        _emit_json(lambda: {"version": VERSION, "tools": cms.tool_list()})
    elif "--selfcheck" in args:
        _selfcheck()
        import submit_gdoc                         # the same binary's second input: check it together, which also verifies it was bundled into the binary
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
