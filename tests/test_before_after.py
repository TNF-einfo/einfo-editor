"""Selftests of before_after.py, moved out of it (spec 022). The module is M; names it rebinds at run time are always
read and written as M.<name>, never imported by name."""

import before_after as M
from before_after import (  # noqa: F401
    _template,
    _url,
    css_selectors,
    leaky_selectors,
    render,
)


def _selfcheck():
    # All four template parts can be extracted (the regexes were not broken by a page change)
    t = _template()
    assert ".ba-slider-container" in t["css"] and "--ba-pos" in t["css"], t["css"][:200]
    assert t["js"].startswith("function baInit()") and "addEventListener" in t["js"], t["js"][:200]
    assert "{{BEFORE_URL}}" in t["html"] and "{{CAPTION}}" in t["html"], t["html"][:200]
    assert t["caption"].startswith("\n  ") and "{{CREDIT}}" in t["caption"], repr(t["caption"])

    # -- CSS must not leak into the CMS editor (this has really happened) --
    sels = css_selectors(t["css"])
    assert len(sels) >= 15, sels                      # extraction is not broken (a whole set of selectors was really found)
    assert not leaky_selectors(t["css"]), (
        "這些選擇器沒有 .ba- 前綴，貼進 CMS 會把編輯頁的格式弄壞：%s" % leaky_selectors(t["css"]))
    # The check itself must be able to fail to be trustworthy (otherwise it is decoration)
    assert leaky_selectors("body { margin: 0 }") == ["body"]
    assert leaky_selectors("* , .ba-x { color: red }") == ["*"]
    assert leaky_selectors(".ba-wrap img { width: 100% }") == []      # a descendant selector fenced in by the prefix = safe
    assert leaky_selectors("/* .ba-fake { } */ img { width: 0 }") == ["img"]   # comments do not count

    # After filling, no stray {{...}} may remain
    filled = render("https://x/b.jpg", "https://x/a.jpg", "A", "B", credit="c", credit_url="https://x/")
    assert "{{" not in filled, filled[filled.index("{{"):][:60]

    # A {{...}} in user-typed text is just plain text and is not filled in again as template
    odd = render("https://x/b.jpg", "https://x/a.jpg", "{{CAPTION}}", "B", credit="c")
    assert odd.count('<p class="ba-caption">') == 1, odd

    # URL validation: empty = not given, non-http(s) = blocked
    assert _url("  https://e-info.org.tw/a.jpg ", "x") == "https://e-info.org.tw/a.jpg"
    assert _url("", "x") == "" and _url(None, "x") == ""
    for bad in ("javascript:alert(1)", "data:text/html,x", "e-info.org.tw/a.jpg"):
        try:
            _url(bad, "x")
            raise AssertionError(f"{bad} 應該要被擋下")
        except ValueError:
            pass

    # Both images are required
    for miss in ({"before_url": ""}, {"after_url": ""}):
        try:
            render(**{"before_url": "https://x/b.jpg", "after_url": "https://x/a.jpg",
                      "before_date": "A", "after_date": "B", **miss})
            raise AssertionError(f"缺圖時應該要報錯：{miss}")
        except ValueError:
            pass

    # Escaping: quotes and & in the credit text must not break the markup
    out = render("https://x/b.jpg", "https://x/a.jpg", "2025/8/9", "2026/8/4",
                 credit='ESA & "Copernicus"')
    assert "ESA &amp; &quot;Copernicus&quot;" in out
    assert "<a href" not in out                      # without a link no <a> should be produced
    assert out.startswith("<style>") and out.rstrip().endswith("</script>")
    assert "baInit();" in out and 'style="--ba-ratio: 16 / 10;"' in out
    assert out.count('class="ba-img-wrap') == 2

    # Wrap in <a> only when there is a link, and with rel="noopener"
    linked = render("https://x/b.jpg", "https://x/a.jpg", "A", "B",
                    credit="來源", credit_url="https://x/")
    assert '<a href="https://x/" target="_blank" rel="noopener">來源</a>' in linked

    # Without a credit, do not leave an empty credit line (compare the markup itself; the `.ba-caption` style is always in the CSS)
    assert '<p class="ba-caption">' in out
    assert '<p class="ba-caption">' not in render("https://x/b.jpg", "https://x/a.jpg", "A", "B")

    print("ok")
