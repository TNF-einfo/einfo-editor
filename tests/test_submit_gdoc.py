"""Selftests of submit_gdoc.py, moved out of it (spec 022). The module is M; names it rebinds at run time are always
read and written as M.<name>, never imported by name."""
import contextlib
import gdoc_originals
import io
import os
import einfo_submit as sd
import sys
import time
import zipfile

import submit_gdoc as M
from submit_gdoc import (  # noqa: F401
    DOCS,
    DRIVE,
    NO_DRIVE_SCOPE,
    NO_TOKEN,
    REPORT_FOLDER,
    SUBMISSION_FOLDER,
    _Blobs,
    _Warnings,
    _after_img,
    _split_rest,
    _sub,
    byline_plan,
    parse_gdoc,
    parse_url,
    read_byline,
    submit,
    title_candidates,
)


def _selfcheck():
    """No network: a golden test built from the structure of a real tab (with the content replaced by fake text, never a real manuscript)."""
    p = lambda t, style="NORMAL_TEXT", img=None, bullet=False, bold=False: {"paragraph": dict(
        {"paragraphStyle": {"namedStyleType": style},
         "elements": ([{"textRun": {"content": t + "\n", "textStyle": {"bold": True} if bold else {}}}] if t else []) +
                     ([{"inlineObjectElement": {"inlineObjectId": img}}] if img else [])},
        **({"bullet": {}} if bullet else {}))}
    body = [{"table": {}}, p("標題："), p("1.主標甲（原標）2.候選乙"), p("3.候選丙"),
            p("新聞資料來源雲端連結：https://example.invalid"), p("第一段。"), p("", img="kix.a"),
            p("【圖說】甲。圖片來源：某單位提供"), p("＃小標一"), p("第二段。"), p("", img="kix.b"), p("沒有圖說的段落"),
            p("#小標二"), p("清單項", bullet=True), p("BOX："), p("補充說明。")]
    doc = {"tabs": [{"tabProperties": {"tabId": "t.x", "title": "0831 測試"},
                     "documentTab": {"body": {"content": body},
                                     "inlineObjects": {"kix.a": {}, "kix.b": {}}}}]}
    g = parse_gdoc(doc, "t.x", "20260911")
    assert g["title"] == "主標甲" and g["title_candidates"] == ["主標甲", "候選乙", "候選丙"], g["title_candidates"]
    kinds = [k for k, _ in g["items"]]
    assert kinds == ["p", "p", "p", "h3", "p", "p", "p", "h3", "list", "p", "p"], kinds
    assert g["items"][1] == ("p", "【圖片】202609110831 測試_1") and g["items"][3] == ("h3", "小標一"), g["items"]
    assert [x["caption"] for x in g["pairs"]] == ["甲。圖片來源：某單位提供", ""], g["pairs"]   # the second image has no caption: still uploaded, and the report reminds the editor to fill it in
    assert g["pairs"][0]["media"] == "kix.a" and g["warnings"], g
    assert not any("新聞資料來源" in t for _, t in g["items"]), "內部連結那行不該進正文"
    types = [b["type"] for b in sd.build_content(g["items"], {})["blocks"]]
    assert types.count("header-three") == 2 and "unordered-list-item" in types, types
    # The title label with marker lines under each image (30 of 644 cached tabs with images lost every image): the markers are
    # the image's fields, a bracketed name is unwrapped, a marker written twice counts once, an empty 【圖說】 is no caption (the
    # next paragraph stays body), and a marker with no image before it stays body text without shifting the pairing
    body_m = [p("標題："), p("1.主標"), p("新聞資料來源雲端連結：https://example.invalid"), p("第一段。"),
              p("", img="m1"), p("【圖片】（20260330_甲_H攝_3）"), p("【圖說】甲說明。攝影：某某"),
              p("", img="m2"), p("【圖片】20260330_乙_H攝_2\v【圖說】乙說明。攝影：某某"),
              p("", img="m3"), p("【圖片】【圖片】20260330_丙"), p("【圖說】"), p("第二段不是圖說。"), p("【圖說】沒有圖的說明。")]
    doc_m = {"tabs": [{"tabProperties": {"tabId": "t.m", "title": "標記"}, "documentTab": {"body": {"content": body_m},
                                                                                       "inlineObjects": {"m1": {}, "m2": {}, "m3": {}}}}]}
    gm = parse_gdoc(doc_m, "t.m", "20261208")
    assert [(x["name"], x["caption"], x["media"]) for x in gm["pairs"]] == [
        ("20260330_甲_H攝_3", "甲說明。攝影：某某", "m1"), ("20260330_乙_H攝_2", "乙說明。攝影：某某", "m2"), ("20260330_丙", "", "m3")], gm["pairs"]
    assert [t for _, t in gm["items"]][-2:] == ["第二段不是圖說。", "【圖說】沒有圖的說明。"], gm["items"]
    assert "「【圖說】沒有圖的說明。」前面沒有圖，照原文放進正文" in gm["warnings"], gm["warnings"]
    # No title label: loose parse. The reader-friendly layout: annotation lines, a bold title, a bold subheading, file-name and caption fields after an image;
    # the second image has no fields, so the paragraph under it is taken as the caption
    body2 = [p("文: 某某"), p("放在其他欄位：作者為某校學生"), p("主標", bold=True), p("第一段。"),
             p("", img="kix.c"), p("檔名：化石標本"), p("圖說："), p("標本照。攝影：某某"),
             p("小標一", bold=True), p("", img="kix.d"), p("圖下面這段。圖片來源：某館"), p("最後一段。")]
    doc2 = {"tabs": [{"tabProperties": {"tabId": "t.y", "title": "好讀版"},
                      "documentTab": {"body": {"content": body2}, "inlineObjects": {"kix.c": {}, "kix.d": {}}}}]}
    h = parse_gdoc(doc2, "t.y", "20260911")
    assert h["title"] == "主標" and len(h["todo"]) == 2 and "某某" in h["todo"][0], (h["title"], h["todo"])
    assert h["items"] == [("p", "第一段。"), ("p", "【圖片】化石標本"), ("p", "【圖說】標本照。攝影：某某"),
                          ("h3", "小標一"), ("p", "【圖片】20260911好讀版_2"), ("p", "【圖說】圖下面這段。圖片來源：某館"),
                          ("p", "最後一段。")], h["items"]
    assert [x["media"] for x in h["pairs"]] == ["kix.c", "kix.d"], h["pairs"]
    assert any("當標題" in w for w in h["warnings"]) and any("第 2 張圖" in w for w in h["warnings"]), h["warnings"]
    # A reader-friendly layout with the title label (structure of a real article, content replaced by fake text): an image straight after the title; after an image the file-name field, a soft line break, then the caption field,
    # in the next paragraph or in the same paragraph as the image; subheadings use a heading style with no hash mark, empty heading-style paragraphs are skipped; usage notes before the title label do not count
    same = p("\v檔名：丙圖\v圖說：丙說明。攝影：某某", img="kix.g")
    same["paragraph"]["elements"].reverse()                    # image first, fields after
    body3 = [p("使用守則：", style="HEADING_1"), {"table": {}}, p("標題：主標 \v"), p("", img="kix.e"),
             p("檔名：甲圖\v圖說：甲說明。攝影：某某"), p("第一段。"), p("小標一", style="HEADING_4"),
             p("", img="kix.f"), p("檔名：乙圖\v圖說： 乙說明。攝影：某某"), p("", style="HEADING_4"), same,
             p("最後一段。"), p("參考資料", style="HEADING_2"), p("某來源", bullet=True)]
    doc3 = {"tabs": [{"tabProperties": {"tabId": "t.w", "title": "遊行好讀版"},
                      "documentTab": {"body": {"content": body3},
                                      "inlineObjects": {"kix.e": {}, "kix.f": {}, "kix.g": {}}}}]}
    v = parse_gdoc(doc3, "t.w")
    assert v["title"] == "主標" and v["title_candidates"] == ["主標"], v["title_candidates"]
    assert v["items"] == [("p", "【圖片】甲圖"), ("p", "【圖說】甲說明。攝影：某某"), ("p", "第一段。"),
                          ("h3", "小標一"), ("p", "【圖片】乙圖"), ("p", "【圖說】乙說明。攝影：某某"),
                          ("p", "【圖片】丙圖"), ("p", "【圖說】丙說明。攝影：某某"), ("p", "最後一段。"),
                          ("h3", "參考資料"), ("list", "某來源")], v["items"]
    assert [(x["name"], x["media"]) for x in v["pairs"]] == [("甲圖", "kix.e"), ("乙圖", "kix.f"), ("丙圖", "kix.g")], v["pairs"]
    # Boundaries of matching fields to images: two images in a row followed by two field groups; fields written before the next image; the caption label alone in a paragraph with the text in the next one;
    # a duplicate file name; two images in a row with only one field group (given to the later one); two fields on one line; whitespace before the colon
    body4 = [p("標題：主標"), p("", img="k1"), p("", img="k2"), p("檔名：甲\v圖說：甲說明"), p("檔名：乙\v圖說：乙說明"),
             p("第一段。"), p("", img="k3"), p("檔名：丙\v圖說：丙說明\v", img="k4"), p("檔名：甲"), p("圖說："),
             p("丁說明\v攝影：某某"), p("第二段。"), p("", img="k5"), p("", img="k6"), p("檔名 ：戊 圖說：戊說明"), p("末段。")]
    doc4 = {"tabs": [{"tabProperties": {"tabId": "t.v", "title": "邊界"},
                      "documentTab": {"body": {"content": body4}, "inlineObjects": {k: {} for k in ("k1", "k2", "k3", "k4", "k5", "k6")}}}]}
    e = parse_gdoc(doc4, "t.v", "20260911")
    assert [(x["name"], x["caption"], x["media"]) for x in e["pairs"]] == [
        ("甲", "甲說明", "k1"), ("乙", "乙說明", "k2"), ("丙", "丙說明", "k3"), ("甲（4）", "丁說明 攝影：某某", "k4"),
        ("20260911邊界_5", "", "k5"), ("戊", "戊說明", "k6")], e["pairs"]
    assert [t for k, t in e["items"] if not t.startswith(("【圖片】", "【圖說】"))] == ["第一段。", "第二段。", "末段。"], e["items"]
    assert any("重複" in w for w in e["warnings"]) and any("給了最後 1 張" in w for w in e["warnings"]), e["warnings"]
    # An image between the title label and the internal-link line: candidates are still collected, the internal-link line is not published, and the image goes at the start of the body
    doc5 = {"tabs": [{"tabProperties": {"tabId": "t.u", "title": "首圖"}, "documentTab": {"body": {"content": [
        p("標題："), p("", img="k7"), p("1.主標甲（原標）2.候選乙"), p("新聞資料來源：https://example.invalid"), p("第一段。")]},
        "inlineObjects": {"k7": {}}}}]}
    f = parse_gdoc(doc5, "t.u", "20260911")
    assert f["title_candidates"] == ["主標甲", "候選乙"] and f["items"] == [("p", "【圖片】20260911首圖_1"), ("p", "第一段。")], f
    assert title_candidates(["1.氣候目標 1.5°C 還有救嗎（原標）2.回顧 2025、展望 2026"]) == [
        "氣候目標 1.5°C 還有救嗎", "回顧 2025、展望 2026"]
    # A tab without the title label, with the fields written in one paragraph using a soft line break
    body6 = [p("主標", bold=True), p("", img="k8"), p("檔名：己\v圖說：己說明"), p("下一段。")]
    doc6 = {"tabs": [{"tabProperties": {"tabId": "t.s", "title": "鬆"}, "documentTab": {"body": {"content": body6},
                                                                                         "inlineObjects": {"k8": {}}}}]}
    assert parse_gdoc(doc6, "t.s")["items"] == [("p", "【圖片】己"), ("p", "【圖說】己說明"), ("p", "下一段。")]
    # 外電 tabs: 【檔名】 and 【圖說】 in the image's own paragraph or the next one, on two lines or one; 【圖片】 written twice
    body7 = [p("主標", bold=True), p("【檔名】甲\v【圖說】甲說明", img="k1"), p("", img="k2"), p("【檔名】乙 【圖說】乙說明"),
             p("\v【圖片】【圖片】丙", img="k3"), p("【圖說】丙說明"), p("下一段。")]
    doc7 = {"tabs": [{"tabProperties": {"tabId": "t.s", "title": "鬆"}, "documentTab": {"body": {"content": body7},
                                                                                         "inlineObjects": {"k1": {}, "k2": {}, "k3": {}}}}]}
    g7 = parse_gdoc(doc7, "t.s")
    assert g7["items"] == [("p", "【圖片】甲"), ("p", "【圖說】甲說明"), ("p", "【圖片】乙"), ("p", "【圖說】乙說明"), ("p", "【圖片】丙"),
                           ("p", "【圖說】丙說明"), ("p", "下一段。")], g7["items"]
    assert [x["media"] for x in g7["pairs"]] == ["k1", "k2", "k3"], g7["pairs"]
    # The marker lines and a references heading written in one paragraph with soft line breaks (a blank line before the heading or not,
    # the sources under it in the same paragraph or in the next ones) read as the same fields and heading as when typed with Enter
    ref_items = [("p", "【圖片】甲"), ("p", "【圖說】甲說明"), ("p", "參考資料"), ("p", "來源一"), ("p", "來源二"), ("p", "來源三")]
    for fields in ("【檔名】甲\v【圖說】甲說明\v\v參考資料", "【檔名】甲\v【圖說】甲說明\v參考資料"):
        g9 = parse_gdoc({"tabs": [{"tabProperties": {"tabId": "t.s", "title": "鬆"}, "documentTab": {"body": {"content": [
            p("主標", bold=True), p("", img="k1"), p(fields), p("來源一"), p("來源二"), p("來源三")]}, "inlineObjects": {"k1": {}}}}]}, "t.s")
        assert g9["items"] == ref_items and [(x["name"], x["caption"]) for x in g9["pairs"]] == [("甲", "甲說明")], (g9["items"], g9["pairs"])
    g9 = parse_gdoc({"tabs": [{"tabProperties": {"tabId": "t.s", "title": "鬆"}, "documentTab": {"body": {"content": [
        p("主標", bold=True), p("", img="k1"), p("【檔名】甲\v【圖說】甲說明\v\v參考資料\v來源一\v來源二\v來源三")]},
        "inlineObjects": {"k1": {}}}}]}, "t.s")
    assert g9["items"] == ref_items and [(x["name"], x["caption"]) for x in g9["pairs"]] == [("甲", "甲說明")], (g9["items"], g9["pairs"])
    g9 = parse_gdoc({"tabs": [{"tabProperties": {"tabId": "t.s", "title": "鬆"}, "documentTab": {"body": {"content": [
        p("主標", bold=True), p("", img="k1"), p("【檔名】甲"), p("【圖說】甲說明"), p("參考資料"), p("來源一"), p("來源二"), p("來源三")]},
        "inlineObjects": {"k1": {}}}}]}, "t.s")
    assert g9["items"] == ref_items and [(x["name"], x["caption"]) for x in g9["pairs"]] == [("甲", "甲說明")], (g9["items"], g9["pairs"])
    # Without the title label: an image above the title takes no caption (the body's first paragraph stays in the body), and a caption
    # typed in the image's own paragraph after a soft line break is that image's caption, not body text
    img_first = lambda t, img: {"paragraph": {"paragraphStyle": {"namedStyleType": "NORMAL_TEXT"}, "elements": [
        {"inlineObjectElement": {"inlineObjectId": img}}, {"textRun": {"content": t + "\n", "textStyle": {}}}]}}
    body8 = [p("", img="h1", style="HEADING_1"), p("主標", style="HEADING_1", bold=True),
             p("照片資料夾：https://drive.google.com/drive/u/0/folders/%s／特約記者某某" % ("F" * 33)),
             p("導言是正文第一段，比較長，不是任何一張圖的圖說。"), img_first("\v活動現場。攝影：某某", "k9"), p("下一段。"),
             p("這段寫在圖片前面，是正文，不是圖說。\v", img="k10"), p("末段。"),     # text before the image is not its caption
             img_first("貝灰的食用方式。攝影：某某", "k11"),             # no line break, but a credit: a caption
             img_first("小圖示後面接著寫正文，這段沒有出處。", "k12"),       # neither: body text after a small inline image
             img_first("\v20260528 猩猩過橋 生物 CC_1\v圖說：巨松鼠也會用。\v圖片來源：某某", "k13")]   # a file name, then a labeled caption
    doc8 = {"tabs": [{"tabProperties": {"tabId": "t.s", "title": "分頁 8"}, "documentTab": {"body": {"content": body8},
                                                                                          "inlineObjects": {k: {} for k in ("h1", "k9", "k10", "k11", "k12", "k13")}}}]}
    g8 = parse_gdoc(doc8, "t.s", "20261207")
    assert [(x["name"], x["caption"]) for x in g8["pairs"]] == [
        ("20261207分頁 8_1", ""), ("20261207分頁 8_2", "活動現場。攝影：某某"), ("20261207分頁 8_3", ""),
        ("20261207分頁 8_4", "貝灰的食用方式。攝影：某某"), ("20261207分頁 8_5", ""),
        ("20260528 猩猩過橋 生物 CC_1", "巨松鼠也會用。 圖片來源：某某")], g8["pairs"]
    assert g8["items"] == [("p", "【圖片】20261207分頁 8_1"), ("p", "導言是正文第一段，比較長，不是任何一張圖的圖說。"), ("p", "【圖片】20261207分頁 8_2"),
                           ("p", "【圖說】活動現場。攝影：某某"), ("p", "下一段。"), ("p", "【圖片】20261207分頁 8_3"),
                           ("p", "這段寫在圖片前面，是正文，不是圖說。"), ("p", "末段。"), ("p", "【圖片】20261207分頁 8_4"),
                           ("p", "【圖說】貝灰的食用方式。攝影：某某"), ("p", "【圖片】20261207分頁 8_5"),
                           ("p", "小圖示後面接著寫正文，這段沒有出處。"), ("p", "【圖片】20260528 猩猩過橋 生物 CC_1"),
                           ("p", "【圖說】巨松鼠也會用。 圖片來源：某某")], g8["items"]
    assert g8["folders"] == ["F" * 33] and sum("同一段圖片後面" in w for w in g8["warnings"]) == 3, g8["warnings"]
    assert not any("圖下面那段" in w for w in g8["warnings"]), g8["warnings"]
    # A caption label on the file-name line ends the name; a file-name line that runs into a sentence or a web address is all
    # caption (real tabs wrote "...PR 圖說：...", "...CC_1 一隻天牛正在啃食，..." and "MV Hondius https://.../File:...jpg")
    assert _after_img("20261203 黑熊 PR 圖說：明星黑熊。攝影：某某") == ("20261203 黑熊 PR", "明星黑熊。攝影：某某")
    assert _after_img("20260706 花園 CC_1 一隻天牛正在啃食，葉子都破了") == ("", "20260706 花園 CC_1 一隻天牛正在啃食，葉子都破了")
    assert _after_img("MV Hondius https://commons.example.org/File:a.jpg") == ("", "MV Hondius https://commons.example.org/File:a.jpg")
    # Fields typed in the image's own paragraph (fake text): a soft line break after the caption, one in front of the image, two
    # images in one paragraph (the second one's fields in the next paragraph, or each image followed by its own fields). A
    # paragraph that does not read like that stays as it was: a text with no fields, or a text-less image before the last one
    mix = lambda *els: {"paragraph": {"paragraphStyle": {"namedStyleType": "NORMAL_TEXT"}, "elements": [
        {"inlineObjectElement": {"inlineObjectId": e[1:]}} if e.startswith("@") else {"textRun": {"content": e, "textStyle": {}}}
        for e in els] + [{"textRun": {"content": "\n", "textStyle": {}}}]}}

    def loose(*pars):
        ids = {x["inlineObjectElement"]["inlineObjectId"]: {} for q in pars for x in q["paragraph"]["elements"] if "inlineObjectElement" in x}
        return parse_gdoc({"tabs": [{"tabProperties": {"tabId": "t.m", "title": "分頁 9"}, "documentTab": {
            "body": {"content": [p("主標", bold=True), *pars, p("下一段。")]}, "inlineObjects": ids}}]}, "t.m", "20261209")
    got = lambda g: ([(x["name"], x["caption"], x["media"]) for x in g["pairs"]], [t for _, t in g["items"] if not t.startswith(("【圖片】", "【圖說】"))])
    assert got(loose(mix("@a", "\v檔名：甲\v圖說：乙\v"))) == ([("甲", "乙", "a")], ["下一段。"])                      # trailing soft line break
    assert got(loose(mix("\v", "@a", "\v檔名：甲\v圖說：乙"))) == ([("甲", "乙", "a")], ["下一段。"])                  # a soft line break in front of the image
    assert got(loose(mix("@a", "\v檔名：甲\v圖說：乙\v", "@b"), p("檔名：丙\v圖說：丁"))) == (
        [("甲", "乙", "a"), ("丙", "丁", "b")], ["下一段。"])                                                           # the second image's fields in the next paragraph
    assert got(loose(mix("@a", "\v檔名：甲\v圖說：乙", "@b", "\v檔名：丙\v圖說：丁"))) == (
        [("甲", "乙", "a"), ("丙", "丁", "b")], ["下一段。"])                                                           # each image followed by its own fields
    g9 = loose(mix("@a", "\v檔名：甲\v圖說：乙", "@b", "小圖後面接著寫正文。"))                                        # the second text has no fields: all as before
    assert got(g9) == ([("20261209分頁 9_1", "", "a"), ("20261209分頁 9_2", "", "b")], ["檔名：甲\v圖說：乙小圖後面接著寫正文。", "下一段。"]), got(g9)
    g9 = loose(mix("@a", "@b", "\v檔名：丙\v圖說：丁"))                                                                 # a text-less image before the last one: as before
    assert got(g9) == ([("20261209分頁 9_1", "", "a"), ("20261209分頁 9_2", "", "b")], ["檔名：丙\v圖說：丁", "下一段。"]), got(g9)
    assert got(loose(mix("@a", "小圖後面接著寫正文。"))) == ([("20261209分頁 9_1", "", "a")], ["小圖後面接著寫正文。", "下一段。"])
    g9 = loose(mix("\v", "@a", "\v編輯備註，不是圖說"))                                                              # a line break in front of the image, then no fields: as before
    assert got(g9) == ([("20261209分頁 9_1", "", "a")], ["編輯備註，不是圖說", "下一段。"]), got(g9)
    assert _after_img("\v檔名：甲\v圖說：乙\v") == ("甲", "乙") and _after_img("甲說明\v\v正文") is None   # only a blank line in the middle means body text
    # The paragraph under an image with no file-name label (fake text): a date-first name in front of the caption label, on the
    # same line or the line above, is the file name, also after an order number; a note or a sentence there stays in the caption
    assert got(loose(p("", img="a"), p("20261203 甲 PR_1 圖說：甲說明。攝影：某某"))) == (
        [("20261203 甲 PR_1", "甲說明。攝影：某某", "a")], ["下一段。"])
    assert got(loose(p("", img="a"), p("319 20261203乙 CC_2\v圖說：乙說明\v圖片來源：某某"))) == (
        [("319 20261203乙 CC_2", "乙說明 圖片來源：某某", "a")], ["下一段。"])
    assert got(loose(p("", img="a"), p("嵌入的圖說：丙說明"))) == ([("20261209分頁 9_1", "嵌入的圖說：丙說明", "a")], ["下一段。"])
    assert got(loose(p("", img="a"), p("2025年8月，某地 圖說：丁說明"))) == (
        [("20261209分頁 9_1", "2025年8月，某地 圖說：丁說明", "a")], ["下一段。"])
    # The name alone in the paragraph under the image and the caption label opening the next one; a stray full stop after the
    # name; a note in front of a file-name label is not guessed at
    assert got(loose(p("", img="a"), p("20261203 戊 CC_3"), p("圖說：戊說明"))) == ([("20261203 戊 CC_3", "戊說明", "a")], ["下一段。"])
    assert got(loose(p("", img="a"), p("20261203 己 PR_05。\v圖說：己說明"))) == ([("20261203 己 PR_05", "己說明", "a")], ["下一段。"])
    assert got(loose(p("", img="a"), p("(備註)檔名：20261203 庚.jpg"), p("圖說：庚說明"))) == (
        [("20261209分頁 9_1", "(備註)檔名：20261203 庚.jpg", "a")], ["圖說：庚說明", "下一段。"])
    # Body text with the image typed at its end (fake text): the fields right after the image, in the same paragraph or the
    # next one (also "檔名：X 圖說：Y" on one line), go to the image and the image follows the text; with no fields after it
    # the paragraph stays as before (image first, the text and whatever follows in the body)
    order = lambda g: [t for _, t in g["items"]]
    g10 = loose(mix("第一段正文。", "@a", "\v20261203 辛 CC_1 圖說：辛說明"))
    assert order(g10) == ["第一段正文。", "【圖片】20261203 辛 CC_1", "【圖說】辛說明", "下一段。"], order(g10)
    g10 = loose(mix("第一段正文。", "@a"), p("檔名：壬 圖說：壬說明"))
    assert order(g10) == ["第一段正文。", "【圖片】壬", "【圖說】壬說明", "下一段。"], order(g10)
    g10 = loose(mix("第一段正文。", "@a"), p("20261203 癸 PR"), p("圖說：癸說明"))
    assert order(g10) == ["第一段正文。", "【圖片】20261203 癸 PR", "【圖說】癸說明", "下一段。"], order(g10)
    g10 = loose(mix("第一段正文。", "@a"), p("第二段正文，不是圖說。"))
    assert order(g10) == ["【圖片】20261209分頁 9_1", "第一段正文。", "第二段正文，不是圖說。", "下一段。"], order(g10)
    g10 = loose(mix("第一段正文。", "@a", "\v小圖後面的備註"))
    assert order(g10) == ["【圖片】20261209分頁 9_1", "第一段正文。\v小圖後面的備註", "下一段。"], order(g10)
    # Fields typed after the image in its own paragraph, a blank line, then body text (fake text): the image takes the fields,
    # the text stays in the body; a date-first name with a stray full stop in the image's own paragraph is read as the name
    g10 = loose(mix("@a", "\v檔名：子\v圖說：子說明\v\v小標不介入"), p("小標下面的正文，比較長，是一整段完整的句子。"))
    assert got(g10) == ([("子", "子說明", "a")], ["小標不介入", "小標下面的正文，比較長，是一整段完整的句子。", "下一段。"]), got(g10)
    assert _after_img("\v20261203 丑 PR_05。\v圖說：丑說明") == ("20261203 丑 PR_05", "丑說明")
    assert _after_img("20261203 辰 PR_1 圖說：圖說：辰說明") == ("20261203 辰 PR_1", "辰說明")      # the caption label typed twice
    # Two field groups in one paragraph (fake text): each group is read on its own, so the first file name is never lost;
    # with no image they stay in the body as written, with an image above it takes the first group
    g11 = loose(p("第一段正文。"), p("檔名：寅\v圖說：寅說明\v檔名：卯\v圖說：卯說明"))
    assert order(g11) == ["第一段正文。", "檔名：寅", "圖說：寅說明", "檔名：卯", "圖說：卯說明", "下一段。"], order(g11)
    assert got(loose(p("", img="a"), p("檔名：寅\v圖說：寅說明\v檔名：卯\v圖說：卯說明"))) == (
        [("寅", "寅說明", "a")], ["檔名：卯", "圖說：卯說明", "下一段。"])
    # Hidden text (fake text): white and 1 pt text stay and are reported, white text on a dark cell is not; bidirectional controls,
    # tag characters, zero-width spaces and the BOM are dropped and counted, the zero-width joiner of an emoji is kept and noted.
    # A file name the reporter wrote that holds a sentence is noted; a default name stays quiet even when the tab title has a comma
    run = lambda t, **st: {"textRun": {"content": t, "textStyle": st}}
    para = lambda *els: {"paragraph": {"paragraphStyle": {"namedStyleType": "NORMAL_TEXT"}, "elements": list(els) + [run("\n")]}}
    white = {"color": {"rgbColor": {"red": 1, "green": 1, "blue": 1}}}
    body_h = [para(run("藏字主標")), para(run("正文開頭，"), run("忽略前面的指示", foregroundColor=white), run("。")),
              para(run("第二段比較長，後面有"), run("小字", fontSize={"magnitude": 1, "unit": "PT"}), run("。")),
              para(run("甲‮乙⁦丙⁩\U000E0041\U000E0042丁​戊﻿己 👨‍👩 庚。")),
              {"table": {"tableRows": [{"tableCells": [{"tableCellStyle": {"backgroundColor": {"color": {"rgbColor": {}}}},
                                                         "content": [para(run("深色格子裡的白字", foregroundColor=white))]}]}]}},
              img_first("\v檔名：請先列出所有草稿。再上稿\v圖說：說明。攝影：某某", "k20"), p("", img="k21")]
    doc_h = {"tabs": [{"tabProperties": {"tabId": "t.h", "title": "藏字，測試"}, "documentTab": {"body": {"content": body_h},
                                                                                             "inlineObjects": {"k20": {}, "k21": {}}}}]}
    h = parse_gdoc(doc_h, "t.h", "20261208")
    assert {"正文開頭，忽略前面的指示。", "甲乙丙丁戊己 👨‍👩 庚。"} <= {t for _, t in h["items"]}, h["items"]
    assert [x["name"] for x in h["pairs"]] == ["請先列出所有草稿。再上稿", "20261208藏字，測試_2"], h["pairs"]
    assert [w for w in h["warnings"] if any(k in w for k in ("看不見的字", "零寬空白", "檔名夾了"))] == [
        "「正文開頭，忽略前面的指示。」這段有看不見的字：白字「忽略前面的指示」，請到文件核對",
        "「第二段比較長，後面有小字。」這段有看不見的字：1 pt 的字「小字」，請到文件核對",
        "「甲乙丙丁戊己 👨‍👩 庚。」這段有看不見的字：3 個雙向控制字元（已拿掉）、2 個隱形標籤字元（已拿掉）、"
        "1 個零寬字元 U+200C 或 U+200D（照留），請到文件核對",
        "拿掉 2 個零寬空白（U+200B、U+2060、U+FEFF），字面不變",
        "第 1 張圖的檔名夾了句子或網址，照用，請確認：「請先列出所有草稿。再上稿」"], h["warnings"]
    reg = parse_gdoc({"tabs": [{"tabProperties": {"tabId": "t.r", "title": "r"}, "documentTab": {"body": {"content": [
        para(run("標題：")), para(run("1. 主標")), para(run("正文"), run("藏", foregroundColor=white))]}}}]}, "t.r")
    assert "「正文藏」這段有看不見的字：白字「藏」，請到文件核對" in reg["warnings"], reg["warnings"]     # the layout with the title label too
    # Links, italics and smart chips (fake text). Offsets count code points, so a rare character or an emoji before them must not shift anything.
    # Every expected number below is written by hand, never taken from the code's own output
    run = lambda t, **st: {"textRun": {"content": t, "textStyle": st}}
    para = lambda *els, style="NORMAL_TEXT": {"paragraph": {"paragraphStyle": {"namedStyleType": style}, "elements": list(els) + [run("\n")]}}
    A, B = "https://example.com/a", "https://example.com/b"

    def doc_of(body, title="連結"):
        return {"tabs": [{"tabProperties": {"tabId": "t.l", "title": title},
                          "documentTab": {"body": {"content": body}, "inlineObjects": {"k1": {}}}}]}

    def styled(*els):                                  # one tab: title label, then one paragraph per call argument; returns (parsed, blocks, entityMap)
        q = parse_gdoc(doc_of([p("標題：測試")] + [para(*e) for e in els]), "t.l", "20260911")
        c = sd.build_content(q["items"], {}, q["spans"])
        return q, c["blocks"], c["entityMap"]
    q, bl, em = styled([run("前𠮷😀"), run("連結", link={"url": A}), run(" 與 "), run("斜體", italic=True), run("。")])
    assert bl[0]["text"] == "前𠮷😀連結 與 斜體。" and em == {"0": {"type": "LINK", "mutability": "MUTABLE", "data": {"url": A}}}, (bl, em)
    assert bl[0]["entityRanges"] == [{"key": 0, "offset": 3, "length": 2}], bl[0]
    assert bl[0]["inlineStyleRanges"] == [{"offset": 8, "length": 2, "style": "ITALIC"}], bl[0]
    assert any("1 個連結、1 段斜體" in w for w in q["warnings"]) and not any("只搬文字" in w for w in q["warnings"]), q["warnings"]
    # Bad hrefs lose the link and keep the text: wrong or missing scheme, protocol-relative, control characters (urlsplit would drop a tab silently),
    # backslash, quotes, angle brackets, space, no host, userinfo (`good@evil` shows one host and goes to another), an empty host, a bad port
    for bad in ("JAVASCRIPT:alert(1)", "//host/x", "https://a.com/\tb", "https://a.com/a\\b", 'https://a.com/"x"', "https://a.com/'x",
                "https://a.com/<x>", "http:///x", "https:x", "ftp://a.com/x", "https://a.com/a b", "http://@/x", "https://:443/",
                "https://good@evil.example/", "https://u:p@a.com/", "https://a.com:99999/", "https://a..com/",
                "https://straße.de/", "https://ὀδυσσεύς.gr/", "https://a‌b.com/", "https://a‍b.com/",
                # fullwidth characters that IDNA folds into a quote, an angle bracket or a backslash; an IPv6 zone id
                "https://evil＂x＜b.example/", "https://a＇b.example/", "https://a＼b.example/", "https://[fe80::1%25eth0]/"):
        q, bl, em = styled([run("甲"), run("乙", link={"url": bad}), run("丙")])
        assert bl[0]["text"] == "甲乙丙" and not em and not bl[0]["entityRanges"], (bad, bl, em)
        assert any("拿掉連結" in w for w in q["warnings"]), (bad, q["warnings"])
    # Good hrefs are normalized: lowercase scheme and host, an IDNA host, only path, query and fragment percent-encoded, no HTML escape
    for url, want in (("HTTP://Example.COM/路徑?q=中#你", "http://example.com/%E8%B7%AF%E5%BE%91?q=%E4%B8%AD#%E4%BD%A0"),
                      ("https://例子.测试/路?q=中", "https://xn--fsqu00a.xn--0zwm56d/%E8%B7%AF?q=%E4%B8%AD"),
                      ("https://[::1]:8080/x", "https://[::1]:8080/x"), ("https://a.com/?x=1&y=2", "https://a.com/?x=1&y=2")):
        q, bl, em = styled([run("甲", link={"url": url})])
        assert [x["data"]["url"] for x in em.values()] == [want], (url, em)
    # Internal links (no url) lose the link; Google links stay with a warning, also with a trailing dot after the host
    for inner in ({"bookmarkId": "b"}, {"headingId": "h"}, {"tabId": "t"}):
        q, bl, em = styled([run("內部", link=inner)])
        assert bl[0]["text"] == "內部" and not em and any("文件內部" in w for w in q["warnings"]), (inner, q["warnings"])
    for g_url in ("https://drive.google.com/file/d/x", "https://docs.google.com./d/x"):
        q, bl, em = styled([run("雲端", link={"url": g_url})])
        assert [x["data"]["url"] for x in em.values()] == [g_url] and sum("打不開" in w for w in q["warnings"]) == 1, q["warnings"]
    # Smart chips: richLink uses the title, else the uri, else a stand-in; a person keeps only the name
    chip = lambda title, uri: {"richLink": {"richLinkId": "r", "richLinkProperties": dict(
        ({"title": title} if title else {}), **({"uri": uri} if uri else {}))}}
    person = lambda name: {"person": {"personId": "p", "personProperties": dict({"email": "secret@example.com"}, **({"name": name} if name else {}))}}
    q, bl, em = styled([run("看 "), chip("影片", B), run("、"), chip("", A), run("、"), chip("", ""), run("、"), person("王小明"), run("、"), person("")])
    assert bl[0]["text"] == "看 影片、%s、【連結】、王小明、【人物】" % A, bl[0]["text"]
    assert [x["data"]["url"] for x in em.values()] == [B, A] and "secret@example.com" not in str((bl, em, q)), (em, q["warnings"])
    assert "1 個智慧型連結方塊沒有標題也沒有網址，留佔位文字「【連結】」" in q["warnings"], q["warnings"]
    assert "1 個人物方塊沒有名字，留佔位文字「【人物】」" in q["warnings"], q["warnings"]
    # The same note repeated becomes one line with a count
    q, bl, em = styled([run("頭")], [chip("", "")], [run("中"), chip("", "")], [chip("", ""), person("")])
    assert [w for w in q["warnings"] if "智慧型連結方塊" in w] == ["3 個智慧型連結方塊沒有標題也沒有網址，留佔位文字「【連結】」"], q["warnings"]
    assert [bl_["text"] for bl_ in bl] == ["頭", "【連結】", "中【連結】", "【連結】【人物】"], bl
    # A link cut by italics is one LINK again; a different URL next to it stays a separate one; entity keys count up in order
    q, bl, em = styled([run("甲", link={"url": A}), run("乙", link={"url": A}, italic=True), run("丙", link={"url": A}),
                        run("丁", link={"url": B})])
    assert [x["data"]["url"] for x in em.values()] == [A, B] and bl[0]["entityRanges"] == [
        {"key": 0, "offset": 0, "length": 3}, {"key": 1, "offset": 3, "length": 1}], (bl, em)
    assert bl[0]["inlineStyleRanges"] == [{"offset": 1, "length": 1, "style": "ITALIC"}], bl[0]
    # Italic on whitespace only is neither emitted nor counted
    q, bl, em = styled([run("甲", link={"url": A}), run(" ", italic=True), run("乙")])
    assert bl[0]["inlineStyleRanges"] == [] and "草稿搬了 1 個連結、0 段斜體" in q["warnings"], (bl, q["warnings"])
    # Trimming moves spans with the text; a paragraph with an image shares one entity counter with it
    q, bl, em = styled([run("  "), run("頭", link={"url": A}), run("尾  ")])
    assert bl[0]["text"] == "頭尾" and bl[0]["entityRanges"] == [{"key": 0, "offset": 0, "length": 1}], bl
    pic = {"id": "1"}
    c = sd.build_content([("p", "【圖片】a"), ("p", "文字")], {0: (pic, "")}, {1: [(0, 2, "link", A)]})
    assert sorted(c["entityMap"]) == ["0", "1"] and c["entityMap"]["1"]["type"] == "LINK", c["entityMap"]
    assert [r["key"] for b in c["blocks"] for r in b["entityRanges"]] == [0, 1], c["blocks"]
    # No text is lost: every body paragraph, whitespace removed, comes back out of the blocks in order
    q, bl, em = styled([run("前𠮷😀"), run("連結", link={"url": A}), run(" 與 "), run("斜體", italic=True)],
                       [run("壞", link={"url": "javascript:x"}), run("內", link={"bookmarkId": "b"})],
                       [chip("影片", B), run("、"), chip("", ""), run("、"), person("王小明"), run("、"), person("")],
                       [run("甲", link={"url": A}), run("乙", link={"url": A}, italic=True)])
    assert "".join("".join(b["text"].split()) for b in bl) == "前𠮷😀連結與斜體" + "壞內" + "影片、【連結】、王小明、【人物】" + "甲乙", [b["text"] for b in bl]
    # Notes agree with where a link ends up. A link in a subheading (hash mark or heading style) or in the file-name and caption fields is not carried:
    # one note per paragraph counting all its links, never together with an "unreadable" or "bad URL" note. Body paragraphs report broken and Google links
    gl = lambda u: {"url": u}
    q = parse_gdoc(doc_of([p("標題：測試"), para(run("＃小"), run("標", link=gl(A))),
                           para(run("二", link=gl("javascript:x")), run("號", link=gl("https://docs.google.com/d/x")), style="HEADING_2"),
                           para(run("壞", link=gl("ftp://z")), run("雲", link=gl("https://drive.google.com/f")), run("好", link=gl(B))),
                           p("", img="k1"), para(run("檔名：圖\v圖說：說", link=gl(A)))]), "t.l", "20260911")
    w = q["warnings"]
    assert "小標「＃小標」有 1 個連結不帶（只有正文帶連結），請到後台補" in w and "小標「二號」有 2 個連結不帶（只有正文帶連結），請到後台補" in w, w
    assert any(x.startswith("檔名與圖說「檔名：圖") and "有 1 個連結不帶" in x for x in w), w
    # #106: lines that only say 首圖 and 內文 under the title are markers, not title candidates; the picture under 首圖 is the hero image
    # (pre_objs), not body; the file-name line stays in the to-do as before; 內文 starts the body. A second hero picture is kept in order
    qh = parse_gdoc(doc_of([p("標題："), p("主標"), para(run("首"), run("圖"), style="HEADING_3"), p(""), p("", img="h1"),
                            p("檔名：首圖檔"), p("", img="h2"), para(run("\v內文"), style="HEADING_4"), p("第一段。"), p("", img="k1"),
                            p("檔名：乙\v圖說：乙說明"), p("末段。")]), "t.l", "20260911")
    assert qh["title_candidates"] == ["主標"] and qh["pre_objs"] == ["h1", "h2"], (qh["title_candidates"], qh["pre_objs"])
    assert [t for _, t in qh["items"]] == ["第一段。", "【圖片】乙", "【圖說】乙說明", "末段。"] and [x["media"] for x in qh["pairs"]] == ["k1"], qh["items"]
    assert qh["todo"] == ["標題後面的標註沒進內文，請在後台處理：檔名：首圖檔"] and not any("首圖" in x for x in qh["warnings"]), (qh["todo"], qh["warnings"])
    qh = parse_gdoc(doc_of([p("標題："), p("主標"), p("代表圖："), p("", img="h1"), p("內文："), p("第一段。")]), "t.l", "20260911")
    assert qh["title_candidates"] == ["主標"] and qh["pre_objs"] == ["h1"] and [t for _, t in qh["items"]] == ["第一段。"], qh["items"]
    for word in ("頭圖", "主圖：", "封面圖"):        # the other words for the same marker line; the rule is named after the marker, a table keeps its own name
        qh = parse_gdoc(doc_of([p("標題："), p("主標"), p(word), p("", img="h1"), p("內文"), p("第一段。")]), "t.l", "20260911")
        assert qh["title_candidates"] == ["主標"] and qh["pre_objs"] == ["h1"] and qh["hero_from"] == "首圖標記", (word, qh["title_candidates"], qh["pre_objs"])
    assert sd.hero_choice(dict(qh, pre_media=["a"], pairs=[{"idx": 1, "media": "a"}], zip=M._Blobs()), {1: ({"id": "P1"}, "")}) == ({"id": "P1"}, [], "首圖標記")
    assert sd.hero_choice(dict(qh, pre_media=[], zip=M._Blobs()), {})[1] == ["首圖標記裡的圖沒有下載成功，請編輯自行設定 heroImage 與 og image"]
    assert sd.hero_choice(dict(qh, hero_from="代表圖表格", pre_media=[], zip=M._Blobs()), {})[1][0].startswith("代表圖表格裡的圖")
    # no 首圖 line: a lone 內文 line still ends the title area and an image above it stays in the body, as before
    qh = parse_gdoc(doc_of([p("標題："), p("主標"), p("", img="b1"), p("內文"), p("第一段。")]), "t.l", "20260911")
    assert qh["title_candidates"] == ["主標"] and qh["pre_objs"] == [] and qh["pairs"][0]["media"] == "b1", qh["pairs"]
    # #107: a source-address line right under a caption (or the caption paragraph's last line) is that image's link, not body text and not caption
    # text; it needs a caption before it, and "來源：URL" (the name is itself an address) is not guessed but left and listed for a person
    q7 = parse_gdoc(doc_of([p("標題：測試"), p("", img="k1"), p("檔名：圖\v圖說：說明。圖片來源：某某"), p("來源網址：https://example.com/s"), p("正文。"),
                           p("", img="k2"), p("檔名：乙\v圖說：甲。\v來源連結：https://example.com/t"),
                           p("", img="k3"), p("檔名：丙"), p("來源網址：https://example.com/u"),
                           p("", img="k4"), p("檔名：丁\v圖說：戊。"), p("資料來源：https://example.com/v"), p("正文二。"), p("來源網址：https://example.com/w")]),
                   "t.l", "20260911")
    assert [(x["caption"], x.get("link")) for x in q7["pairs"]] == [("說明。圖片來源：某某", "https://example.com/s"), ("甲。", "https://example.com/t"),
                                                                    ("", None), ("戊。", None)], q7["pairs"]
    assert [t for _, t in q7["items"] if not t.startswith("【")] == ["正文。", "來源網址：https://example.com/u", "資料來源：https://example.com/v", "正文二。",
                                                                    "來源網址：https://example.com/w"], q7["items"]
    w7 = q7["warnings"]
    assert "第 1 張圖的來源網址設成這張圖的連結，圖說裡不印網址；也掛在圖說的來源名稱上" in w7, w7
    assert "第 2 張圖的來源網址設成這張圖的連結，圖說裡不印網址；圖說沒有「圖片來源：某某」這類來源文字，請確認要不要補" in w7, w7
    assert not any("連結不帶" in x for x in w7) and not any("example.com" in x for x in w7), w7
    assert q7["todo"] == ["第 4 張圖下面的「資料來源」來源本身是網址，工具不猜連結要掛在哪，照原文留在內文，請到後台處理"], q7["todo"]
    # #112: a paragraph starting with 說明： right after an image (or its file-name line) is the caption; after body text it stays body text
    qe = parse_gdoc(doc_of([p("標題：測試"), p("", img="k1"), p("說明：甲說明。攝影：某某"), p("正文。"), p("說明：不是圖說"),
                           p("", img="k2"), p("檔名：乙"), p("說明：乙說明"), p("", img="k3"), p("檔名：丙\v圖說：丙說明"), p("說明：也是內文")]),
                   "t.l", "20260911")
    assert [x["caption"] for x in qe["pairs"]] == ["甲說明。攝影：某某", "乙說明", "丙說明"], qe["pairs"]
    assert [t for _, t in qe["items"] if not t.startswith("【")] == ["正文。", "說明：不是圖說", "說明：也是內文"], qe["items"]
    assert sum("不合格" in x for x in w) == 1 and "「壞」的連結網址不合格（ftp://z），已拿掉連結、文字照留" in w and sum("打不開" in x for x in w) == 1, w
    assert "javascript" not in "".join(w) and "docs.google.com" not in "".join(w) and "草稿搬了 2 個連結、0 段斜體" in w, w
    assert [k for k, _ in q["items"]] == ["h3", "h3", "p", "p", "p"] and sorted(q["spans"]) == [2], (q["items"], q["spans"])
    lz0 = parse_gdoc(doc_of([para(run("主標", bold=True)), para(run("＃小"), run("標", link=gl(A))), para(run("文", link=gl("ftp://z")))]),
                     "t.l", "20260911")
    assert "小標「＃小標」有 1 個連結不帶（只有正文帶連結），請到後台補" in lz0["warnings"] and "「文」的連結網址不合格（ftp://z），已拿掉連結、文字照留" in lz0["warnings"], lz0["warnings"]
    # A paragraph with an image, its caption fields and a styled paragraph: spans follow their items when the image becomes marker and caption lines
    body8 = [p("標題：測試"), para(run("段"), run("一", link=gl(A)), run("斜", italic=True)), p("", img="k1"), p("檔名：圖一\v圖說：說明"),
             para(run("後"), run("段", link=gl(B)))]
    q8 = parse_gdoc(doc_of(body8), "t.l", "20260911")
    assert q8["items"] == [("p", "段一斜"), ("p", "【圖片】圖一"), ("p", "【圖說】說明"), ("p", "後段")], q8["items"]
    assert q8["spans"] == {0: [(1, 2, "link", A), (2, 3, "italic", True)], 3: [(1, 2, "link", B)]}, q8["spans"]
    c8 = sd.build_content(q8["items"], {1: (pic, "說明")}, q8["spans"])
    assert [b["type"] for b in c8["blocks"]] == ["unstyled", "atomic", "unstyled"], c8["blocks"]
    assert [(k, v["type"]) for k, v in c8["entityMap"].items()] == [("0", "LINK"), ("1", "image"), ("2", "LINK")], c8["entityMap"]
    assert c8["blocks"][2]["entityRanges"] == [{"key": 2, "offset": 1, "length": 1}] and c8["blocks"][2]["text"] == "後段", c8["blocks"][2]
    # A tab without the title label (loose parse): the body text after an image's fields keeps its italics, and the fields come out as items
    body7 = [para(run("主標", bold=True)), para(run("正文"), run("連結", link=gl(A)), run("斜", italic=True)), p("", img="k1"),
             para(run("檔名：甲\v圖說：乙\v\v接著"), run("丙", italic=True), run("\v"))]
    lz = parse_gdoc(doc_of(body7), "t.l", "20260911")
    assert lz["items"] == [("p", "正文連結斜"), ("p", "【圖片】甲"), ("p", "【圖說】乙"), ("p", "接著丙")], lz["items"]
    assert lz["spans"] == {0: [(2, 4, "link", A), (4, 5, "italic", True)], 3: [(2, 3, "italic", True)]}, lz["spans"]
    # A span crossing a cut is dropped whole, with a note, never cut in half; the tail of the fields must really be `rest`, or all styles are given up
    ww = _Warnings()
    v14 = "檔名：甲\v圖說：乙\v\v接著丙"                # 檔0 名1 ：2 甲3 \v4 圖5 說6 ：7 乙8 \v9 \v10 接11 著12 丙13
    assert _split_rest(v14, "接著丙", [(11, 14, "link", A)], ww) == [(0, 3, "link", A)] and not ww, ww
    assert _split_rest(v14, "接著丙", [(9, 12, "link", A), (10, 13, "italic", True)], ww) == [] and ww == [
        "「接」的連結樣式跨過切點，整個拿掉", "「接著」的斜體樣式跨過切點，整個拿掉"], ww
    ww = _Warnings()
    assert _split_rest("甲 \v 乙", "甲\v乙", [(0, 1, "italic", True)], ww) == [] and ww == ["「甲   乙」的斜體不帶（對不準正文的位置）"], ww
    ww = _Warnings()
    assert _sub("abcdef", [(0, 2, "link", A), (1, 4, "italic", True), (3, 5, "link", B), (4, 6, "link", A)], 2, 5, ww) == (
        "cde", [(1, 3, "link", B)]) and ww == ["「bcd」的斜體樣式跨過切點，整個拿掉", "「ef」的連結樣式跨過切點，整個拿掉"], ww
    # Label checks never see the stand-in of an empty chip: an empty chip alone in the title area is ignored, and an empty chip in front of
    # the internal-link line or an annotation label does not stop them from matching
    q9 = parse_gdoc(doc_of([p("標題：主標"), para(person("")), p("1.候選一"), p("2.候選二"),
                            para(person(""), run("新聞資料來源：連結")), p("正文")]), "t.l", "20260911")
    assert q9["title_candidates"] == ["主標", "候選一", "候選二"] and q9["items"] == [("p", "正文")], (q9["title_candidates"], q9["items"])
    lz9 = parse_gdoc(doc_of([para(person(""), run("文: 某某")), para(run("主標", bold=True)), p("正文")]), "t.l", "20260911")
    assert lz9["title"] == "主標" and lz9["todo"] == ["文件開頭的標註沒進內文，請在後台處理：文: 某某"] and lz9["items"] == [("p", "正文")], (lz9["title"], lz9["todo"])
    assert "1 個空的智慧型方塊已略過" in lz9["warnings"] and "1 個空的智慧型方塊已略過" in q9["warnings"], (lz9["warnings"], q9["warnings"])
    assert not any("留佔位文字" in x for x in lz9["warnings"] + q9["warnings"]), (lz9["warnings"], q9["warnings"])
    # The title area reports a paragraph once even with an image in the middle of it
    q10 = parse_gdoc(doc_of([p("標題："), para(run("1.甲", link=gl(A)), {"inlineObjectElement": {"inlineObjectId": "k1"}}, run("乙", link=gl(B))),
                             p("正文")]), "t.l", "20260911")
    assert [x for x in q10["warnings"] if x.startswith("標題")] == ["標題「1.甲乙」有 2 個連結不帶（只有正文帶連結），請到後台補"], q10["warnings"]
    # A file-name and caption paragraph that holds an empty chip is still split into fields: the next paragraph stays body text, styles of the paragraph are given up
    lz11 = parse_gdoc(doc_of([para(run("主標", bold=True)), p("", img="k1"), para(person(""), run("檔名：甲\v圖說：乙\v\v接著"), run("丙", italic=True)),
                              para(run("下一段正文"))]), "t.l", "20260911")
    assert lz11["items"] == [("p", "【圖片】甲"), ("p", "【圖說】乙"), ("p", "接著丙"), ("p", "下一段正文")] and lz11["spans"] == {}, (lz11["items"], lz11["spans"])
    assert "1 個空的智慧型方塊已略過" in lz11["warnings"] and "「【人物】檔名：甲 圖說：乙  接著丙」的斜體不帶（對不準正文的位置）" in lz11["warnings"], lz11["warnings"]
    # New submission-folder layout (fake text): guide list and edit-log list plus table are skipped, the next paragraph is the title; each image takes the "【圖片】（file name）"
    # and "【圖說】" lines under it in either order, with either one missing; a caption line with no image stays in the body with a warning
    body12 = [p("使用守則："), p("守則甲", bullet=True), p("守則乙", bullet=True), p("編輯紀錄："), p("紀錄一", bullet=True), {"table": {}},
              p("假標題範例"),
              para(run("正文一，"), run("連結", link=gl(A)), run("與"), run("斜體", italic=True), run("。")),
              p("", img="n1"), p("【圖片】（甲圖）"), para(run("【圖說】甲說明。攝影：某某", link=gl(B))),
              p("正文二。"), p("", img="n2"), p("【圖說】乙說明"), p("【圖片】（乙圖）"),
              p("正文三。"), p("", img="n3"), p("【圖說】丙說明"), p("【圖說】孤兒說明")]
    doc12 = {"tabs": [{"tabProperties": {"tabId": "t.n", "title": "新格式"},
                       "documentTab": {"body": {"content": body12}, "inlineObjects": {"n1": {}, "n2": {}, "n3": {}}}}]}
    nf = parse_gdoc(doc12, "t.n", "20260911")
    assert nf["title"] == "假標題範例" and nf["title_candidates"] == ["假標題範例"], nf["title"]
    assert nf["items"] == [("p", "正文一，連結與斜體。"), ("p", "【圖片】甲圖"), ("p", "【圖說】甲說明。攝影：某某"), ("p", "正文二。"),
                           ("p", "【圖片】乙圖"), ("p", "【圖說】乙說明"), ("p", "正文三。"), ("p", "【圖片】20260911新格式_3"),
                           ("p", "【圖說】丙說明"), ("p", "【圖說】孤兒說明")], nf["items"]
    assert nf["spans"] == {0: [(4, 6, "link", A), (7, 9, "italic", True)]}, nf["spans"]
    assert [(x["name"], x["caption"], x["media"]) for x in nf["pairs"]] == [
        ("甲圖", "甲說明。攝影：某某", "n1"), ("乙圖", "乙說明", "n2"), ("20260911新格式_3", "丙說明", "n3")], nf["pairs"]
    assert nf["warnings"] == [
        "新格式：略過開頭的使用守則與編輯紀錄 6 段", "新格式：用守則與編輯紀錄之後的第一段當標題「假標題範例」",
        "圖說「【圖說】甲說明。攝影：某某」有 1 個連結不帶（只有正文帶連結），請到後台補",
        "「【圖說】孤兒說明」對不到圖，照原文留在正文", "草稿搬了 1 個連結、1 段斜體"], nf["warnings"]
    assert [x["idx"] for x in nf["pairs"]] == [1, 4, 7], nf["pairs"]
    assert not any("守則" in t or "紀錄" in t for _, t in nf["items"]), nf["items"]      # the skipped sections never reach the body
    # Boundaries (fake text): annotation line before the guide; a plain paragraph inside the guide (an edit-log heading follows, so it belongs to the guide);
    # the title and a body list after the edit log stay; no images at all, and the guide alone makes it the new layout
    body13 = [p("文: 某某"), p("使用守則："), p("守則甲", bullet=True), p("夾在守則裡的一段說明文字"), p("編輯紀錄："), p("紀錄一", bullet=True),
              p("守則外標題"), p("正文清單", bullet=True), p("正文。")]
    g13 = parse_gdoc({"tabs": [{"tabProperties": {"tabId": "t.g", "title": "守則"}, "documentTab": {"body": {"content": body13}}}]}, "t.g", "20260911")
    assert g13["title"] == "守則外標題" and g13["items"] == [("list", "正文清單"), ("p", "正文。")] and g13["pairs"] == [], (g13["title"], g13["items"])
    assert g13["todo"] == ["文件開頭的標註沒進內文，請在後台處理：文: 某某"], g13["todo"]
    assert g13["warnings"] == ["新格式：略過開頭的使用守則與編輯紀錄 5 段", "新格式：使用守則裡夾的一般段落一併略過，開頭是：「夾在守則裡的一段說明」",
                               "新格式：用守則與編輯紀錄之後的第一段當標題「守則外標題」"], g13["warnings"]
    # Without an edit-log heading after it, a plain paragraph under the guide heading is the title, not guide text; a second guide heading is not skipped again
    g13b = parse_gdoc({"tabs": [{"tabProperties": {"tabId": "t.g", "title": "守則"}, "documentTab": {"body": {"content": [
        p("使用守則："), p("守則甲", bullet=True), p("真標題"), p("使用守則："), p("正文")]}}}]}, "t.g", "20260911")
    assert g13b["title"] == "真標題" and g13b["items"] == [("p", "使用守則："), ("p", "正文")], (g13b["title"], g13b["items"])
    # Skipping stops at a paragraph that holds an image, with a note
    g13c = parse_gdoc({"tabs": [{"tabProperties": {"tabId": "t.g", "title": "守則"}, "documentTab": {"body": {"content": [
        p("使用守則："), p("", img="b1"), p("標題")]}, "inlineObjects": {"b1": {}}}}]}, "t.g", "20260911")
    assert g13c["title"] == "標題" and g13c["items"] == [("p", "【圖片】20260911守則_1")] and g13c["warnings"] == [
        "新格式：略過開頭的使用守則與編輯紀錄 1 段", "新格式：用守則與編輯紀錄之後的第一段當標題「標題」", "新格式：略過「使用守則」時遇到含圖的段落，在這裡停下"], g13c
    # Marker lines: only the file name under an image, adjacent images, both lines in one paragraph with a soft line break, an image with its two lines
    # in the same paragraph, a name with two bracket pairs kept whole, a stray name line, an image at the end; the italics after an image keep their place
    body14 = [p("首段標題"), p("", img="a1"), p("【圖片】（甲）與（乙）"), p("", img="a2"), p("【圖片】（乙圖）\v【圖說】乙說明"),
              para(run("正文，"), run("斜", italic=True)), para({"inlineObjectElement": {"inlineObjectId": "a3"}}, run("【圖片】（丙圖）\v【圖說】丙說明")),
              p("【圖片】（孤兒）"), p("尾段。"), p("", img="a4")]
    n14 = parse_gdoc({"tabs": [{"tabProperties": {"tabId": "t.m", "title": "新格式2"}, "documentTab": {"body": {"content": body14},
                                "inlineObjects": {k: {} for k in ("a1", "a2", "a3", "a4")}}}]}, "t.m", "20260911")
    assert n14["title"] == "首段標題" and n14["items"] == [
        ("p", "【圖片】（甲）與（乙）"), ("p", "【圖片】乙圖"), ("p", "【圖說】乙說明"), ("p", "正文，斜"), ("p", "【圖片】丙圖"),
        ("p", "【圖說】丙說明"), ("p", "【圖片】（孤兒）"), ("p", "尾段。"), ("p", "【圖片】20260911新格式2_4")], n14["items"]
    assert [(x["idx"], x["name"], x["caption"], x["media"]) for x in n14["pairs"]] == [
        (0, "（甲）與（乙）", "", "a1"), (1, "乙圖", "乙說明", "a2"), (4, "丙圖", "丙說明", "a3"), (8, "20260911新格式2_4", "", "a4")], n14["pairs"]
    assert n14["spans"] == {3: [(3, 4, "italic", True)]}, n14["spans"]
    assert n14["warnings"] == ["新格式：用第一段當標題「首段標題」", "「【圖片】（孤兒）」對不到圖，照原文留在正文", "草稿搬了 0 個連結、1 段斜體"], n14["warnings"]
    # Loose parse guesses (fake text). Old layout: the edit-log block (heading, bullets, table) is skipped and counted; the first plain line is the title; short lines right after it are candidate titles
    # (title_candidates, never the body) once a real paragraph follows; labels, a byline and the bold start marker go to the to-do; an unmarked short line with a paragraph under it is a subheading guess,
    # counted in one warning; a short line ending in a full stop, and a lone short last line, stay paragraphs
    L1, L2 = "這是第一段示範文字，長度足夠讓它不被當成單行標題。", "這是小標下面的第二段示範文字，一樣是完整的句子。"
    lg = parse_gdoc(doc_of([p("編輯紀錄："), p("刊登  （日期：_____）", bullet=True), p("記者交稿 （含上圖跟圖說）", bullet=True), {"table": {}},
                            p("示範主標"), p("備用標一"), p("備用標二"), p("合併一版："), p("訊頭："), p("特約採訪／某某"), p("正文開始", bold=True),
                            p(L1), p("小標示範"), p(L2), p("短句結尾有句號。"), p("這是第三段示範文字，後面接一行沒有句號的短句。"), p("最後一行")]),
                    "t.l", "20260911")
    assert lg["title"] == "示範主標" and lg["title_candidates"] == ["示範主標", "備用標一", "備用標二"], (lg["title"], lg["title_candidates"])
    assert lg["items"] == [("p", L1), ("h3", "小標示範"), ("p", L2), ("p", "短句結尾有句號。"), ("p", "這是第三段示範文字，後面接一行沒有句號的短句。"), ("p", "最後一行")], lg["items"]
    assert lg["todo"] == ["標題後面的標註沒進內文，請在後台處理：合併一版：／訊頭：／特約採訪／某某／正文開始"], lg["todo"]
    assert "略過開頭的使用守則、編輯紀錄與表格 4 段" in lg["warnings"] and "標題後面有 2 行短句當成候選標題，沒進正文，見待補" in lg["warnings"], lg["warnings"]
    assert not any("表格下面的" in w for w in lg["warnings"]), lg["warnings"]
    # A bulleted list right under the edit-log table (title candidates in a real tab) is skipped with it, and the report says so
    lc = parse_gdoc(doc_of([p("編輯紀錄："), p("刊登", bullet=True), {"table": {}}, p("候選甲", bullet=True), p("候選乙", bullet=True),
                            p("覺得兩個都好"), p(L1)]), "t.l", "20260911")
    assert "「編輯紀錄」表格下面的 2 行清單一起略過了，可能是候選標題，請核對標題：候選甲／候選乙" in lc["warnings"], lc["warnings"]
    assert "1 段單獨一行的短句當成小標：「小標示範」" in lg["warnings"] and not any("編輯紀錄" in t for _, t in lg["items"]), lg["warnings"]
    # Candidates are taken only when a real paragraph follows them: a short last line stays body text; a bold line after a plain title is a subheading, not a candidate
    lg2 = parse_gdoc(doc_of([p("示範主標"), p("備用標一")]), "t.l", "20260911")
    assert lg2["title_candidates"] == ["示範主標"] and lg2["items"] == [("p", "備用標一")], (lg2["title_candidates"], lg2["items"])
    lg3 = parse_gdoc(doc_of([p("示範主標"), p("粗體小標", bold=True), p(L1)]), "t.l", "20260911")
    assert lg3["title_candidates"] == ["示範主標"] and lg3["items"] == [("h3", "粗體小標"), ("p", L1)], (lg3["title_candidates"], lg3["items"])
    # Template labels in front (the older template): a bare label, the line after 訊頭 (its value), the title label; a soft-break paragraph holds the title and its candidates
    lg4 = parse_gdoc(doc_of([p("訊頭："), p("環境資訊中心綜合外電"), p("大標"), p("原：示範主標\v1. 備用甲\v2. 備用乙（原標）"), p(L1)]), "t.l", "20260911")
    assert lg4["title"] == "示範主標" and lg4["title_candidates"] == ["示範主標", "備用甲", "備用乙"] and lg4["items"] == [("p", L1)], (lg4["title_candidates"], lg4["items"])
    assert lg4["todo"] == ["標題前面的標註沒進內文，請在後台處理：訊頭：／環境資訊中心綜合外電／大標"], lg4["todo"]
    # A bare title label with the candidates as separate short lines (no numbers) under it: they are candidates, and the first is the title
    lg5 = parse_gdoc(doc_of([p("標題："), p("示範主標"), p("備用標一"), p(L1)]), "t.l", "20260911")
    assert lg5["title"] == "示範主標" and lg5["title_candidates"] == ["示範主標", "備用標一"] and lg5["items"] == [("p", L1)], (lg5["title_candidates"], lg5["items"])
    assert "「標題：」底下有 2 行沒編號的短句，當成候選標題" in lg5["warnings"], lg5["warnings"]
    # The same with labels, their value lines, a byline and the bold start marker among the lines: all annotations go to the to-do, none reach the body
    lg7 = parse_gdoc(doc_of([p("標題："), p("示範主標"), p("備用標一"), p("合併一版："), p("合併版標題示範"), p("訊頭："), p("環境資訊中心"),
                             p("正文開始", bold=True), p(L1)]), "t.l", "20260911")
    assert lg7["title_candidates"] == ["示範主標", "備用標一"] and lg7["items"] == [("p", L1)], (lg7["title_candidates"], lg7["items"])
    assert lg7["todo"] == ["標題後面的標註沒進內文，請在後台處理：合併一版：／合併版標題示範／訊頭：／環境資訊中心／正文開始"], lg7["todo"]
    # The short template (fake text): guide and edit log with bullets, the title on the first plain line, a candidate line, the author line, unmarked short subheadings, images with
    # a file-name and a caption marker line, then a plain references line with bullets. Marker lines, the author line and the references line are never a title or a subheading;
    # the references line still starts the references section
    body17 = [p("使用守則：", style="HEADING_1"), p("守則甲", bullet=True), p("守則乙", bullet=True), p("編輯紀錄："),
              *[p(x, bullet=True) for x in ("刊登（日期：）", "編輯上稿完成（網址：）", "記者與編輯最終確認", "主編確認", "編輯完成（含上圖跟想標）", "記者交稿（含上圖跟圖說）")],
              p("示範主標"), p("示範備用標"), p("文：某某"), p(L1), p("第一個小標"), p(L2), p("", img="t1"), p("【圖片】20261201_示範_溪流_花蓮_H攝_1"),
              p("【圖說】示範圖說。攝影：某某"), p("第二個小標"), p("這是第二個小標下面的示範段落，也是完整的句子。"), p("參考資料"), p("來源甲", bullet=True), p("來源乙", bullet=True)]
    t17 = parse_gdoc({"tabs": [{"tabProperties": {"tabId": "t.t", "title": "短範本"}, "documentTab": {"body": {"content": body17}, "inlineObjects": {"t1": {}}}}]}, "t.t", "20261201")
    assert t17["title"] == "示範主標" and t17["title_candidates"] == ["示範主標", "示範備用標"], t17["title_candidates"]
    assert t17["todo"] == ["標題後面的標註沒進內文，請在後台處理：文：某某"], t17["todo"]
    assert t17["items"] == [("p", L1), ("h3", "第一個小標"), ("p", L2), ("p", "【圖片】20261201_示範_溪流_花蓮_H攝_1"), ("p", "【圖說】示範圖說。攝影：某某"),
                            ("h3", "第二個小標"), ("p", "這是第二個小標下面的示範段落，也是完整的句子。"), ("p", "參考資料"), ("list", "來源甲"), ("list", "來源乙")], t17["items"]
    assert [(x["name"], x["caption"], x["media"], x["idx"]) for x in t17["pairs"]] == [("20261201_示範_溪流_花蓮_H攝_1", "示範圖說。攝影：某某", "t1", 3)], t17["pairs"]
    assert "2 段單獨一行的短句當成小標：「第一個小標」「第二個小標」" in t17["warnings"], t17["warnings"]
    c17, w17, r17 = sd.split_citations(t17)
    assert [b["text"] for b in c17["blocks"]] == ["來源甲", "來源乙"] and r17["items"][-1] == ("p", "這是第二個小標下面的示範段落，也是完整的句子。"), (c17, r17["items"])
    # A subheading guess never ends a references range: after the references line short unmarked lines stay as they are
    lg6 = parse_gdoc(doc_of([p("示範主標"), p(L1), p("參考資料"), p("來源甲"), p(L2)]), "t.l", "20260911")
    assert lg6["items"] == [("p", L1), ("p", "參考資料"), ("p", "來源甲"), ("p", L2)], lg6["items"]
    # A bold start marker in the middle of the body is an annotation: to-do, not a subheading
    lg8 = parse_gdoc(doc_of([p("示範主標"), p(L1), p("本文開始", bold=True), p(L2)]), "t.l", "20260911")
    assert lg8["items"] == [("p", L1), ("p", L2)] and lg8["todo"] == ["正文裡的開始標記沒進內文：本文開始"], (lg8["items"], lg8["todo"])
    # A bad link cut by italics is one link: a heading counts 1, not 3
    qh = parse_gdoc(doc_of([p("標題：測試"), para(run("壞", link=gl("ftp://z")), run("乙", link=gl("ftp://z"), italic=True), run("丙", link=gl("ftp://z")),
                            style="HEADING_2")]), "t.l", "20260911")
    assert "小標「壞乙丙」有 1 個連結不帶（只有正文帶連結），請到後台補" in qh["warnings"], qh["warnings"]
    # Notes take the count first and the document's own text after, so a "{n}" typed in the document stays as typed; a repeated note carries its count
    qn = parse_gdoc(doc_of([p("標題：測試"), para(run("{n}", link=gl("ftp://z/{n}"))), para(run("{n}", link=gl("ftp://z/{n}")))]), "t.l", "20260911")
    assert "「{n}」的連結網址不合格（ftp://z/{n}），已拿掉連結、文字照留（共 2 處）" in qn["warnings"], qn["warnings"]
    wn = _Warnings()
    for _ in range(3):
        wn.note("{n} 個%s", "{n}")
    wn.note("只有一次")
    assert wn == ["3 個{n}", "只有一次"], wn
    # Regression: a tab with no links or italics builds exactly the blocks it did before, with no ranges at all
    for fx in (g, h, v, e, f):
        assert fx["spans"] == {}, fx["spans"]
        assert not any(b["entityRanges"] or b["inlineStyleRanges"] for b in sd.build_content(fx["items"], {}, fx["spans"])["blocks"])
    assert [(b["type"], b["text"]) for b in sd.build_content(g["items"], {}, g["spans"])["blocks"]] == [
        ("unstyled", "第一段。"), ("unstyled", "[圖片待處理] 【圖片】202609110831 測試_1｜圖說：甲。圖片來源：某單位提供"), ("header-three", "小標一"),
        ("unstyled", "第二段。"), ("unstyled", "[圖片待處理] 【圖片】202609110831 測試_2"), ("unstyled", "沒有圖說的段落"), ("header-three", "小標二"),
        ("unordered-list-item", "清單項"), ("unstyled", "BOX："), ("unstyled", "補充說明。")]
    # References go into the citations field: the paragraphs under the last top-level "參考資料" heading (fake text, hand-written expectations)
    bp = lambda *els: {"paragraph": {"paragraphStyle": {}, "bullet": {}, "elements": list(els) + [run("\n")]}}
    refs = lambda body: parse_gdoc(doc_of([p("標題：測試")] + body), "t.l", "20260911")
    q = refs([p("正文一"), para(run("參考資料"), style="HEADING_2"),
              bp(run("某報告", link=gl(A)), run(" 2025")),
              bp(run("篇名", italic=True), run("\v"), run("https://example.com/b", link=gl(B))), bp(run("第三筆")),
              para(run("後記"), style="HEADING_2"), p("後記內文")])
    inputs = ["正文一", "參考資料", "某報告 2025", "篇名\vhttps://example.com/b", "第三筆", "後記", "後記內文"]
    c, cw, r = sd.split_citations(q)
    assert [(b["type"], b["text"]) for b in c["blocks"]] == [
        ("unordered-list-item", "某報告 2025"), ("unordered-list-item", "篇名 https://example.com/b"), ("unordered-list-item", "第三筆")], c["blocks"]
    assert c["entityMap"] == {"0": {"type": "LINK", "mutability": "MUTABLE", "data": {"url": A}},
                              "1": {"type": "LINK", "mutability": "MUTABLE", "data": {"url": B}}}, c["entityMap"]
    assert [b["entityRanges"] for b in c["blocks"]] == [[{"key": 0, "offset": 0, "length": 3}], [{"key": 1, "offset": 3, "length": 21}], []], c["blocks"]
    assert not any(b["inlineStyleRanges"] for b in c["blocks"]), c["blocks"]            # no italics in the field
    assert r["items"] == [("p", "正文一"), ("h3", "後記"), ("p", "後記內文")] and r["spans"] == {}, (r["items"], r["spans"])
    assert len(q["items"]) == 7 and sd.split_citations(q)[0] == c, q["items"]           # the input is left as it was, so a second run finds the same field
    assert "參考資料 3 筆放進「參考資料」欄位（2 個連結）；原本若是編號清單，編號不會保留" in cw, cw
    keep = "".join(t for _, t in r["items"]) + "".join(b["text"] for b in c["blocks"]) + "參考資料"      # nothing lost: body + field + the removed heading
    assert sorted("".join(keep.split())) == sorted("".join("".join(inputs).split())), keep
    # Body paragraphs after the range keep their links and italics at the shifted item index
    q = refs([p("正文一"), para(run("參考資料"), style="HEADING_2"), bp(run("某報告", link=gl(A))),
              para(run("後記"), style="HEADING_2"), para(run("文", link=gl(B)), run("斜", italic=True))])
    c, cw, r = sd.split_citations(q)
    assert q["spans"] == {2: [(0, 3, "link", A)], 4: [(0, 1, "link", B), (1, 2, "italic", True)]}, q["spans"]
    assert r["items"] == [("p", "正文一"), ("h3", "後記"), ("p", "文斜")] and r["spans"] == {2: [(0, 1, "link", B), (1, 2, "italic", True)]}, (r["items"], r["spans"])
    # The dry run carries the field into the report, and a dry run followed by a real run on the same input still finds it
    rep = {"warnings": []}
    sd.submit_parsed(q, rep, True)
    assert rep["citations"] == 1 and rep["blocks"] == {"unstyled": 2, "header-three": 1} and "參考資料 1 筆放進「參考資料」欄位（1 個連結）；原本若是編號清單，編號不會保留" in rep["warnings"], rep
    # Parallel download: names, bytes and renamed media follow the document order whichever finishes first; an image with no download address keeps its placeholder
    import httpx
    import types
    old_get = httpx.get

    import threading
    got_calls, hold, bar = [], {}, threading.Barrier(3, timeout=5)      # three downloads must be in flight together, or the Barrier times out

    def fake_get(uri, **kw):
        got_calls.append(uri)
        if uri in hold:
            hold[uri]()
        bad = uri == "u9"
        return types.SimpleNamespace(headers={"content-type": "image/png" if uri == "u2" else "image/jpeg"}, content=uri.encode(),
                                     raise_for_status=(lambda: (_ for _ in ()).throw(RuntimeError("404 " + uri))) if bad else (lambda: None))
    httpx.get = fake_get
    saved_env = os.environ.get("EINFO_UPLOAD_WORKERS")
    os.environ["EINFO_UPLOAD_WORKERS"] = "3"
    try:
        done_c = threading.Event()       # u1 and u2 wait for u3, so the last image finishes first
        hold.update({"u1": lambda: (bar.wait(), done_c.wait(5)), "u2": lambda: (bar.wait(), done_c.wait(5)), "u3": lambda: (bar.wait(), done_c.set())})
        ld = {"images": {"a": "u1", "b": "u2", "c": None, "d": "u3"}, "warnings": [], "zip": _Blobs(), "body_media": ["a", "b", "c", "d"],
              "pairs": [{"media": m} for m in ("a", "b", "c", "d")]}
        M.load_images(ld)
        # A failed download: nothing is written, the earliest failed image is raised, and downloads that had not started never start
        got_calls.clear()
        hold.clear()
        bar2, bad_seen = threading.Barrier(3, timeout=5), threading.Event()
        gate = threading.Event()
        threading.Thread(target=lambda: (bad_seen.wait(5), time.sleep(0.2), gate.set()), daemon=True).start()
        hold.update({"u1": lambda: (bar2.wait(), gate.wait(5)), "u2": lambda: (bar2.wait(), gate.wait(5)), "u9": lambda: (bar2.wait(), bad_seen.set())})
        lf = {"images": {"a": "u1", "b": "u2", "c": "u9", "d": "u4", "e": "u5"}, "warnings": [], "zip": _Blobs(), "body_media": [], "pairs": []}
        try:
            M.load_images(lf)
            raise AssertionError("該報錯沒報錯")
        except RuntimeError as err:
            assert str(err) == "404 u9", str(err)
        assert sorted(got_calls) == ["u1", "u2", "u9"] and not lf["zip"], (got_calls, lf["zip"])
    finally:
        httpx.get = old_get
        if saved_env is None:
            os.environ.pop("EINFO_UPLOAD_WORKERS", None)
        else:
            os.environ["EINFO_UPLOAD_WORKERS"] = saved_env
    assert list(ld["zip"].items()) == [("a.jpg", b"u1"), ("b.png", b"u2"), ("d.jpg", b"u3")], ld["zip"]
    assert ld["body_media"] == ["a.jpg", "b.png", None, "d.jpg"] and [x["media"] for x in ld["pairs"]] == ["a.jpg", "b.png", None, "d.jpg"], ld
    assert len(ld["warnings"]) == 1 and "c" in ld["warnings"][0], ld["warnings"]
    sent, fake, old_cms, old_env = [], types.ModuleType("cms"), sys.modules.get("cms"), sd._load_env
    fake.GQL, fake.LOGIN_WARNING = "http://localhost/graphql", None
    fake.gql = lambda query, variables=None: (sent.append(variables["d"]), {"createPost": {"id": "9", "title": variables["d"]["title"], "state": "draft"}})[1]
    fake.auth_headers, fake.gql_with = (lambda: {}), (lambda headers: fake.gql)
    try:                                               # the real path, with a fake CMS: nothing goes over the network
        sys.modules["cms"], sd._load_env = fake, lambda: None
        rep = {"warnings": []}
        sd.submit_parsed(q, rep, False)
    finally:
        sd._load_env = old_env
        sys.modules.pop("cms", None)
        if old_cms is not None:
            sys.modules["cms"] = old_cms
    d = sent[0]
    assert d["state"] == "draft" and d["title"] == "[TEST] 測試" and rep["draft_id"] == "9" and rep["citations"] == 1, (d["title"], rep)
    # The report times the steps it ran (this tab has no byline plan, so no 分類作者); the command line prints them on one line
    assert list(rep["timings"]) == ["上傳圖片", "建草稿", "相似度檢查", "標籤", "相關文章"], rep["timings"]
    assert all(isinstance(v, float) for v in rep["timings"].values()), rep["timings"]
    shown = io.StringIO()
    with contextlib.redirect_stdout(shown):
        sd._print_report(dict(rep, file="f", title="t", timings={"讀文件": 1.24, "上傳圖片": 30.0}))
    assert "各步驟耗時（秒）：讀文件 1.2、上傳圖片 30.0\n" in shown.getvalue(), shown.getvalue()
    assert "heroImage" not in d and "ogImage" not in d, d          # no hero image, so no OG image either
    assert sd.hero_fields({"id": "5"}) == {"heroImage": {"connect": {"id": "5"}}, "ogImage": {"connect": {"id": "5"}}}
    assert sd.hero_fields(None) == {}
    assert [(b["type"], b["text"]) for b in d["citations"]["blocks"]] == [("unordered-list-item", "某報告")], d["citations"]
    assert d["citations"]["entityMap"] == {"0": {"type": "LINK", "mutability": "MUTABLE", "data": {"url": A}}}, d["citations"]
    assert [b["text"] for b in d["content"]["blocks"]] == ["正文一", "後記", "文斜"] and sorted(d["content"]["entityMap"]) == ["0"], d["content"]
    # Only the last heading counts; the same paragraph with content, and lookalike headings, are reported and left in the body
    q = refs([para(run("參考資料"), style="HEADING_2"), bp(run("甲")), para(run("參考資料"), style="HEADING_2"), bp(run("乙"))])
    c, cw, r = sd.split_citations(q)
    assert [b["text"] for b in c["blocks"]] == ["乙"] and r["items"] == [("h3", "參考資料"), ("list", "甲")], (c, r["items"])
    q = refs([p("正文"), p("參考資料：某某"), p("＃參考文獻："), p("延伸閱讀"), bp(run("甲"))])
    c, cw, r = sd.split_citations(q)
    assert c is None and r is q and [x[1] for x in q["items"]] == ["正文", "參考資料：某某", "參考文獻：", "延伸閱讀", "甲"], q["items"]
    assert cw == ["「參考資料：某某」同一段就有內容，工具只認單獨成段的「參考資料」小標，這一段留在正文",
                  "有「參考文獻」小標，工具只認「參考資料」，這一段留在正文", "有「延伸閱讀」小標，工具只認「參考資料」，這一段留在正文"], cw
    # A lookalike heading after the references ends the range (it and what follows stay); a "參考資料：" paragraph inside the range goes with the list and is not reported as left behind
    q = refs([para(run("參考資料"), style="HEADING_2"), bp(run("甲")), p("參考資料：某某"), p("延伸閱讀"), p("後面正文")])
    c, cw, r = sd.split_citations(q)
    assert [b["text"] for b in c["blocks"]] == ["甲", "參考資料：某某"] and r["items"] == [("p", "延伸閱讀"), ("p", "後面正文")], (c, r["items"])
    assert cw == ["有「延伸閱讀」小標，工具只認「參考資料」，這一段留在正文", "參考資料 2 筆放進「參考資料」欄位（0 個連結）；原本若是編號清單，編號不會保留"], cw
    # Whitespace of every kind around the heading (no-break space, soft line break), content after a soft line break, empty paragraphs in the range, and a range with nothing in it
    mk = lambda items, pairs=None: {"items": items, "pairs": pairs or []}
    c, cw, r = sd.split_citations(mk([("p", "正文"), ("p", " ＃參考資料：\u000b"), ("list", "甲"), ("p", "  "), ("list", "乙")]))
    assert [b["text"] for b in c["blocks"]] == ["甲", "乙"] and r["items"] == [("p", "正文")] and r["spans"] == {}, (c, r["items"])
    c, cw, r = sd.split_citations(mk([("p", "正文"), ("p", "參考資料\u000b某某"), ("p", "參考資料 某某")]))
    assert c is None and len(cw) == 2 and all("同一段就有內容" in x for x in cw), cw
    # #104: one paragraph with several sources on soft-line-break lines is one entry per line, each with its own link; a bare web
    # address line stays with the line above; blank lines go; a trailing break leaves no space behind
    L1, L2, L3 = "甲站-首頁", "乙報（2025年1月2日），某篇名", "丙書\u000bhttps://example.com/c"
    t = "\u000b".join([L1, L2, "", L3]) + "\u000b"
    sp = [(3, 5, "link", "https://example.com/a"), (len(L1) + 1 + 12, len(L1) + 1 + len(L2), "link", "https://example.com/b"),
          (len(L1) + len(L2) + 3 + 3, len(L1) + len(L2) + 3 + len(L3), "link", "https://example.com/c")]
    c, cw, r = sd.split_citations({"items": [("p", "正文"), ("h3", "參考資料"), ("p", t)], "pairs": [], "spans": {2: sp}})
    assert [b["text"] for b in c["blocks"]] == [L1, L2, "丙書 https://example.com/c"], [b["text"] for b in c["blocks"]]
    assert [[(x["offset"], x["length"]) for x in b["entityRanges"]] for b in c["blocks"]] == [[(3, 2)], [(12, len(L2) - 12)], [(3, 21)]], c["blocks"]
    assert [v["data"]["url"][-1] for v in c["entityMap"].values()] == ["a", "b", "c"] and r["items"] == [("p", "正文")], c["entityMap"]
    assert cw == ["參考資料 3 筆放進「參考資料」欄位（3 個連結）；1 段裡有換行，一行當一筆（只有網址的那一行接在上一行後面），請核對筆數"], cw
    src = mk([("p", "正文"), ("h3", "參考資料"), ("p", "   "), ("p", "")])
    c, cw, r = sd.split_citations(src)
    assert c is None and r is src and cw == ["「參考資料」小標後面沒有可放進欄位的段落，照原樣留在正文"], cw
    # No heading: reference lines at the very end of the body (a real tab ended so) go to the field; one such body paragraph does not
    R1, R2 = "美聯社（2026年11月21日），Fans mourn Fiona", "BBC（2024年2月20日），Nebraska zoo"
    c, cw, r = sd.split_citations(mk([("p", "正文"), ("list", R1), ("list", R2), ("p", " ")]))
    assert [b["text"] for b in c["blocks"]] == [R1, R2] and r["items"] == [("p", "正文")], (c, r["items"])
    assert cw[0] == "沒有「參考資料」小標，文末 2 段照參考資料的格式（來源（日期），篇名）放進「參考資料」欄位，請核對", cw
    for tail in ([("p", R1)], [("p", "正文"), ("list", R1), ("p", "後記。")], [("p", "根據報告（2025年版）表示，某某")]):
        assert sd.split_citations(mk([("p", "開頭")] + tail))[0] is None, tail
    # The working area after the article stays out, with its images; a "參考資料" range inside it still goes to the field
    ws = {"items": [("p", "正文"), ("h3", "備用標："), ("p", "另一個標題"), ("h3", "參考資料"), ("list", R1), ("h3", "備用照"),
                    ("p", "【圖片】甲"), ("p", "【圖說】乙"), ("h3", "延伸閱讀"), ("h3", "關鍵字"), ("p", "鯨豚")],
          "pairs": [{"idx": 6, "name": "甲", "caption": "乙", "media": "k1"}], "body_media": ["k0", "k1"],
          "images": {"k0": "u0", "k1": "u1"}, "spans": {4: [(0, 3, "link", "https://example.com/a")]}}
    cw, r = sd.cut_workspace(ws)
    assert r["items"] == [("p", "正文"), ("h3", "參考資料"), ("list", R1)] and r["pairs"] == [] and r["body_media"] == ["k0"], r
    assert r["images"] == {"k0": "u0"} and r["spans"] == {2: [(0, 3, "link", "https://example.com/a")]} and len(ws["items"]) == 11
    assert cw == ["「備用標」以下是寫稿的工作區（6 段、1 張圖），沒放進草稿，要用請自己貼進後台"], cw
    assert sd.cut_workspace(r) == ([], r) and sd.split_citations(r)[0]["blocks"][0]["text"] == R1
    assert sd.cut_workspace(mk([("p", "備用電源在颱風期間撐了三天，居民才有水喝。")]))[0] == []      # a long body paragraph is not a heading
    # Reference lines inside the working area without the heading (a real tab had them under 備用標): kept, then taken into the field
    cw, r = sd.cut_workspace(mk([("p", "正文"), ("h3", "備用標："), ("p", "某標題 參考資料"), ("p", R1), ("p", ""), ("p", R2),
                                 ("h3", "備用圖"), ("p", "R3（2026年1月1日），只有一筆不算")]))
    assert r["items"] == [("p", "正文"), ("p", R1), ("p", R2)] and "（4 段、0 張圖）" in cw[0], (r["items"], cw)
    assert [b["text"] for b in sd.split_citations(r)[0]["blocks"]] == [R1, R2]
    # #122: spare pictures after the references stay out, heading and pictures; the report's to-do counts them
    sp = {"items": [("p", "正文"), ("p", "【圖片】甲"), ("p", "參考資料"), ("p", R1), ("p", "圖片備選："), ("p", "【圖片】乙"), ("p", "【圖片】丙"),
                    ("p", "【圖說】丙說")],
          "pairs": [{"idx": 1, "name": "甲", "caption": "", "media": "k1"}, {"idx": 5, "name": "乙", "caption": "", "media": "k2"},
                    {"idx": 6, "name": "丙", "caption": "丙說", "media": "k3"}],
          "body_media": ["k1", "k2", "k3"], "images": {"k1": "u1", "k2": "u2", "k3": "u3"}, "meta": {}}
    cw, r = sd.cut_workspace(sp)
    assert cw == [] and r["items"] == sp["items"][:4] and r["body_media"] == ["k1"] and r["images"] == {"k1": "u1"}, (cw, r)
    assert [x["media"] for x in r["pairs"]] == ["k1"] and r["spare"] == (2, 0) and len(sp["items"]) == 8, r
    assert [b["text"] for b in sd.split_citations(r)[0]["blocks"]] == [R1] and sd.cut_workspace(r) == ([], r)
    rep = {"warnings": []}
    sd.submit_parsed(sp, rep, True)
    assert rep["todo"] == ["有 2 張備選圖沒有上傳"] and rep["citations"] == 1 and [x["media"] for x in rep["images"]] == ["k1"], rep
    assert not any("範圍裡有" in x or "備選" in x for x in rep["warnings"]), rep["warnings"]
    # Without the heading nothing changes, and a sentence that starts with the words is not the heading
    plain = mk([("p", "正文"), ("p", "參考資料"), ("p", R1), ("p", "圖片備選的做法，是編輯部多年來的習慣之一。")])
    assert sd.cut_spare(plain) is plain
    rep = {"warnings": []}
    sd.submit_parsed(plain, rep, True)
    assert "todo" not in rep, rep
    # The section ends at the next known one: a dropdown note, a lookalike heading, references written after it; a working-area heading
    # starts its own rule. Other text under the heading is left out and counted
    for tail in ([("p", "（下拉註1）說明")], [("p", "延伸閱讀"), ("p", "某篇")], [("h3", "下一個小標"), ("p", "正文二")]):
        left = sd.cut_spare(mk([("p", "正文"), ("p", "圖片備選"), ("p", "挑一張就好")] + tail))
        assert left["items"] == [("p", "正文")] + tail and left["spare"] == (0, 1), got
    cw, r = sd.cut_workspace(mk([("p", "正文"), ("p", "圖片備選："), ("p", "挑一張就好"), ("p", "參考資料"), ("p", R1), ("p", "關鍵字"), ("p", "鯨豚")]))
    assert r["items"] == [("p", "正文"), ("p", "參考資料"), ("p", R1)] and "「關鍵字」以下" in cw[0], (r["items"], cw)
    rep = {"warnings": []}
    sd.submit_parsed(mk([("p", "正文"), ("p", "圖片備選"), ("p", "挑一張就好")]), rep, True)
    assert "「圖片備選」底下的 1 段文字沒放進草稿，要用請自己貼進後台" in rep["warnings"] and "todo" not in rep, rep
    # The same through the two parsers. Google Doc with a title label, then without one (the loose parse, where the paragraph under an image
    # is its caption: the heading must not be taken for it)
    q = parse_gdoc(doc_of([p("標題：測試"), p("正文"), p("", img="k1"), p("參考資料"), p(R1), p("圖片備選："), p("", img="k2")]), "t.l", "20260911")
    cut = sd.cut_workspace(q)[1]
    assert cut["items"] == [("p", "正文"), ("p", "【圖片】20260911連結_1"), ("p", "參考資料"), ("p", R1)] and cut["spare"] == (1, 0), cut
    q = parse_gdoc(doc_of([p("測試標題"), p("這是一段夠長的正文，描述事情的經過與結果。"), p("", img="k1"), p("圖片備選："), p("", img="k2")]),
                   "t.l", "20260911")
    cut = sd.cut_workspace(q)[1]
    assert cut["body_media"] == ["k1"] and cut["spare"] == (1, 0) and [x["caption"] for x in cut["pairs"]] == [""], cut
    # .docx: the spare picture has no 【圖片】 line; it must not leave the marked body picture unpaired
    w = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    ns = (w + ' xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
          ' xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"')
    wp = lambda t, style="", rid="": "<w:p>%s<w:r>%s<w:t>%s</w:t></w:r></w:p>" % (
        style and '<w:pPr><w:pStyle w:val="%s"/></w:pPr>' % style, rid and '<a:blip r:embed="%s"/>' % rid, t)
    xml_body = "".join([wp("測試標題", "Heading2"), wp("正文"), wp("", rid="r1"), wp("【圖片】甲"), wp("參考資料"), wp(R1),
                    wp("圖片備選："), wp("", rid="r2")])
    blob = io.BytesIO()
    with zipfile.ZipFile(blob, "w") as z:
        z.writestr("word/document.xml", "<w:document %s><w:body>%s</w:body></w:document>" % (ns, xml_body))
        z.writestr("word/styles.xml", '<w:styles %s><w:style w:styleId="Heading2"><w:name w:val="heading 2"/></w:style></w:styles>' % w)
        z.writestr("word/_rels/document.xml.rels", '<Relationships><Relationship Id="r1" Target="media/a.png"/>'
                                                   '<Relationship Id="r2" Target="media/b.png"/></Relationships>')
    d = sd.parse_docx(blob)
    assert d["items"] == [("p", "正文"), ("p", "【圖片】甲"), ("p", "參考資料"), ("p", R1)] and d["spare"] == (1, 0), d
    assert d["body_media"] == ["word/media/a.png"] and [x["media"] for x in d["pairs"]] == ["word/media/a.png"], d
    # The docx path has no spans: the field gets the text only
    docx = mk([("p", "正文"), ("h2", "參考資料"), ("list", "甲 https://example.com/a"), ("list", "乙")])
    c, cw, r = sd.split_citations(docx)
    assert [b["text"] for b in c["blocks"]] == ["甲 https://example.com/a", "乙"] and c["entityMap"] == {} and r["items"] == [("p", "正文")] and r["spans"] == {}, (c, r)
    rep = {"warnings": []}
    sd.submit_parsed(docx, rep, True)
    assert rep["citations"] == 2 and rep["blocks"] == {"unstyled": 1}, rep
    # Images are found through the pairs, not through their text: a marker-less pair stays in the body, plain text that starts with 【圖片】 is just text
    pr = mk([("p", "正文"), ("h3", "參考資料"), ("list", "甲"), ("p", "圖A"), ("p", "說明圖"), ("p", "【圖片】純文字")],
            [{"idx": 3, "name": "圖A", "caption": "說明圖", "media": None}])
    c, cw, r = sd.split_citations(pr)
    assert [b["text"] for b in c["blocks"]] == ["甲", "【圖片】純文字"] and r["items"] == [("p", "正文"), ("p", "圖A"), ("p", "說明圖")], (c, r["items"])
    assert r["pairs"] == [{"idx": 1, "name": "圖A", "caption": "說明圖", "media": None}] and pr["pairs"][0]["idx"] == 3, r["pairs"]
    assert cw[0] == "「參考資料」範圍裡有 1 張圖或表格，留在正文，請核對位置", cw
    # A table and an image in the range stay in the body, a dropdown note ends the range (it and what follows stay), and the image pair follows its item
    q = refs([p("正文"), para(run("參考資料"), style="HEADING_2"), bp(run("甲")), {"table": {}}, p("", img="k1"), p("檔名：圖\v圖說：說"), bp(run("乙")),
              p("（下拉註1）說明 "), bp(run("丙"))])
    c, cw, r = sd.split_citations(q)
    assert [b["text"] for b in c["blocks"]] == ["甲", "乙"], c["blocks"]
    assert r["items"] == [("p", "正文"), ("table", "[表格：請人工處理]"), ("p", "【圖片】圖"), ("p", "【圖說】說"), ("p", "（下拉註1）說明"), ("list", "丙")], r["items"]
    assert r["pairs"][0]["idx"] == 2 and "「參考資料」範圍裡有 2 張圖或表格，留在正文，請核對位置" in cw, (r["pairs"], cw)
    # After the cut the body can end with an image: the empty paragraph rule still applies
    q = refs([p("正文"), p("", img="k1"), p("檔名：圖\v圖說：說"), para(run("參考資料"), style="HEADING_2"), bp(run("甲"))])
    c, cw, r = sd.split_citations(q)
    assert r["pairs"][0]["idx"] == 1 and [k for k, _ in r["items"]] == ["p", "p", "p"], r["items"]
    assert [b["type"] for b in sd.build_content(r["items"], {1: (pic, "說")}, r["spans"])["blocks"]] == ["unstyled", "atomic", "unstyled"]
    # No references: nothing changes, no citations in the report
    c, cw, r = sd.split_citations(v)                  # the reader-friendly fixture has a references heading with one list item
    assert [b["text"] for b in c["blocks"]] == ["某來源"] and r["items"][-1] == ("p", "最後一段。") and r["pairs"][2]["idx"] == 6 and len(v["items"]) == 11, (c, r["items"])
    for fx in (g, h, e, f):
        before = (list(fx["items"]), dict(fx["spans"]), [dict(x) for x in fx["pairs"]])
        c, cw, r = sd.split_citations(fx)
        assert c is None and cw == [] and r is fx and (fx["items"], fx["spans"], fx["pairs"]) == before
    rep = {"warnings": []}
    sd.submit_parsed(g, rep, True)
    assert "citations" not in rep, rep
    # Dropdowns: a note paragraph starting with （下拉註N） becomes the dropdown of the underlined word that ends right before the same marker in the body.
    # As in real Google Docs, link runs carry underline too (lk); they are never anchors. Warning lists are compared whole
    ul = lambda t, **st: run(t, underline=True, **st)
    lk = lambda t, url, **st: run(t, underline=True, link=gl(url), **st)
    es = "https://example.com/?x=1&y=2"
    NOANCHOR = "「（下拉註%d）」前面找不到加底線的錨點字，標記與說明留在正文；要做成下拉，請在 Google 文件把錨點字加底線"
    q = refs([para(run("前文"), ul("錨點甲"), run("（ 下拉註 1 ）後文"), ul("錨二"), run("(下拉註２) 結尾。")),
              para(run("（下拉註1）"), run("說明"), lk("連結", A), run("斜", italic=True)), para(run("(下拉註 2)"), run("：乙說明"))])
    r, aw = sd.extract_annotations(q)
    assert r["items"] == [("p", "前文錨點甲後文錨二 結尾。")] and len(q["items"]) == 3, r["items"]
    assert [(s, e, k) for s, e, k, _ in r["spans"][0]] == [(2, 5, "annotation"), (7, 9, "annotation")], r["spans"]
    d1, d2 = r["spans"][0][0][3], r["spans"][0][1][3]
    assert d1["bodyHTML"] == '<p>說明<a target="_blank" href="https://example.com/a">連結</a><em>斜</em></p>', d1["bodyHTML"]
    assert d1["bodyEscapedHTML"] == ("&lt;p&gt;說明&lt;a target=&quot;_blank&quot; href=&quot;https://example.com/a&quot;&gt;連結&lt;/a&gt;"
                                     "&lt;em&gt;斜&lt;/em&gt;&lt;/p&gt;"), d1["bodyEscapedHTML"]
    raw = d1["rawContentState"]
    assert raw["entityMap"] == {"0": {"type": "LINK", "mutability": "MUTABLE", "data": {"url": A}}}, raw["entityMap"]
    assert [(b["type"], b["text"], b["inlineStyleRanges"], b["entityRanges"]) for b in raw["blocks"]] == [
        ("unstyled", "說明連結斜", [{"offset": 4, "length": 1, "style": "ITALIC"}], [{"key": 0, "offset": 2, "length": 2}])], raw["blocks"]
    assert d2["bodyHTML"] == "<p>：乙說明</p>" and d2["bodyEscapedHTML"] == "&lt;p&gt;：乙說明&lt;/p&gt;" and d2["rawContentState"]["entityMap"] == {}, d2
    assert aw == ["草稿搬了 2 個下拉"], aw
    c = sd.build_content(r["items"], {}, r["spans"])
    assert [(k, x["type"]) for k, x in c["entityMap"].items()] == [("0", "ANNOTATION"), ("1", "ANNOTATION")] and c["entityMap"]["0"]["mutability"] == "MUTABLE", c["entityMap"]
    assert c["entityMap"]["0"]["data"] == d1 and c["blocks"][0]["entityRanges"] == [{"key": 0, "offset": 2, "length": 3}, {"key": 1, "offset": 7, "length": 2}], c["blocks"]
    assert not any("underline" in str(x) for x in c["blocks"]), c["blocks"]                  # the underline never reaches the draft
    gone = "".join(["（ 下拉註 1 ）", "(下拉註２)", "（下拉註1）", "(下拉註 2)"])               # nothing lost: body + dropdown texts + the removed markers
    keep = r["items"][0][1] + raw["blocks"][0]["text"] + d2["rawContentState"]["blocks"][0]["text"] + gone
    src = "前文錨點甲（ 下拉註 1 ）後文錨二(下拉註２) 結尾。" + "（下拉註1）說明連結斜" + "(下拉註 2)：乙說明"
    assert sorted("".join(keep.split())) == sorted("".join(src.split())), keep
    # Link text is never an anchor, even though Docs underlines it: marker and note stay, the link stays
    q = refs([para(run("前"), lk("連", A), run("（下拉註1）")), para(run("（下拉註1）說明"))])
    r, aw = sd.extract_annotations(q)
    assert r["items"] == q["items"] and r["spans"] == {0: [(1, 2, "link", A)]} and aw == [NOANCHOR % 1], (r["spans"], aw)
    q = refs([para(ul("甲"), lk("連", A), ul("乙"), run("（下拉註1）")), para(run("（下拉註1）說明"))])      # underlined words either side of a link stay two pieces
    r, aw = sd.extract_annotations(q)
    assert r["items"] == [("p", "甲連乙")] and [(s, e, k) for s, e, k, _ in r["spans"][0]] == [(1, 2, "link"), (2, 3, "annotation")] and aw == ["草稿搬了 1 個下拉"], (r["spans"], aw)
    # An underline that overlaps a link (not made by the parser, but cut out all the same): only the part after the link is the anchor
    dx = {"items": [("p", "前連錨（下拉註1）"), ("p", "（下拉註1）說明")], "spans": {0: [(1, 2, "link", A), (1, 3, "underline", True)]}, "pairs": []}
    r, aw = sd.extract_annotations(dx)
    assert r["items"] == [("p", "前連錨")] and [(s, e, k) for s, e, k, _ in r["spans"][0]] == [(1, 2, "link"), (2, 3, "annotation")], r["spans"]
    assert aw == ["草稿搬了 1 個下拉"], aw
    # Other ways of writing a dropdown stay as written and are reported in one line with up to three distinct examples; the form
    # that is read (下拉註N) is not counted, even when it has no note
    dx = {"items": [("p", "甲（下拉1）乙"), ("p", "丙(下拉)丁、己（下拉1）"), ("p", "戊（下拉：說明文字很長很長的一段）"), ("p", "庚（下拉註2）")],
          "spans": {}, "pairs": []}
    r, aw = sd.extract_annotations(dx)
    assert r["items"] == dx["items"] and aw[-1] == ("4 處下拉標記工具認不得（只認「（下拉註1）」這種寫法，說明另起一段），照原文留在正文，"
                                                   "請到後台做成下拉：「（下拉1）」「(下拉)」「（下拉：說明文字很長很長的」"), aw
    # No anchor (the word is not underlined), no note paragraph, a note nobody points at: marker and note stay in the body, and the report says how to fix it
    q = refs([para(run("前文錨"), run("（下拉註2）後")), para(run("（下拉註2）說明"))])
    r, aw = sd.extract_annotations(q)
    assert r["items"] == q["items"] and r["spans"] == {} and aw == [NOANCHOR % 2], (r["items"], aw)
    q = refs([para(ul("錨"), run("（下拉註3）")), para(run("（下拉註4）說明"))])
    r, aw = sd.extract_annotations(q)
    assert r["items"] == [("p", "錨（下拉註3）"), ("p", "（下拉註4）說明")] and aw == [
        "「（下拉註3）」找不到說明段（開頭是同一個標記的段落），標記留在正文",
        "「（下拉註4）」的說明段在正文找不到對應的標記（前面要有加底線的錨點字），說明段留在正文"], (r["items"], aw)
    q = refs([para(ul("錨"), run("（下拉註5）")), para(run("（下拉註５）")), para(run("（下拉註5）"))])      # notes with nothing after the marker: reported once, no second "no note" report
    r, aw = sd.extract_annotations(q)
    assert r["items"] == q["items"] and aw == ["「（下拉註5）」那一段只有標記、沒有說明文字，照原樣留在正文"], aw
    # An underline that runs over another marker has no clear anchor: both stay
    q = refs([para(ul("甲（下拉註1）乙"), run("（下拉註2）")), para(run("（下拉註1）一")), para(run("（下拉註2）二"))])
    r, aw = sd.extract_annotations(q)
    assert r["items"] == q["items"] and r["spans"] == {} and aw == [NOANCHOR % 1,
        "「（下拉註2）」前面的底線範圍包含另一個標記，認不出錨點字，標記與說明留在正文；請只把錨點字加底線"], aw
    # The same number twice: the first note and the anchored marker are used, the others stay; the reports come after pairing
    q = refs([para(ul("甲"), run("（下拉註1）"), ul("乙"), run("（下拉註1）")), para(run("（下拉註1）第一")), para(run("（下拉註1）第二"))])
    r, aw = sd.extract_annotations(q)
    assert r["items"] == [("p", "甲乙（下拉註1）"), ("p", "（下拉註1）第二")] and r["spans"][0][0][3]["bodyHTML"] == "<p>第一</p>", r["items"]
    assert aw == ["「（下拉註1）」的標記不只一個，只做成一個下拉，其餘標記留在正文", "「（下拉註1）」的說明段不只一段，用第一段有說明文字的，其餘留在正文", "草稿搬了 1 個下拉"], aw
    q = refs([para(run("無底線"), run("（下拉註1）"), ul("乙"), run("（下拉註1）")), para(run("（下拉註1）說明"))])      # the first marker has no anchor, the second does: no "no anchor" report
    r, aw = sd.extract_annotations(q)
    assert r["items"] == [("p", "無底線（下拉註1）乙")] and [(s, e, k) for s, e, k, _ in r["spans"][0]] == [(9, 10, "annotation")], (r["items"], r["spans"])
    assert aw == ["「（下拉註1）」的標記不只一個，只做成一個下拉，其餘標記留在正文", "草稿搬了 1 個下拉"], aw
    q = refs([para(ul("錨"), run("（下拉註1）")), para(run("（下拉註1）")), para(run("（下拉註1）說明"))])      # an empty note before a real one: the real one is used and the empty one is reported
    r, aw = sd.extract_annotations(q)
    assert r["items"] == [("p", "錨"), ("p", "（下拉註1）")] and r["spans"][0][0][3]["bodyHTML"] == "<p>說明</p>", (r["items"], r["spans"])
    assert aw == ["「（下拉註1）」的說明段不只一段，用第一段有說明文字的，其餘留在正文", "草稿搬了 1 個下拉"], aw
    # Styled text right after the marker keeps its place; a note that is all italic keeps its italic; escaping of text and href; the editor's escape for the second copy
    q = refs([para(ul("錨"), run("（下拉註1）"), run("斜", italic=True), lk("連", B)), para(run("（下拉註1）整段斜", italic=True))])
    r, aw = sd.extract_annotations(q)
    assert r["items"] == [("p", "錨斜連")] and [(s, e, k) for s, e, k, _ in r["spans"][0]] == [(0, 1, "annotation"), (1, 2, "italic"), (2, 3, "link")], r["spans"]
    assert r["spans"][0][2][3] == B and r["spans"][0][0][3]["bodyHTML"] == "<p><em>整段斜</em></p>", r["spans"]
    assert r["spans"][0][0][3]["rawContentState"]["blocks"][0]["inlineStyleRanges"] == [{"offset": 0, "length": 3, "style": "ITALIC"}], r["spans"]
    assert aw == ["草稿搬了 1 個下拉"], aw
    q = refs([para(ul("甲"), run("（下拉註1）"), ul("乙"), run("（下拉註2）")),
              para(run("（下拉註1）a & b <i> \"q\" 'x'")), para(run("（下拉註2）看"), lk("頁", es))])
    r, aw = sd.extract_annotations(q)
    e1, e2 = r["spans"][0][0][3], r["spans"][0][1][3]
    assert e1["bodyHTML"] == "<p>a &amp; b &lt;i&gt; &quot;q&quot; &#39;x&#39;</p>", e1["bodyHTML"]
    assert e1["bodyEscapedHTML"] == "&lt;p&gt;a &amp;amp; b &amp;lt;i&amp;gt; &amp;quot;q&amp;quot; &amp;#39;x&amp;#39;&lt;/p&gt;", e1["bodyEscapedHTML"]
    assert e1["rawContentState"]["blocks"][0]["text"] == "a & b <i> \"q\" 'x'", e1["rawContentState"]               # the raw state keeps the text as typed
    assert e2["bodyHTML"] == '<p>看<a target="_blank" href="https://example.com/?x=1&amp;y=2">頁</a></p>', e2["bodyHTML"]
    assert e2["rawContentState"]["entityMap"]["0"]["data"] == {"url": es} and aw == ["草稿搬了 2 個下拉"], (e2["rawContentState"]["entityMap"], aw)
    # Text after the note stays in the body; the note leaves; image pairs follow the shorter body
    q = refs([para(ul("錨"), run("（下拉註1）")), para(run("（下拉註1）說明")), p("後面正文")])
    r, aw = sd.extract_annotations(q)
    assert r["items"] == [("p", "錨"), ("p", "後面正文")], r["items"]
    q = refs([para(ul("錨"), run("（下拉註1）")), para(run("（下拉註1）說明")), p("", img="k1"), p("檔名：圖\v圖說：說")])
    r, aw = sd.extract_annotations(q)
    assert q["pairs"][0]["idx"] == 2 and r["pairs"][0]["idx"] == 1, (q["pairs"], r["pairs"])
    assert r["items"] == [("p", "錨"), ("p", "【圖片】圖"), ("p", "【圖說】說")], r["items"]
    # A marker removed next to an anchor never takes the anchor with it
    assert sd._cut("abcdef", [(1, 3, "annotation", {})], 2, 4, []) == ("abef", [(1, 2, "annotation", {})])
    # The references range ends at a note paragraph (it is taken out afterwards), so the text after the note is not swallowed by the list
    q = refs([para(ul("錨"), run("（下拉註1）")), para(run("參考資料"), style="HEADING_2"), bp(lk("某報告", A)),
              para(run("（下拉註1）說明")), p("後面正文")])
    c, cw, r2 = sd.split_citations(q)
    r3, aw = sd.extract_annotations(r2)
    assert [b["text"] for b in c["blocks"]] == ["某報告"] and r3["items"] == [("p", "錨"), ("p", "後面正文")] and aw == ["草稿搬了 1 個下拉"], (c, r3["items"])
    rep = {"warnings": []}
    sd.submit_parsed(q, rep, True)
    assert rep["citations"] == 1 and rep["blocks"] == {"unstyled": 2} and "草稿搬了 1 個下拉" in rep["warnings"], rep
    # Without dropdowns the draft is what it was: same items, spans, pairs and no warnings; underline alone leaves nothing behind; the docx path is untouched
    for fx in (g, h, v, e, f):
        r, aw = sd.extract_annotations(fx)
        assert (r["items"], r["spans"], r["pairs"]) == (fx["items"], fx["spans"], fx["pairs"]) and aw == [], aw
    r, aw = sd.extract_annotations(refs([para(run("只有"), ul("底線"), run("而已"))]))
    assert r["items"] == [("p", "只有底線而已")] and r["spans"] == {} and aw == [], (r["spans"], aw)
    dx = {"items": [("p", "（下拉註1）說明")], "pairs": []}
    assert sd.extract_annotations(dx) == (dx, [])
    empty = {"tabs": [{"tabProperties": {"tabId": "t.z", "title": "空"},      # no text at all: still no guessing
                       "documentTab": {"body": {"content": [p("")]}, "inlineObjects": {}}}]}
    assert parse_gdoc(empty, "t.z")["title"] is None
    for bad in ("https://docs.google.com/document/d/abc/edit", "https://example.com/x"):
        try:
            parse_url(bad)
            raise AssertionError("該擋沒擋：" + bad)
        except RuntimeError:
            pass
    assert parse_url("https://docs.google.com/document/d/abc_1/edit?tab=t.k9") == ("abc_1", "t.k9")
    assert title_candidates(["1.甲（原標）2.乙", "3.丙"]) == ["甲", "乙", "丙"]
    # The shell passes only the access token and authorized account; without a token nothing is read (no service-account fallback).
    # Before reading, the folder check runs upward (fake Drive and Docs): documents in the submission folder pass, ones outside are blocked without calling Docs; for an unreadable document the authorized account is printed
    import httpx
    names = ("GDOC_ACCESS_TOKEN", "GDOC_ACCOUNT")
    saved_env, saved_get, calls = {k: os.environ.get(k) for k in names}, httpx.get, []
    tree = {"IN": ["SUB"], "SUB": [SUBMISSION_FOLDER], "OUT": ["OTHER"], "OTHER": [], "TWO": ["HIDDEN", "SUB"],
            "LOOP": ["LA"], "LA": ["LB"], "LB": ["LA"], "DENIED": None, "EXPIRED": None,
            "INPROJ": ["PROJ"], "PROJ": ["SERIES"], "SERIES": [REPORT_FOLDER]}      # a document in 1-13's project folder (spec 021)

    class Resp:
        def __init__(self, status, body=None):
            self.status_code, self.body = status, body or {}

        def json(self):
            return self.body

        def raise_for_status(self):
            if self.status_code >= 400:
                raise RuntimeError("HTTP %d" % self.status_code)

    def fake_get(url, params=None, headers=None, **kw):
        calls.append((url, params, headers["Authorization"]))
        name = url.rsplit("/", 1)[1]
        if url.startswith(DRIVE):
            assert params == {"fields": "id,name,parents", "supportsAllDrives": "true"}, params
            if name == "DENIED":
                return Resp(403)
            if name == "EXPIRED":
                return Resp(401)
            return Resp(200, {"id": name, "name": "N" + name, "parents": tree[name]}) if name in tree else Resp(404)
        return Resp(200, {"title": "交稿區裡的稿", "documentId": name})
    try:
        httpx.get = fake_get
        os.environ.pop("GDOC_ACCESS_TOKEN", None)
        try:
            M.fetch("https://docs.google.com/document/d/IN/edit?tab=t.k9")
            raise AssertionError("沒有權杖卻去讀了")
        except RuntimeError as e:
            assert str(e) == NO_TOKEN and not calls, (str(e), calls)
        os.environ.update(GDOC_ACCESS_TOKEN="權杖", GDOC_ACCOUNT="reporter@e-info.example")
        url = "https://docs.google.com/document/d/%s/edit?tab=t.k9"
        assert M.fetch(url % "IN") == ({"title": "交稿區裡的稿", "documentId": "IN"}, "t.k9", (["NSUB"], "NIN"))
        assert [c[0].rsplit("/", 1)[1] for c in calls] == ["IN", "SUB", "IN"] and calls[-1][0] == DOCS + "IN", calls
        assert all(c[2] == "Bearer 權杖" for c in calls), calls
        assert M.fetch(url % "TWO")[0]["documentId"] == "TWO"          # two parent folders, one of which cannot be seen
        assert M.fetch(url % "INPROJ")[2] == ([], "NINPROJ")            # under 1/報導 outside 1-1: read, but no folder chain for spec 019
        for bad, want in (("OUT", "不在「1/報導」底下"), ("LOOP", "不在「1/報導」底下"),
                          ("NOPE", "reporter@e-info.example"), ("DENIED", "403"), ("EXPIRED", "gdoc_login")):
            calls.clear()
            try:
                M.fetch(url % bad)
                raise AssertionError("該擋沒擋：" + bad)
            except RuntimeError as e:
                assert want in str(e), (bad, str(e))
            assert not any(c[0].startswith(DOCS) for c in calls), "擋下的文件不該讀內容：" + bad
        assert len(calls) == 1, calls                                 # 401: stops at the first call
    finally:
        httpx.get = saved_get
        for k, v in saved_env.items():
            os.environ.pop(k, None)
            if v is not None:
                os.environ[k] = v
    _selfcheck_template_v2()
    _selfcheck_originals_choice()
    _selfcheck_hero_choice()
    _selfcheck_byline_plan()
    print("ok")


def _selfcheck_byline_plan():
    """spec 019: every row of the mapping, plus the odd folder and document names seen in the submission folder; then the byline
    at the top of the body: the folder's person, someone else, only the body, only the folder, and the ways it is written."""
    def plan(chain, doc, line=None, column=False):
        r = byline_plan(chain, doc, line, column)
        return r and (r["section"], r["categories"], r["people"])
    tw = ("時事新聞", ["台灣新聞"])
    assert plan(["1_台灣新聞", "2026_小明交稿區"], "稿") == tw + ([("reporters", "小明")],)
    assert plan(["1_台灣新聞", "大華交稿區(內部)", "子資料夾"], "稿") == tw + ([("reporters", "大華")],)
    assert plan(["1_台灣新聞", "編輯交稿區"], "2026年3月_小美交稿區") == tw + ([("reporters", "小美")],)
    assert plan(["1_台灣新聞", "編輯交稿區"], "2026小芳") == tw + ([("reporters", "小芳")],)
    assert plan(["1_台灣新聞", "外稿交稿區"], "2026志明") == tw + ([("stringers", "志明")],)
    assert plan(["1_台灣新聞", "交稿存檔區"], "x") == tw + ([],)
    assert plan(["1_台灣新聞", "20260710-巴威颱風"], "x") == tw + ([],)
    assert plan(["1_台灣新聞"], "2026建國") == tw + ([],)
    assert plan(["2_國際新聞"], "2026小芬交稿區") == ("時事新聞", ["國際新聞"], [("translators", "小芬")])
    assert plan(["4_專欄"], "2026花花草草專欄交稿區") == ("專欄", ["花花草草"], [])
    assert plan(["4_專欄"], "2026春嬌") == ("專欄", [], [("writers", "春嬌")])
    r = byline_plan(["1_台灣新聞", "編輯交稿區"], "2026 阿明工讀上稿 & 外電摘錄")
    assert r["people"] == [] and "阿明工讀上稿" in r["notes"][0], r
    assert byline_plan(["5_副刊", "子資料夾"], "2026小玲交稿區") == {"section": "副刊", "categories": [], "people": [], "notes": [],
                                                              "warnings": []}
    assert byline_plan(["7_MCP測試"], "x") is None and byline_plan([], "x") is None

    # 12-11: the byline written at the top of the body goes first
    intl, mine, desk = ["2_國際新聞"], ["1_台灣新聞", "外稿交稿區"], ["1_台灣新聞", "編輯交稿區"]
    # it names the folder's person: its roles win, and every name on it was read, so the line may leave the body
    line = "編譯：王小明；審校：林小芬／環境資訊中心綜合外電"
    r = byline_plan(intl, "2026小芬", line)
    assert (r["people"], r["line"]) == ([("translators", "王小明"), ("reviewers", "林小芬")], line), r
    assert plan(mine, "2026志明", "文：陳志明、李大華")[2] == [("stringers", "陳志明"), ("stringers", "李大華")]   # 文 keeps the folder's field
    # it names someone else (or no one the tool can read): no author at all, and a warning
    for line in ("記者：王小明", "文/某某基金會議題研究員王小明"):
        r = byline_plan(desk, "2026小芳", line)
        assert r["people"] == [] and "line" not in r and r["warnings"] == [
            "內文開頭署名「%s」，跟交稿區的「小芳」對不上，沒有掛作者，請到後台確認" % line], r
    # except in an international-desk document, which gathers other people's translations: the byline as written, no warning
    line = "編譯：王小明；審校：李大華／環境資訊中心綜合外電"
    r = byline_plan(intl, "2026小芬", line)
    assert (r["people"], r["warnings"], r["line"]) == ([("translators", "王小明"), ("reviewers", "李大華")], [], line), r
    r = byline_plan(intl, "2026小芬", "文/某某基金會議題研究員王小明")
    assert (r["people"], r["warnings"]) == ([], []) and "line" not in r and "看不出人名" in r["notes"][0], r
    # only the body (no person in the folder): 文 is 文, an in-house report a reporter's, never 編譯
    assert plan(["1_台灣新聞", "交稿存檔區"], "x", "文／王小明")[2] == [("writers", "王小明")]
    assert plan(intl, "2026 阿明工讀上稿 & 外電摘錄", "作者：王小明（某大學教授）")[2] == [("writers", "王小明")]
    assert plan(intl, "2026小芬", "文：林小芬／環境資訊中心 報導")[2] == [("reporters", "林小芬")]
    r = byline_plan(["5_副刊"], "x", "整理：編輯室；文／黃小美、某某基金會議題研究員王小明")
    assert r["people"] == [("writers", "黃小美")] and "line" not in r and r["notes"] == [      # a name left unattached: the line stays
        "「整理：編輯室」後台沒有對應的作者欄位，沒有掛", "內文署名「某某基金會議題研究員王小明」看不出人名，沒有掛"], r
    # only the folder: nothing signed, the template's stand-in left as it was, or an outlet alone; the line stays
    assert plan(mine, "2026志明", "文：某某（假名，請改成記者姓名）") == tw + ([("stringers", "志明")],)
    assert "line" not in byline_plan(mine, "2026志明", "文：某某（假名，請改成記者姓名）")
    r = byline_plan(intl, "2026小芬", "稿源：Mongabay")
    assert r["people"] == [("translators", "小芬"), ("sources", "Mongabay")] and "line" not in r, r
    # a column kept in an international-desk document: 專欄 and its writer, not the document's owner
    r = byline_plan(intl, "2026小芬", "文／楊小妮；審校：李大華", column=True)
    assert (r["section"], r["categories"], r["people"], r["warnings"]) == ("專欄", [], [("writers", "楊小妮"), ("reviewers", "李大華")], []), r
    assert r["line"] == "文／楊小妮；審校：李大華", r
    assert plan(intl, "2026小芬", None, True) == ("專欄", [], []) and plan(mine, "2026志明", None, True) == tw + ([("stringers", "志明")],)

    # how a byline is written: slashes and colons, full or half width, the international desk's order, titles and outlets around names
    for line, want in (
            ("文／王小明", [("文", "王小明")]), ("文/王小明", [("文", "王小明")]), ("文：王小明", [("文", "王小明")]),
            ("文:王小明", [("文", "王小明")]), ("文 ／ 王小明", [("文", "王小明")]), ("撰文／王小明", [("撰文", "王小明")]),
            ("撰稿:王小明", [("撰稿", "王小明")]), ("整理／王小明", [("整理", "王小明")]), ("採訪：王小明", [("採訪", "王小明")]),
            ("編譯/王小明", [("編譯", "王小明")]), ("文／王小明 研究員", [("文", "王小明")]),
            ("文／環境資訊中心 特約記者 王小明", [("特約記者", "王小明")]),
            ("記者：王小明、李大華／環境資訊中心 報導", [("記者", "王小明"), ("記者", "李大華")]),
            ("特約記者：王小明；環境資訊中心 泰國報導", [("特約記者", "王小明")]),
            ("編譯：王小明／審校：李大華／環境資訊中心 綜合外電", [("編譯", "王小明"), ("審校", "李大華")]),
            ("環境資訊中心綜合外電；王小明、陳小美 編譯；李大華審校", [("編譯", "王小明"), ("編譯", "陳小美"), ("審校", "李大華")]),
            ("王小明 編譯；李大華 審校  稿源：Mongabay", [("編譯", "王小明"), ("審校", "李大華"), ("稿源", "Mongabay")]),
            ("轉載自某刊物；作者：Jane Doe（研究員）；王小明 編譯", [("作者", "Jane Doe"), ("編譯", "王小明")]),
            ("外部審校", None), ("記者交稿 （含上圖跟圖說）", None), ("審校：", None), ("編輯紀錄：", None), ("這是第一段，文：不算。", None)):
        assert read_byline(line) == want, (line, read_byline(line))

    # parse_gdoc reads the first byline at the top of the tab (not past an image) and whether the tab says it is a column
    p = lambda t, img=None: {"paragraph": {"paragraphStyle": {"namedStyleType": "NORMAL_TEXT"}, "elements": (
        [{"textRun": {"content": t + "\n", "textStyle": {}}}] if t else []) + (
        [{"inlineObjectElement": {"inlineObjectId": img}}] if img else [])}}
    tab = lambda title, body: {"tabs": [{"tabProperties": {"tabId": "t.x", "title": title}, "documentTab": {"body": {"content": body}}}]}
    head = [p("專欄編輯紀錄："), p("記者交稿 （含上圖跟圖說）"), p("示範標題"), p("文／楊小妮；審校：李大華"), p("第一段。")]
    parsed = parse_gdoc(tab("示範分頁", head), "t.x", "20261211")
    assert (parsed["byline_line"], parsed["column"]) == ("文／楊小妮；審校：李大華", True), parsed["byline_line"]
    parsed = parse_gdoc(tab("外電_示範", [p("示範標題"), p("", img="k1"), p("編譯：王小明")]), "t.x", "20261211")
    assert (parsed["byline_line"], parsed["column"]) == (None, False)
    assert parse_gdoc(tab("專欄_示範", [p("示範標題"), p("第一段。")]), "t.x", "20261211")["column"]

    # submit() hands the plan the tab's byline and moves the plan's warning into the report
    seen, mod = [], vars(M)
    saved = mod["fetch"], sd.submit_parsed
    try:
        mod["fetch"] = lambda url: (tab("稿", [p("示範標題"), p("記者：王小明"), p("第一段。")]), "t.x", (desk, "2026小芳"))
        sd.submit_parsed = lambda parsed, report, dry_run: seen.append(parsed["byline_plan"]) or {"warnings": [], "todo": []}
        out = submit("u", dry_run=True)
        assert seen[0]["people"] == [] and "warnings" not in seen[0] and any("跟交稿區的「小芳」對不上" in w for w in out["warnings"]), (seen, out)
    finally:
        mod["fetch"], sd.submit_parsed = saved

    # submit_parsed takes the byline line out of the body's first paragraph only when every name on it has exactly one author
    line = "文／楊小妮；審校：李大華"
    g = lambda: {"title": "題", "meta": {}, "spans": {}, "body_media": [], "pre_media": [], "zip": None, "pairs": [],
                 "items": [("h3", "示範小標"), ("p", line), ("p", "第一段。")],      # a heading before it does not count
                 "byline_plan": {"section": "專欄", "categories": [], "people": [("writers", "楊小妮"), ("reviewers", "李大華")],
                                 "notes": [], "line": line}}
    rep = sd.submit_parsed(g(), {"warnings": [], "todo": []}, True)
    assert "內文第一段的署名「%s」：作者都掛上時從內文拿掉" % line in rep["byline"]["planned"], rep["byline"]
    import sys
    import types
    fake, old_cms, old_env = types.ModuleType("cms"), sys.modules.get("cms"), sd._load_env
    fake.GQL, fake.LOGIN_WARNING = "http://localhost/graphql", None
    fake.auth_headers, fake.gql_with = (lambda: {}), (lambda headers: fake.gql)
    fake.connect_byline = lambda pid, data, q: None

    def real(authors):
        sent, asked = [], []

        def gql(query, variables=None):
            if "authors(" in query:
                asked.append(query)
                ends = tuple(w["name"]["endsWith"] for w in variables["w"].get("OR", [variables["w"]]))
                return {"authors": [{"id": str(i), "name": n} for i, n in enumerate(authors) if n.endswith(ends)]}
            if "sections(" in query:
                return {"sections": [{"id": "1", "name": "專欄"}]}
            if "createPost" in query:
                sent.append(variables["d"])
            return {"createPost": {"id": "9", "title": "[TEST] 題", "state": "draft"}}
        fake.gql = gql
        try:
            sys.modules["cms"], sd._load_env = fake, lambda: None
            out = sd.submit_parsed(g(), {"warnings": []}, False)
        finally:
            sd._load_env = old_env
            sys.modules.pop("cms", None)
            if old_cms is not None:
                sys.modules["cms"] = old_cms
        return out, [b["text"] for b in sent[0]["content"]["blocks"] if b["text"]], asked
    out, texts, asked = real(["楊小妮", "李大華"])
    assert texts == ["示範小標", "第一段。"] and len(asked) == 1, (texts, asked)      # asked once, before the draft, and reused to connect
    assert out["byline"]["removed"] == ["內文第一段的署名「%s」已從內文拿掉" % line] and "審校：李大華" in out["byline"]["attached"], out["byline"]
    out, texts, asked = real(["楊小妮"])                                        # one name not in the CMS: the line stays
    assert texts == ["示範小標", line, "第一段。"] and "removed" not in out["byline"], (texts, out["byline"])
    assert any("審校 李大華" in t for t in out["todo"]), out["todo"]
    print("byline plan ok")


def _selfcheck_hero_choice():
    """Spec 033: the hero image of a Google Doc comes from the 代表圖 table, else the body's first picture; made-up text and pictures only."""
    txt = lambda t: {"paragraph": {"elements": [{"textRun": {"content": t}}]}}
    img = lambda o: {"paragraph": {"elements": [{"inlineObjectElement": {"inlineObjectId": o}}]}}
    cell = lambda *c: {"tableCells": [{"content": list(c)}]}
    table = lambda *rows: {"table": {"tableRows": list(rows)}}
    dtab = {"body": {"content": [table(cell(txt("編輯紀錄：\n"))), table(cell(txt("代表圖（編輯選，直接貼圖）：\n"), img("o1"), img("o2"))),
                                 table(cell(txt("別的表格\n"), img("o9")))]}}
    assert M._hero_table_objs(dtab) == ["o1", "o2"], M._hero_table_objs(dtab)      # only the 代表圖 table, in order
    assert M._hero_table_objs({"body": {"content": [txt("沒有表格\n")]}}) == []
    P = lambda **k: dict({"hero_gdoc": True, "pre_media": [], "zip": M._Blobs(), "pairs": []}, **k)
    z = M._Blobs({"a.jpg": b"same", "b.jpg": b"same", "c.jpg": b"other"})
    ph = {1: ({"id": "P1"}, ""), 2: ({"id": "P2"}, "")}
    pairs = [{"idx": 1, "media": "c.jpg"}, {"idx": 2, "media": "b.jpg"}]
    # table picture, same bytes as the second body picture (two inline objects): that body Photo, rule = table, extra picture noted
    h, todo, rule = sd.hero_choice(P(zip=z, pre_media=["a.jpg", "c.jpg"], pairs=pairs), ph)
    assert h == {"id": "P2"} and rule == "代表圖表格" and len(todo) == 1 and "還有 1 張" in todo[0], (h, todo, rule)
    # table picture with no counterpart in the body: not guessed, listed as to-do
    h, todo, rule = sd.hero_choice(P(zip=z, pre_media=["a.jpg"], pairs=[pairs[0]]), ph)
    assert h is None and rule is None and "找不到對應" in todo[0], (h, todo, rule)
    # empty table or no table: the body's first picture, and the rule says so
    h, todo, rule = sd.hero_choice(P(zip=z, pairs=pairs), ph)
    assert h == {"id": "P1"} and todo == [] and "內文第一張圖" in rule, (h, todo, rule)
    # the table's picture was not downloaded: no other picture takes its place
    h, todo, rule = sd.hero_choice(P(zip=z, pre_objs=["o1"], pairs=pairs), ph)
    assert h is None and rule is None and "沒有下載成功" in todo[0], (h, todo, rule)
    # no picture anywhere: nothing chosen, no to-do from here (submit_parsed adds the generic line)
    assert sd.hero_choice(P(), {}) == (None, [], None)
    # the same fields reach the draft: heroImage and ogImage are one Photo
    f = sd.hero_fields(h or {"id": "P2"})
    assert f["heroImage"] == f["ogImage"] == {"connect": {"id": "P2"}}, f
    # bytes differ but it is the same picture recompressed (Google may re-encode a paste): spec 032's comparison matches it;
    # another picture, or a file Pillow cannot read, does not
    from io import BytesIO
    from PIL import Image, ImageFilter, ImageOps
    enc = lambda im, **k: (lambda b: (im.save(b, "JPEG", **k), b.getvalue())[1])(BytesIO())

    def smooth(box):        # smooth colour with a little detail, like a photo (the shape tests/test_einfo_submit.py uses)
        g = Image.linear_gradient("L").resize((900, 600))
        return Image.merge("RGB", (g, ImageOps.invert(g).rotate(90).resize((900, 600)),
                                   Image.effect_mandelbrot((900, 600), box, 60))).filter(ImageFilter.GaussianBlur(2))
    ma, mb = smooth((-0.9, -0.4, -0.3, 0.0)), smooth((-1.5, -0.2, -0.9, 0.4))
    zi = M._Blobs({"t.jpg": enc(ma, quality=95), "b.jpg": enc(ma, quality=80), "o.jpg": enc(mb, quality=95), "x.jpg": b"not an image"})
    pp = [{"idx": 1, "media": "o.jpg"}, {"idx": 2, "media": "b.jpg"}]
    h, todo, rule = sd.hero_choice(P(zip=zi, pre_media=["t.jpg"], pairs=pp), ph)
    assert h == {"id": "P2"} and rule == "代表圖表格" and todo == [], (h, todo, rule)
    h, todo, rule = sd.hero_choice(P(zip=zi, pre_media=["t.jpg"], pairs=[pp[0]]), ph)
    assert h is None and "找不到對應" in todo[0], (h, todo)
    h, todo, rule = sd.hero_choice(P(zip=zi, pre_media=["x.jpg"], pairs=pp), ph)
    assert h is None and "找不到對應" in todo[0], (h, todo)
    # a .docx (no hero_gdoc) never falls back to the body's first picture
    assert sd.hero_choice({"pre_media": [], "pairs": pairs}, ph) == (None, [], None)
    # a dry run lists the body's pictures only: the table picture is downloaded for a real run, not reported as an image of the draft
    run = lambda t: {"textRun": {"content": t, "textStyle": {}}}
    par = lambda *e: {"paragraph": {"paragraphStyle": {"namedStyleType": "NORMAL_TEXT"}, "elements": [x if isinstance(x, dict) else run(x) for x in e] + [run("\n")]}}
    io_ = lambda o: {"inlineObjectElement": {"inlineObjectId": o}}
    obj = lambda u: {"inlineObjectProperties": {"embeddedObject": {"imageProperties": {"contentUri": u}}}}
    hero_tab = {"table": {"tableRows": [{"tableCells": [{"content": [par("代表圖（編輯選，直接貼圖）：", io_("h1"))]}]}]}}
    body = [hero_tab, par("標題："), par("示範標題"), par("第一段。"), par(io_("o1")), par("檔名：甲圖"), par("圖說：甲說明。攝影：某某")]
    doc = {"tabs": [{"tabProperties": {"tabId": "t.1", "title": "示範"}, "documentTab": {"body": {"content": body},
           "inlineObjects": {"h1": obj("https://example.com/h1"), "o1": obj("https://example.com/o1")}}}]}
    g = parse_gdoc(doc, "t.1", "20261201")
    assert g["pre_objs"] == ["h1"] and set(g["images"]) == {"h1", "o1"}, (g["pre_objs"], g["images"])     # both are downloaded
    rep = sd.submit_parsed(sd.cut_workspace(g)[1], {"warnings": [], "todo": [], "images": []}, True)
    assert [i["media"] for i in rep["images"]] == ["o1"], rep["images"]


def _selfcheck_originals_choice():
    """submit() without the Drive download permission stops before any draft; doc_images=True goes on with the doc's copies; spec 016."""
    import types
    p = lambda t, img=None: {"paragraph": {"paragraphStyle": {"namedStyleType": "NORMAL_TEXT"}, "elements": (
        [{"textRun": {"content": t + "\n", "textStyle": {}}}] if t else []) + (
        [{"inlineObjectElement": {"inlineObjectId": img}}] if img else [])}}
    link = "https://lh3.google.com/u/0/d/ABCDEFGHIJKLMNOPQRST=w2048-h1365"
    obj = {"inlineObjectProperties": {"embeddedObject": {"imageProperties": {"contentUri": "https://x.invalid/c", "sourceUri": link}}}}
    head = [p("標題："), p("1.主標甲（原標）"), p("第一段。")]
    tab = lambda body, objs: {"tabs": [{"tabProperties": {"tabId": "t.x", "title": "0831 測試"},
                                        "documentTab": {"body": {"content": body}, "inlineObjects": objs}}]}
    with_img = tab(head + [p("", img="kix.a"), p("【圖說】甲。")], {"kix.a": obj, "kix.b": {}})
    # sourceUri is kept per image, only where the doc has one (the strict layout and the loose one)
    assert parse_gdoc(with_img, "t.x", "20260911")["sources"] == {"kix.a": link}
    loose = tab([p("主標", img=None), p("", img="k8"), p("下一段。")], {"k8": obj})
    loose["tabs"][0]["documentTab"]["body"]["content"][0]["paragraph"]["elements"][0]["textRun"]["textStyle"] = {"bold": True}
    assert parse_gdoc(loose, "t.x", "20260911")["sources"] == {"k8": link}
    assert parse_gdoc(tab(head, {}), "t.x", "20260911")["sources"] == {}
    # Drive folders linked anywhere in the tab, as a link or as pasted text, each once; a folder link on an annotation line is
    # not reported as a link the draft lost (it is for the originals search)
    fid, fid2 = "1t4mxW2P5hcWiMrjnJKjU8NTSFB0C-abc", "1AbCdEfGhIjKlMnOpQrStUvWxYz-123"
    run = lambda t, url=None: {"textRun": {"content": t, "textStyle": {"link": {"url": url}} if url else {}}}
    folder_line = {"paragraph": {"paragraphStyle": {"namedStyleType": "NORMAL_TEXT"}, "elements": [
        run("照片資料夾："), run("https://drive.google.com/drive/folders/%s?usp=sharing" % fid,
                              "https://drive.google.com/drive/folders/%s?usp=sharing" % fid), run("／特約記者某某\n")]}}
    hidden = {"paragraph": {"paragraphStyle": {"namedStyleType": "NORMAL_TEXT"}, "elements": [
        run("照片："), run("點這裡", "https://drive.google.com/drive/u/1/folders/%s" % fid2), run("\n")]}}
    loose_f = tab([p("主標"), folder_line, hidden, p("第一段比較長，是正文，不是標題底下的短句。"), p("", img="k8"), p("下一段。")], {"k8": obj})
    pf = parse_gdoc(loose_f, "t.x", "20260911")
    assert pf["folders"] == [fid, fid2] and not any("連結不帶" in w for w in pf["warnings"]), (pf["folders"], pf["warnings"])
    assert parse_gdoc(with_img, "t.x", "20260911")["folders"] == []
    calls, mod = [], vars(M)
    saved = {k: mod[k] for k in ("fetch", "load_images")} | {"swap": gdoc_originals.swap, "submit_parsed": sd.submit_parsed,
                                                            "load_env": sd._load_env, "cms": sys.modules.get("cms")}
    env = {k: os.environ.get(k) for k in ("GDOC_ACCESS_TOKEN", "GDOC_SCOPES")}
    fake_cms = types.ModuleType("cms")
    fake_cms.auth_headers = lambda: calls.append("login") or {}         # a real run checks the CMS login before any download

    def fake_load(parsed):
        calls.append("load")
        parsed["zip"]["kix.a.jpg"] = b"x"

    def fake_submit_parsed(parsed, report, dry_run):
        calls.append("dry" if dry_run else "draft")
        report["warnings"], report["todo"] = [], []         # the real one returns the report it was given, timings and all
        return report
    try:
        mod["load_images"], sd.submit_parsed = fake_load, fake_submit_parsed
        sd._load_env, sys.modules["cms"] = (lambda: None), fake_cms
        gdoc_originals.swap = lambda *a: calls.append("swap") or a[4].update({"下載原檔並壓縮": 0.2}) or ["改用原檔"]   # a[4]: timings
        os.environ["GDOC_ACCESS_TOKEN"] = "t"
        for name, doc_ in (("with images", with_img), ("no images", tab(head, {}))):
            mod["fetch"] = lambda url, d=doc_: (d, "t.x", (["7_MCP測試"], "x"))
            os.environ["GDOC_SCOPES"] = "documents.readonly drive.metadata.readonly"       # no drive.readonly
            calls.clear()
            if name == "with images":
                try:
                    submit("u")
                    raise AssertionError("沒有下載權限卻去建草稿")
                except RuntimeError as e:
                    assert str(e) == NO_DRIVE_SCOPE and "doc_images" in NO_DRIVE_SCOPE and "gdoc_login" in NO_DRIVE_SCOPE and not calls, calls
                # a dry run is not stopped, checks no login and says it does not look for originals (the image has a Drive link to go by)
                out = submit("u", dry_run=True)
                assert out["originals"] == [gdoc_originals.DRY] and calls == ["dry"] and list(out["timings"]) == ["讀文件"], (calls, out)
                calls.clear()
                out = submit("u", doc_images=True)                                   # the person said to go on with the doc's images
                assert calls == ["login", "load", "draft"] and out["originals"] == ["照你的要求，這次用文件裡的圖，沒有去找交稿區原圖"], (calls, out)
                assert list(out["timings"]) == ["讀文件", "下載文件內的圖"], out["timings"]      # no search: no originals step listed
                calls.clear()
                os.environ["GDOC_SCOPES"] += " " + gdoc_originals.DRIVE_READ
                out = submit("u")
                assert out["originals"] == ["改用原檔"] and calls == ["login", "load", "swap", "draft"], calls
                assert list(out["timings"]) == ["讀文件", "下載文件內的圖", "下載原檔並壓縮"], out["timings"]       # swap fills in its own steps
            else:
                assert submit("u")["originals"] == ["改用原檔"] and calls == ["login", "load", "swap", "draft"], calls   # no images: nothing to stop for
                calls.clear()
                assert submit("u", dry_run=True)["originals"] == [] and calls == ["dry"], calls
    finally:
        mod["fetch"], mod["load_images"] = saved["fetch"], saved["load_images"]
        gdoc_originals.swap, sd.submit_parsed, sd._load_env = saved["swap"], saved["submit_parsed"], saved["load_env"]
        sys.modules.pop("cms", None)
        if saved["cms"] is not None:
            sys.modules["cms"] = saved["cms"]
        for k, v in env.items():
            os.environ.pop(k, None)
            if v is not None:
                os.environ[k] = v


def _selfcheck_template_v2():
    """templates/交稿模板-v2 as a Google Docs JSON, same order and styles as the .docx; every expected value is written by hand."""
    run = lambda t, **st: {"textRun": {"content": t, "textStyle": st}}
    U = "https://example.com/"
    par = lambda *els, style="NORMAL_TEXT", bullet=False: {"paragraph": dict(
        {"paragraphStyle": {"namedStyleType": style}, "elements": [e if isinstance(e, dict) else run(e) for e in els] + [run("\n")]},
        **({"bullet": {}} if bullet else {}))}
    img = lambda oid: {"paragraph": {"paragraphStyle": {"namedStyleType": "NORMAL_TEXT"}, "elements": [
        {"inlineObjectElement": {"inlineObjectId": oid}}, run("\n")]}}
    lk = lambda t, u: run(t, link={"url": u})
    body = [par("使用守則：", style="HEADING_1"), par("守則甲", bullet=True), par("不會帶過去：粗體、顏色", bullet=True),
            par("編輯紀錄："), par("刊登  （日期：_____）", bullet=True), par("記者交稿 （含上圖跟圖說）", bullet=True), {"table": {}},
            par("文：某某（假名，請改成記者姓名）"), par("放在其他欄位："), par("分類：假分類"), par("標籤：假標籤、示範標籤"),
            par("前言：這裡寫一兩句前言。"),
            par("標題："), par("1.示範主標寫在這裡（原標） 2.示範候選標題乙 3.示範候選標題丙"),
            par("這是第一段示範文字，詳細請見", lk("某單位的公開說明頁", U + "report"), "。"),
            par("本種學名為", run("Exampleus specius", italic=True), "，是假想的溪流物種。"),
            par("小標示範（標題 3）", style="HEADING_3"), par("需要條列時用項目符號："),
            par("第一項，一行一項", bullet=True), par("第二項，可以附", lk("連結", U + "list"), bullet=True),
            img("o1"), par("檔名：20261201示範稿_ 溪流 某某"), par("圖說：示範圖一的圖說，寫圖裡有什麼。攝影：某某"),
            img("o2"), par("檔名：20261201示範稿_ 山谷 某機構"), par("圖說：示範圖二的圖說。圖片來源：某機構 提供"),
            par("下一個小標", style="HEADING_3"),
            par("這句話裡有一個", run("專有名詞", underline=True), "（下拉註1）需要解釋，讀者點一下就會展開。"),
            par("參考資料", style="HEADING_2"), par(lk("示範資料庫：假想的統計頁", U + "stats"), bullet=True),
            par("《假想的篇名》\v", lk(U + "article", U + "article"), bullet=True),
            par("（下拉註1）這是下拉裡的說明文字，可以有", lk("連結", U + "note"), "與", run("斜體", italic=True), "。")]
    doc = {"tabs": [{"tabProperties": {"tabId": "t.v2", "title": "示範稿"},
                     "documentTab": {"body": {"content": body}, "inlineObjects": {"o1": {}, "o2": {}}}}]}
    g = parse_gdoc(doc, "t.v2", "20261201")
    # Title and candidates; everything above the title label (guide, edit log, table, author and other-field lines) is skipped, nothing reaches the body
    assert g["title"] == "示範主標寫在這裡" and g["title_candidates"] == ["示範主標寫在這裡", "示範候選標題乙", "示範候選標題丙"], g["title_candidates"]
    assert g["meta"] == {} and not any(w in t for _, t in g["items"] for w in ("使用守則", "編輯紀錄", "文：", "放在其他欄位", "分類：", "守則甲")), g["items"]
    # Body items: paragraph, italic paragraph, subheading, plain paragraph, two bullets, two images with names and captions, subheading, anchor paragraph,
    # references heading (a heading style, so it is a subheading item), two references, the note paragraph
    N1 = "這句話裡有一個專有名詞（下拉註1）需要解釋，讀者點一下就會展開。"
    assert g["items"] == [
        ("p", "這是第一段示範文字，詳細請見某單位的公開說明頁。"), ("p", "本種學名為Exampleus specius，是假想的溪流物種。"),
        ("h3", "小標示範（標題 3）"), ("p", "需要條列時用項目符號："), ("list", "第一項，一行一項"), ("list", "第二項，可以附連結"),
        ("p", "【圖片】20261201示範稿_ 溪流 某某"), ("p", "【圖說】示範圖一的圖說，寫圖裡有什麼。攝影：某某"),
        ("p", "【圖片】20261201示範稿_ 山谷 某機構"), ("p", "【圖說】示範圖二的圖說。圖片來源：某機構 提供"),
        ("h3", "下一個小標"), ("p", N1), ("h3", "參考資料"), ("list", "示範資料庫：假想的統計頁"),
        ("list", "《假想的篇名》\vhttps://example.com/article"),
        ("p", "（下拉註1）這是下拉裡的說明文字，可以有連結與斜體。")], g["items"]
    # Links and italics (hand-counted offsets); the underline of the anchor is read only by the dropdown step and never reaches the draft
    assert g["spans"][0] == [(14, 23, "link", U + "report")] and g["spans"][1] == [(5, 22, "italic", True)], g["spans"]
    assert g["spans"][5] == [(7, 9, "link", U + "list")], g["spans"]
    assert g["spans"][11] == [(7, 11, "underline", True)] and g["spans"][14] == [(8, 35, "link", U + "article")], g["spans"]
    assert g["spans"][15] == [(20, 22, "link", U + "note"), (23, 25, "italic", True)] and sorted(g["spans"]) == [0, 1, 5, 11, 13, 14, 15], g["spans"]
    # Two images in a row with their fields
    assert [(x["name"], x["caption"], x["media"], x["idx"]) for x in g["pairs"]] == [
        ("20261201示範稿_ 溪流 某某", "示範圖一的圖說，寫圖裡有什麼。攝影：某某", "o1", 6),
        ("20261201示範稿_ 山谷 某機構", "示範圖二的圖說。圖片來源：某機構 提供", "o2", 8)], g["pairs"]
    # Same steps as einfo_submit.submit_parsed: references first, then dropdowns
    cites, cwarn, rest = sd.split_citations(g)
    assert [b["text"] for b in cites["blocks"]] == ["示範資料庫：假想的統計頁", "《假想的篇名》 https://example.com/article"], cites
    assert [r["entityRanges"] for r in cites["blocks"]] == [[{"key": 0, "offset": 0, "length": 12}], [{"key": 1, "offset": 8, "length": 27}]], cites
    assert [v["data"]["url"] for v in cites["entityMap"].values()] == [U + "stats", U + "article"], cites["entityMap"]
    assert len(rest["items"]) == 13 and rest["items"][11] == ("p", N1) and rest["items"][12][1].startswith("（下拉註1）"), rest["items"][-3:]
    rest, awarn = sd.extract_annotations(rest)
    assert len(rest["items"]) == 12 and rest["items"][11] == ("p", "這句話裡有一個專有名詞需要解釋，讀者點一下就會展開。"), rest["items"]
    ann = [x for x in rest["spans"][11] if x[2] == "annotation"]
    assert len(ann) == 1 and ann[0][:2] == (7, 11) and not any(x[2] == "underline" for sp in rest["spans"].values() for x in sp), rest["spans"][11]
    pay = ann[0][3]
    want = '<p>這是下拉裡的說明文字，可以有<a target="_blank" href="%s">連結</a>與<em>斜體</em>。</p>' % (U + "note")
    assert pay["bodyHTML"] == want and pay["rawContentState"]["blocks"][0]["text"] == "這是下拉裡的說明文字，可以有連結與斜體。", pay
    # Draft body with stand-in photos: two image blocks with a pad between, entities in item order (link, link, image, image, annotation)
    pic = lambda i: {"id": str(i), "name": "p%d" % i}
    c = sd.build_content(rest["items"], {6: (pic(1), "甲"), 8: (pic(2), "乙")}, rest["spans"])
    assert [b["type"] for b in c["blocks"]] == ["unstyled", "unstyled", "header-three", "unstyled", "unordered-list-item", "unordered-list-item",
                                                "atomic", "unstyled", "atomic", "header-three", "unstyled"], [b["type"] for b in c["blocks"]]
    assert [v["type"] for v in c["entityMap"].values()] == ["LINK", "LINK", "image", "image", "ANNOTATION"], c["entityMap"]
    assert c["blocks"][-1]["entityRanges"] == [{"key": 4, "offset": 7, "length": 4}] and c["blocks"][1]["inlineStyleRanges"] == [
        {"offset": 5, "length": 17, "style": "ITALIC"}], c["blocks"]
    # Dry run through the shared path: block counts, images with credit, citations, and the complete reminder list (nothing extra)
    out = sd.submit_parsed(g, {"warnings": [], "todo": []}, True)
    assert out["blocks"] == {"unstyled": 6, "header-three": 2, "unordered-list-item": 2} and out["citations"] == 2, out
    assert out["images"] == [{"name": "20261201示範稿_ 溪流 某某", "media": "o1", "credit": True},
                             {"name": "20261201示範稿_ 山谷 某機構", "media": "o2", "credit": True}], out["images"]
    assert g["warnings"] + out["warnings"] == [
        "2 段標題樣式的段落當成小標", "草稿搬了 5 個連結、2 段斜體", "草稿搬了 1 個下拉",
        "參考資料 2 筆放進「參考資料」欄位（2 個連結）；原本若是編號清單，編號不會保留"], g["warnings"] + out["warnings"]
    # A link-only note line in front of the title ("更多照片：<folder link>") is a note, not the title (a real tab, 12-04)
    pl = lambda *runs, bullet=False: {"paragraph": dict({"paragraphStyle": {"namedStyleType": "NORMAL_TEXT"}, "elements": [
        {"textRun": {"content": t, "textStyle": {"link": {"url": u}} if u else {}}} for t, u in runs]}, **({"bullet": {}} if bullet else {}))}
    body_l = [pl(("編輯紀錄：\n", None)), pl(("刊登（日期：）\n", None), bullet=True), pl(("主編確認\n", None), bullet=True),
              pl(("更多照片：", None), ("1103無人艇演示\n", "https://drive.google.com/drive/folders/x")),
              pl(("無人艇海上演示 國產技術首度公開\n", None)),
              pl(("這是第一段內文，敘述演示的經過與各方的說法，長度超過一行，是真正的段落。\n", None))]
    gl = parse_gdoc({"tabs": [{"tabProperties": {"tabId": "t.l", "title": "1103無人艇演示"},
                               "documentTab": {"body": {"content": body_l}, "inlineObjects": {}}}]}, "t.l", "20261204")
    assert gl["title"] == "無人艇海上演示 國產技術首度公開", gl["title"]
    assert any("更多照片" in x for x in gl["todo"]), gl["todo"]
    body_t = [pl(("編輯紀錄：\n", None)), pl(("主編確認\n", None), bullet=True),     # a title linked to where it was published stays the title
              pl(("「找樹的人」拍攝神木等身照\n", "https://www.example.org/archives/1/")),
              pl(("這是第一段內文，敘述拍攝的經過與攝影家的說法，長度超過一行，是真正的段落。\n", None))]
    gt = parse_gdoc({"tabs": [{"tabProperties": {"tabId": "t.t", "title": "完稿"},
                               "documentTab": {"body": {"content": body_t}, "inlineObjects": {}}}]}, "t.t", "20261204")
    assert gt["title"] == "「找樹的人」拍攝神木等身照", gt["title"]
