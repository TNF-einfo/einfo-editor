"""Selftests of cc_images.py, moved out of it (spec 022). The module is M; names it rebinds at run time are always
read and written as M.<name>, never imported by name."""
import os

import cc_images as M
from cc_images import (  # noqa: F401
    _FLICKR_LABEL,
    _OV_SITE,
    _agency_of,
    _flickr_row,
    _page_image_urls,
    _row,
    clean,
    credit_zh,
    dedupe,
    default_sources,
    interleave,
    page_images,
    search,
)


def _selftest() -> None:
    """Offline self-test: fails if string handling or shaping breaks. No network."""
    assert clean("<a href='x'>User:Foo</a>") == "User:Foo"
    assert clean("A​B﻿ C") == "AB C"                     # zero-width characters must not flow into a caption
    assert clean("a &amp; b   c") == "a & b c"
    assert clean("x" * 30, 10) == "x" * 10 + "…" and clean("short", 10) == "short"
    assert clean(None) == "" and clean("") == ""
    assert credit_zh("Foo", "CC BY-SA 4.0", "Wikimedia Commons") == \
        "圖片來源：Foo（CC BY-SA 4.0，Wikimedia Commons）"
    assert credit_zh("", "", "iNaturalist") == "圖片來源：不詳（授權見來源頁，iNaturalist）"
    from einfo_submit import CREDIT                       # the credit wording must match the submit pipeline's check
    assert any(c in credit_zh("X", "CC BY", "NASA") for c in CREDIT)

    row = _row("Wikimedia Commons", "T", "p", "https://x/a.jpg?utm=1", "CC BY 4.0",
               creator="<b>C</b>", thumbnail="https://x/t.jpg?utm=1", description="<p>d&amp;e</p>")
    assert row["image_url"] == "https://x/a.jpg" and row["thumbnail"] == "https://x/t.jpg"
    assert row["creator"] == "C" and row["description"] == "d&e"
    assert row["credit_zh"] == "圖片來源：C（CC BY 4.0，Wikimedia Commons）"
    assert _row("s", "", "p", "", "")["title"] == "(無標題)"
    # credit names the image's real source; the aggregator goes only in via, so "Openverse" must not appear in the credit
    ov = _row("Flickr", "t", "p", "u", "CC BY 2.0", creator="C", via="Openverse")
    assert ov["credit_zh"] == "圖片來源：C（CC BY 2.0，Flickr）" and ov["via"] == "Openverse"
    assert _OV_SITE["wikimedia"] == "Wikimedia Commons"

    a = [_row("A", f"a{i}", "p", f"https://x/a{i}.jpg", "L") for i in range(3)]
    b = [_row("B", "b0", "p", "https://y/b0.jpg", "L")]
    assert [r["title"] for r in interleave([a, b])] == ["a0", "b0", "a1", "a2"]
    dup = dedupe(a + [_row("B", "same", "p", "https://other/a1.jpg", "L")])
    assert len(dup) == 3, "同檔名（不同站）要視為重複"

    try:
        search("x", sources="pixabay")            # a nonexistent source must be rejected on the spot (no network)
    except ValueError as exc:
        assert "pixabay" in str(exc)
    else:
        raise AssertionError("來源名沒有把關")

    # Flickr needs a free app key: without it, it is left out of all (so every call does not report one "failure")
    saved = os.environ.pop("FLICKR_API_KEY", None)
    assert "flickr" not in default_sources() and "commons" in default_sources()
    os.environ["FLICKR_API_KEY"] = "dummy"
    assert "flickr" in default_sources()
    os.environ.pop("FLICKR_API_KEY")
    if saved is not None:
        os.environ["FLICKR_API_KEY"] = saved
    assert "4" in _FLICKR_LABEL and "1" not in _FLICKR_LABEL   # only commercial-use, modifiable licenses; NC is not queried
    assert _FLICKR_LABEL["5"] == "CC BY-SA 2.0"
    # Flickr shaping (not yet run with a real key; this only checks the field mapping, and the format is taken from the Flickr API docs)
    fl = _flickr_row({"id": "123", "owner": "42@N05", "title": "Reef", "license": "5",
                      "ownername": "Someone", "url_l": "https://live/l.jpg", "url_m": "https://live/m.jpg",
                      "o_width": "4000", "o_height": "3000", "description": {"_content": "<b>x</b>"}})
    assert fl["source_page"] == "https://www.flickr.com/photos/42@N05/123"
    assert fl["license"] == "CC BY-SA 2.0" and fl["image_url"] == "https://live/l.jpg"
    assert fl["credit_zh"] == "圖片來源：Someone（CC BY-SA 2.0，Flickr）"
    assert fl["description"] == "x" and fl["warning"] == ""
    assert _flickr_row({"license": "7"})["warning"].startswith("非 CC 授權")

    # Government-site image extraction: the pure-string parts (no network)
    assert _agency_of("臺北市政府全球資訊網-市府新聞稿-日本網紅愛子體驗饒河夜市", "www.gov.taipei") == "臺北市政府"
    assert _agency_of("臺中市政府農業局-林務自然保育科-石虎會議紀錄", "x") == "臺中市政府農業局"
    # Merely containing an agency character would treat a committee meeting-minutes title as an agency -> it must be a suffix
    assert _agency_of("石虎委員會議紀錄及歷年研調報告", "www.forest.gov.tw") == "forest.gov.tw"
    urls = _page_image_urls(
        '<img src="/a/pic@710x470.jpg"><img src="/img/logo.png"><img src="data:image/png;base64,xx">'
        '<img src="/a/chart.svg">', "https://w.gov.taipei/n/")
    assert urls == ["https://w.gov.taipei/a/pic.jpg", "https://w.gov.taipei/a/pic@710x470.jpg"], urls
    try:
        page_images("ftp://x/y.jpg")
    except ValueError:
        pass
    else:
        raise AssertionError("非 http(s) 網址要當場擋掉")
