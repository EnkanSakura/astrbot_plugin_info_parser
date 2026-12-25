"""Helpers for detecting long/mixed posts and preparing full-content html_render cards."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

from bs4 import BeautifulSoup

from astrbot.api import logger as astrbot_logger

from .http_client import DEFAULT_USER_AGENT, HttpClient
from .models import OVERSEAS_PLATFORMS, PLATFORM_BRAND_COLORS, ParsedContent

MAX_INLINE_IMAGES = 18
MAX_SINGLE_IMAGE_BYTES = 12 * 1024 * 1024
LONG_TEXT_DEFAULT_THRESHOLD = 500


def is_long_or_mixed_content(content: ParsedContent, max_body_chars: int = 280) -> bool:
    """Return True when parsed content is super-long text or interleaved text+images."""
    body_len = len((content.body or "").strip())
    html_src = content.full_content_html or ""
    if html_src and "<img" in html_src.lower() and body_len >= 40:
        return True
    img_count = sum(1 for m in content.media if m.kind == "image")
    if body_len >= 80 and img_count >= 1:
        return True
    threshold = max(max_body_chars, LONG_TEXT_DEFAULT_THRESHOLD)
    return body_len > threshold


def _img_key(url: str) -> str:
    parsed = urlparse(url)
    return (parsed.path or url).rstrip("/").lower()


async def build_full_content_data(
    *,
    content: ParsedContent,
    http_client: HttpClient,
    base_css: str,
    emoji_font_css: str,
    uri_budget: int,
    quality: int,
    strip_sensitive_fn: Any,
    compress_fn: Any,
    contains_emoji_fn: Any,
    logger: Any = None,
) -> dict[str, Any]:
    """Build template data for ``templates/full_content.html`` via ``html_render``."""
    active_logger = logger or astrbot_logger
    use_proxy = content.platform in OVERSEAS_PLATFORMS
    base_headers: dict[str, str] = {"User-Agent": DEFAULT_USER_AGENT}
    if content.cover_referer:
        base_headers["Referer"] = content.cover_referer
    elif content.url:
        base_headers["Referer"] = content.url
    base_headers.update(strip_sensitive_fn(content.headers))

    budget_used = 0

    async def _fetch_uri(
        url: str, *, headers: dict[str, str], max_w: int, max_h: int, q: int
    ) -> str:
        nonlocal budget_used
        if not url or budget_used >= uri_budget:
            return ""
        if url.startswith("data:image/"):
            return url
        try:
            raw, _ = await http_client.download_bytes(
                url,
                max_bytes=MAX_SINGLE_IMAGE_BYTES,
                use_proxy=use_proxy,
                headers=headers,
            )
            uri = compress_fn(raw, max_width=max_w, max_height=max_h, quality=q)
            budget_used += len(uri)
            return uri
        except Exception as exc:
            active_logger.debug("Full-content image skipped (%s): %s", url[:100], exc)
            return ""

    avatar_uri = ""
    if content.author_avatar:
        avatar_uri = await _fetch_uri(
            content.author_avatar,
            headers=base_headers,
            max_w=144,
            max_h=144,
            q=78,
        )

    inlined_html = ""
    seen_img_keys: set[str] = set()
    img_count = 0
    if content.full_content_html:
        soup = BeautifulSoup(content.full_content_html, "lxml")
        for img in list(soup.find_all("img")):
            src = str(img.get("src") or "").strip()
            if not src or img_count >= MAX_INLINE_IMAGES or budget_used >= uri_budget:
                img.decompose()
                continue
            data_uri = await _fetch_uri(
                src,
                headers=base_headers,
                max_w=840,
                max_h=1400,
                q=max(62, quality - 4),
            )
            if data_uri:
                img["src"] = data_uri
                seen_img_keys.add(_img_key(src))
                img_count += 1
            else:
                img.decompose()
        body_el = soup.body
        inlined_html = (
            body_el.decode_contents().strip() if body_el is not None else str(soup)
        )

    trailing_images: list[str] = []
    for item in content.media:
        if (
            item.kind != "image"
            or img_count >= MAX_INLINE_IMAGES
            or budget_used >= uri_budget
        ):
            continue
        if _img_key(item.url) in seen_img_keys:
            continue
        item_headers = dict(base_headers)
        if item.referer:
            item_headers["Referer"] = item.referer
        item_headers.update(strip_sensitive_fn(item.headers))
        data_uri = await _fetch_uri(
            item.url,
            headers=item_headers,
            max_w=840,
            max_h=1400,
            q=max(62, quality - 4),
        )
        if data_uri:
            trailing_images.append(data_uri)
            seen_img_keys.add(_img_key(item.url))
            img_count += 1

    combined_text = " ".join(
        [content.title, content.author_name, content.body, content.platform_name]
    )
    css = base_css
    if contains_emoji_fn(combined_text) and emoji_font_css:
        css = emoji_font_css + css

    return {
        "base_css": css,
        "brand_color": PLATFORM_BRAND_COLORS.get(content.platform, "#334155"),
        "platform": content.platform,
        "platform_name": content.platform_name,
        "forum_name": (content.extra or {}).get("forum_name", ""),
        "content_type": content.content_type,
        "title": content.title,
        "author_name": content.author_name,
        "author_badge": content.author_badge,
        "author_avatar": avatar_uri,
        "publish_time": content.publish_time,
        "content_html": inlined_html,
        "body": content.body,
        "trailing_images": trailing_images,
        "summary_text": content.summary_text,
        "stats": [{"label": s.label, "value": s.value} for s in content.stats],
        "url": content.url,
    }
