"""Before/after comparison slider -> a piece of HTML that can be pasted into a CMS article.

Colleagues only need to give four things: the two image URLs, the two image dates, and the image credit. Commonly used for satellite images
before and after a disaster, or before and after development.

**There is only one template**: `before_after_page.html` (the web-page generator colleagues use). This script does not keep its own
copy; it reads the widget's CSS and startup JS out of that file, so when the web page changes the MCP side follows, and two templates never drift apart (the sync cost of a dual implementation).

    python before_after.py --selfcheck        # pure-logic self-test, no network
    python before_after.py <before> <after> --dates 2025/8/9 2026/8/4 --credit "..."
"""
import html
import re
from pathlib import Path

PAGE = Path(__file__).with_name("before_after_page.html")

# Layout ratio: both images are cropped to this ratio with object-fit: cover
DEFAULT_RATIO = "16 / 10"


def _slice(page, pattern, what, strip=True):
    m = re.search(pattern, page, re.S)
    if not m:
        raise RuntimeError(
            f"在 {PAGE.name} 裡找不到{what}——那個檔被改過格式了嗎？"
            "（這支靠它當唯一模板來源，見本檔 docstring）")
    # strip must match the web page: BA_CSS and BA_HTML have .trim() in the JS, BA_CAPTION does not
    # (its leading newline plus two-space indent is meant to follow </div>).
    return m.group(1).strip() if strip else m.group(1)


def _template():
    """Extract the whole template from the generator page: CSS, markup, the credit line and the startup JS.

    shortcut: reads the file directly, with no packaging step and no second copy; if this path is ever frozen into a binary,
    add before_after_page.html to PyInstaller's datas, or this will not find the file."""
    page = PAGE.read_text(encoding="utf-8")
    return {
        "css": _slice(page, r"const BA_CSS = `(.*?)`\.trim\(\);", "小工具的 CSS（const BA_CSS）"),
        "html": _slice(page, r"const BA_HTML = `(.*?)`\.trim\(\);", "小工具的標記（const BA_HTML）"),
        "caption": _slice(page, r"const BA_CAPTION = `(.*?)`;", "來源那行（const BA_CAPTION）",
                          strip=False),
        "js": _slice(page, r"(function baInit\(\) \{.*?\n  \})\n", "啟動用的 JS（function baInit）"),
    }


def _fill(tpl, values):
    """One pass is enough: filled-in values are not rescanned as template (same semantics as the web page's fill())."""
    return re.sub(r"\{\{(\w+)\}\}", lambda m: values.get(m.group(1), m.group(0)), tpl)


CSS_PREFIX = ".ba-"


def css_selectors(css):
    """Pull out every selector in the CSS.

    shortcut: our template is flat (no @media, no nesting), so the simplest splitting is enough;
    upgrade to a CSS parser if the template ever gets complex enough to need one."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)          # remove comments first
    out = []
    for prelude in re.findall(r"([^{}]+)\{", css):
        prelude = prelude.strip()
        if prelude.startswith("@"):                           # @media / @font-face and the like, which this template does not have
            continue
        out.extend(s.strip() for s in prelude.split(",") if s.strip())
    return out


def leaky_selectors(css):
    """Return the selectors that would leak into the CMS editor (those not starting with `.ba-`).

    **Why this check exists**: this HTML is pasted **bare** into the article,
    not wrapped in an iframe, so its `<style>` is global inside the editor. Any bare selector such as `*`, `body`,
    `img` or `a` **breaks the formatting of the whole CMS editing page** (this has really happened:
    an embed pasted without proper wrapping made the whole editing page look odd and its formatting change).
    That every selector in the template starts with `.ba-` is deliberate, and this check makes it an enforced property instead of something that happens to be right."""
    return [s for s in css_selectors(css) if not s.startswith(CSS_PREFIX)]


def _url(raw, label):
    """Accept only http/https. Blocks URLs such as javascript: that would become an attack surface once pasted into an article."""
    u = (raw or "").strip()
    if not u:
        return ""
    if not re.match(r"^https?://\S+$", u, re.I):
        raise ValueError(f"{label}要以 http:// 或 https:// 開頭，收到的是：{u!r}")
    return u


def render(before_url, after_url, before_date, after_date,
           credit="", credit_url="", ratio=DEFAULT_RATIO):
    """Produce a self-contained piece of HTML (CSS, content and startup JS all inside) that can be pasted straight into an article."""
    before_url = _url(before_url, "Before 圖片網址")
    after_url = _url(after_url, "After 圖片網址")
    credit_url = _url(credit_url, "來源連結")
    if not before_url or not after_url:
        raise ValueError("Before 與 After 兩張圖的網址都要填。")

    t = _template()
    e = lambda s: html.escape(str(s or ""), quote=True)

    credit = (credit or "").strip()
    if credit and credit_url:
        credit_html = f'<a href="{e(credit_url)}" target="_blank" rel="noopener">{e(credit)}</a>'
    else:
        credit_html = e(credit)

    widget = _fill(t["html"], {
        "RATIO": e(ratio),
        "BEFORE_URL": e(before_url), "AFTER_URL": e(after_url),
        "BEFORE_DATE": e(before_date), "AFTER_DATE": e(after_date),
        "CAPTION": _fill(t["caption"], {"CREDIT": credit_html}) if credit else "",
    })

    return f'<style>\n{t["css"]}\n</style>\n\n{widget}\n\n<script>\n{t["js"]}\nbaInit();\n</script>'


def _selfcheck():
    from tests.test_before_after import _selfcheck as run   # spec 022: the selftests live in tests/
    run()


if __name__ == "__main__":
    import argparse
    import sys

    # Windows defaults stdout to cp950, so `> out.html` would write Chinese as garbage.
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")

    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("before", nargs="?", help="Before 圖片網址")
    p.add_argument("after", nargs="?", help="After 圖片網址")
    p.add_argument("--dates", nargs=2, metavar=("BEFORE", "AFTER"), default=["", ""])
    p.add_argument("--credit", default="")
    p.add_argument("--credit-url", default="")
    p.add_argument("--ratio", default=DEFAULT_RATIO)
    p.add_argument("--selfcheck", action="store_true")
    a = p.parse_args()

    if a.selfcheck:
        _selfcheck()
    elif a.before and a.after:
        print(render(a.before, a.after, a.dates[0], a.dates[1],
                     a.credit, a.credit_url, a.ratio))
    else:
        p.error("要嘛給 before 與 after 兩個網址，要嘛下 --selfcheck")
