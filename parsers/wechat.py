"""WeChat Official Account article parser (mp.weixin.qq.com)."""

from __future__ import annotations

import re
from urllib.parse import urlparse

from bs4 import BeautifulSoup

from ..core.http_client import DEFAULT_USER_AGENT
from ..core.models import (
    ExtractedSource,
    MediaItem,
    ParsedContent,
    SpecItem,
)
from .base import BaseParser, ParseContext, extract_og_meta, format_timestamp


class WeChatParser(BaseParser):
    """Parser for mp.weixin.qq.com articles."""

    platform_id = "wechat"
    display_name = "微信公众号"

    def match(self, url: str) -> bool:
        host = (urlparse(url).hostname or "").lower()
        return host == "mp.weixin.qq.com"

    async def parse(
        self,
        url: str,
        source: ExtractedSource,
        ctx: ParseContext,
    ) -> ParsedContent:
        resp = await ctx.http.get(
            url,
            headers={
                "User-Agent": DEFAULT_USER_AGENT,
                "Referer": "https://mp.weixin.qq.com/",
            },
        )
        page_html = resp.text
        meta = extract_og_meta(page_html)
        soup = BeautifulSoup(page_html, "lxml")

        title = meta.get("og:title") or ""
        if not title:
            title_el = soup.select_one("#activity-name")
            title = title_el.get_text(strip=True) if title_el else ""
        if not title:
            raise RuntimeError(
                "WeChat article title not found (may require verification)"
            )

        author_account = ""
        name_el = soup.select_one("#js_name")
        if name_el:
            author_account = name_el.get_text(strip=True)
        author_name = author_account or meta.get("author") or ""
        writer = ""
        if m := re.search(r'var\s+author\s*=\s*"([^"]+)"', page_html):
            writer = m.group(1).strip()

        publish_time = ""
        if m := re.search(r"var\s+ct\s*=\s*\"(\d+)\"", page_html):
            publish_time = format_timestamp(m.group(1))
        elif m := re.search(r"\bct\s*=\s*'(\d+)'", page_html):
            publish_time = format_timestamp(m.group(1))

        cover = meta.get("og:image") or meta.get("twitter:image") or ""
        if not cover:
            if m := re.search(r'var\s+msg_cdn_url\s*=\s*"([^"]+)"', page_html):
                cover = m.group(1)

        content_el = soup.select_one("#js_content")
        body = ""
        media: list[MediaItem] = []
        if content_el:
            paragraphs: list[str] = []
            for block in content_el.find_all(["p", "h1", "h2", "h3", "h4", "li"]):
                txt = re.sub(r"\s+", " ", block.get_text("", strip=True)).strip()
                if txt and (not paragraphs or paragraphs[-1] != txt):
                    paragraphs.append(txt)
            if paragraphs:
                body = "\n".join(paragraphs)
            else:
                body = re.sub(r"\s+", " ", content_el.get_text("", strip=True)).strip()
            for img in content_el.find_all("img"):
                img_url = str(img.get("data-src") or img.get("src") or "").strip()
                if img_url.startswith(("http://", "https://")):
                    media.append(
                        MediaItem(
                            kind="image",
                            url=img_url,
                            referer="https://mp.weixin.qq.com/",
                        )
                    )
        body = body or meta.get("og:description") or meta.get("description") or ""

        specs: list[SpecItem] = []
        if body:
            specs.append(SpecItem("字数", f"约 {len(body)} 字"))
        if media:
            specs.append(SpecItem("配图", f"{len(media)} 张"))

        return ParsedContent(
            platform="wechat",
            platform_name=self.display_name,
            content_type="公众号文章",
            url=url,
            title=title,
            body=body,
            author_name=author_name,
            author_handle=f"作者: {writer}" if writer and writer != author_name else "",
            publish_time=publish_time,
            cover_url=cover,
            cover_referer="https://mp.weixin.qq.com/",
            specs=specs,
            media=media,
        )
