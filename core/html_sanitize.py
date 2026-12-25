"""Safe HTML sanitizer for rich card content (GitHub README, Zhihu, Yamibo, XHH)."""

from __future__ import annotations

from urllib.parse import parse_qs, unquote, urljoin, urlparse

from bs4 import BeautifulSoup, Tag

ALLOWED_TAGS: frozenset[str] = frozenset(
    {
        "p",
        "br",
        "hr",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "ul",
        "ol",
        "li",
        "strong",
        "b",
        "em",
        "i",
        "del",
        "s",
        "code",
        "pre",
        "blockquote",
        "table",
        "thead",
        "tbody",
        "tr",
        "th",
        "td",
        "a",
        "span",
        "div",
        "sup",
        "sub",
    }
)

DROP_WITH_CONTENT_TAGS: frozenset[str] = frozenset(
    {
        "script",
        "style",
        "iframe",
        "object",
        "embed",
        "form",
        "svg",
        "noscript",
        "button",
    }
)

SKIP_IMG_SUBSTRINGS: tuple[str, ...] = (
    "static/image/smiley",
    "static/image/common",
    "static/image/filetype",
    "none.gif",
)


def _clean_href(raw_href: str) -> str:
    href = (raw_href or "").strip()
    if not href:
        return ""
    parsed = urlparse(href)
    if parsed.hostname and parsed.hostname.lower() == "link.zhihu.com":
        target = parse_qs(parsed.query).get("target", [""])[0]
        if target:
            href = unquote(target)
            parsed = urlparse(href)
    if parsed.scheme.lower() in {"http", "https"}:
        return href
    return ""


def _clean_img_src(tag: Tag, base_url: str = "") -> str:
    for attr in (
        "zoomfile",
        "file",
        "data-actualsrc",
        "data-original",
        "data-src",
        "src",
    ):
        raw = str(tag.get(attr) or "").strip()
        if not raw or raw.startswith("data:"):
            continue
        if any(skip in raw for skip in SKIP_IMG_SUBSTRINGS):
            continue
        if raw.startswith("//"):
            raw = f"https:{raw}"
        elif base_url and not raw.startswith(("http://", "https://")):
            raw = urljoin(base_url, raw)
        parsed = urlparse(raw)
        if parsed.scheme.lower() in {"http", "https"} and parsed.hostname:
            return raw
    return ""


def sanitize_rich_html(
    raw_html: str,
    *,
    allow_images: bool = False,
    base_url: str = "",
) -> str:
    """Strip unsafe tags, scripts, and inline handlers; optionally retain safe ``<img>``."""
    if not raw_html:
        return ""
    soup = BeautifulSoup(raw_html, "lxml")

    for tag in list(soup.find_all(DROP_WITH_CONTENT_TAGS)):
        tag.decompose()

    # Remove GitHub heading permalink anchors and empty decorative elements.
    for anchor in list(soup.select("a.anchor")):
        anchor.decompose()

    for tag in list(soup.find_all(True)):
        if not isinstance(tag, Tag):
            continue
        name = tag.name.lower()
        if name in {"html", "body", "head"}:
            continue
        if name == "img":
            if not allow_images:
                tag.decompose()
                continue
            src = _clean_img_src(tag, base_url=base_url)
            if not src:
                tag.decompose()
                continue
            alt = str(tag.get("alt") or "").strip()[:120]
            tag.attrs = {"src": src, **({"alt": alt} if alt else {})}
            continue
        if name not in ALLOWED_TAGS:
            tag.unwrap()
            continue

        new_attrs: dict[str, str] = {}
        if name == "a":
            href = _clean_href(str(tag.get("href") or ""))
            if href:
                new_attrs["href"] = href
        elif name in {"th", "td"}:
            for span_attr in ("colspan", "rowspan"):
                val = str(tag.get(span_attr) or "")
                if val.isdigit():
                    new_attrs[span_attr] = val
        tag.attrs = new_attrs

    body = soup.body
    return body.decode_contents().strip() if body is not None else str(soup).strip()
