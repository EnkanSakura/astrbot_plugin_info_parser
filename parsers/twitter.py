"""Twitter/X parser preferring FxTwitter/VxTwitter public APIs when enabled."""

from __future__ import annotations

import re
from urllib.parse import urlparse

from bs4 import BeautifulSoup

from ..core.models import (
    ExtractedSource,
    MediaItem,
    ParsedContent,
    SpecItem,
    StatItem,
)
from .base import (
    BaseParser,
    ParseContext,
    extract_og_meta,
    format_count,
    format_rfc2822_timestamp,
)

STATUS_PATTERN = re.compile(r"/(?:([A-Za-z0-9_]+)/)?status/(\d+)")


class TwitterParser(BaseParser):
    """Parser for twitter.com / x.com status posts."""

    platform_id = "twitter"
    display_name = "X"

    def match(self, url: str) -> bool:
        host = (urlparse(url).hostname or "").lower()
        return host in {
            "twitter.com",
            "www.twitter.com",
            "mobile.twitter.com",
            "x.com",
            "www.x.com",
            "mobile.x.com",
            "fxtwitter.com",
            "vxtwitter.com",
            "fixupx.com",
            "t.co",
        }

    async def parse(
        self,
        url: str,
        source: ExtractedSource,
        ctx: ParseContext,
    ) -> ParsedContent:
        match = STATUS_PATTERN.search(urlparse(url).path)
        if not match:
            raise ValueError(f"Unsupported Twitter/X URL: {url}")
        screen_name = match.group(1) or "i"
        tweet_id = match.group(2)

        if ctx.config.enable_overseas_public_api:
            for parser_fn in (self._parse_fxtwitter, self._parse_vxtwitter):
                try:
                    return await parser_fn(screen_name, tweet_id, ctx)
                except Exception:
                    continue

        return await self._parse_html_fallback(url, ctx)

    async def _parse_fxtwitter(
        self, screen_name: str, tweet_id: str, ctx: ParseContext
    ) -> ParsedContent:
        endpoint = f"{ctx.config.fxtwitter_endpoint}/{screen_name}/status/{tweet_id}"
        resp = await ctx.http.get(endpoint, use_proxy=True)
        resp.raise_for_status()
        tweet = (resp.json() or {}).get("tweet")
        if not isinstance(tweet, dict):
            raise RuntimeError("FxTwitter returned no tweet object")

        author = tweet.get("author") or {}
        media_items: list[MediaItem] = []
        cover = ""
        media_obj = tweet.get("media") or {}
        for photo in media_obj.get("photos") or []:
            u = str(photo.get("url") or "")
            if u:
                cover = cover or u
                media_items.append(MediaItem(kind="image", url=u))
        for video in media_obj.get("videos") or []:
            thumb = str(video.get("thumbnail_url") or "")
            if thumb and not cover:
                cover = thumb
            vid_url = str(video.get("url") or "")
            if vid_url:
                media_items.append(
                    MediaItem(
                        kind="video",
                        url=vid_url,
                        thumbnail_url=thumb,
                        duration_seconds=(
                            float(video["duration"]) if video.get("duration") else None
                        ),
                    )
                )

        body = str(tweet.get("text") or "").strip()
        quote = tweet.get("quote")
        if isinstance(quote, dict) and quote.get("text"):
            q_author = (quote.get("author") or {}).get("screen_name") or ""
            body += f"\n\n引用 @{q_author}：{quote['text']}"

        stats = [
            StatItem("回复", format_count(tweet.get("replies", 0))),
            StatItem("转推", format_count(tweet.get("retweets", 0))),
            StatItem("点赞", format_count(tweet.get("likes", 0))),
        ]
        if tweet.get("views"):
            stats.append(StatItem("浏览", format_count(tweet["views"])))

        specs: list[SpecItem] = []
        if tweet.get("lang"):
            specs.append(SpecItem("语言", str(tweet["lang"])))
        if media_items:
            specs.append(SpecItem("媒体", f"{len(media_items)} 项"))

        return ParsedContent(
            platform="twitter",
            platform_name=self.display_name,
            content_type="推文",
            url=str(
                tweet.get("url") or f"https://x.com/{screen_name}/status/{tweet_id}"
            ),
            body=body,
            author_name=str(author.get("name") or screen_name),
            author_handle=f"@{author.get('screen_name') or screen_name}",
            author_avatar=str(author.get("avatar_url") or ""),
            publish_time=format_rfc2822_timestamp(str(tweet.get("created_at") or "")),
            cover_url=cover,
            stats=stats,
            specs=specs,
            media=media_items,
            extra={"client": str(tweet.get("source") or "")},
        )

    async def _parse_vxtwitter(
        self, screen_name: str, tweet_id: str, ctx: ParseContext
    ) -> ParsedContent:
        endpoint = f"{ctx.config.vxtwitter_endpoint}/{screen_name}/status/{tweet_id}"
        resp = await ctx.http.get(endpoint, use_proxy=True)
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, dict) or not data.get("tweetID"):
            raise RuntimeError("VxTwitter returned empty response")

        media_items: list[MediaItem] = []
        cover = ""
        for entry in data.get("media_extended") or []:
            u = str(entry.get("url") or "")
            if entry.get("type") == "image" and u:
                cover = cover or u
                media_items.append(MediaItem(kind="image", url=u))
            elif entry.get("type") in {"video", "gif"} and u:
                thumb = str(entry.get("thumbnail_url") or "")
                cover = cover or thumb
                media_items.append(
                    MediaItem(
                        kind="video",
                        url=u,
                        thumbnail_url=thumb,
                        duration_seconds=(
                            float(entry["duration_millis"]) / 1000.0
                            if entry.get("duration_millis")
                            else None
                        ),
                    )
                )

        return ParsedContent(
            platform="twitter",
            platform_name=self.display_name,
            content_type="推文",
            url=str(
                data.get("tweetURL") or f"https://x.com/{screen_name}/status/{tweet_id}"
            ),
            body=str(data.get("text") or "").strip(),
            author_name=str(data.get("user_name") or screen_name),
            author_handle=f"@{data.get('user_screen_name') or screen_name}",
            author_avatar=str(data.get("user_profile_image_url") or ""),
            publish_time=format_rfc2822_timestamp(str(data.get("date") or "")),
            cover_url=cover,
            stats=[
                StatItem("回复", format_count(data.get("replies", 0))),
                StatItem("转推", format_count(data.get("retweets", 0))),
                StatItem("点赞", format_count(data.get("likes", 0))),
            ],
            media=media_items,
        )

    async def _parse_html_fallback(self, url: str, ctx: ParseContext) -> ParsedContent:
        # First-party X oEmbed API (no third-party relay required).
        canonical = re.sub(
            r"^https?://(?:www\.|mobile\.)?(?:twitter|x)\.com",
            "https://x.com",
            url,
        )
        try:
            oembed_resp = await ctx.http.get(
                "https://publish.twitter.com/oembed",
                use_proxy=True,
                params={"url": canonical, "omit_script": "1"},
            )
            if oembed_resp.status_code == 200:
                data = oembed_resp.json()
                author_name = str(data.get("author_name") or "").strip()
                author_url = str(data.get("author_url") or "").strip()
                handle = author_url.rstrip("/").rsplit("/", 1)[-1] if author_url else ""
                soup = BeautifulSoup(str(data.get("html") or ""), "lxml")
                p_el = soup.find("p")
                for br in p_el.find_all("br") if p_el else []:
                    br.replace_with("\n")
                text = p_el.get_text("", strip=False).strip() if p_el else ""
                # Strip trailing pic.twitter.com link noise from oEmbed blockquote text.
                text = re.sub(r"\s*pic\.twitter\.com/\S+$", "", text).strip()
                date_links = soup.select("blockquote > a")
                publish_time = date_links[-1].get_text(strip=True) if date_links else ""
                if text or author_name:
                    return ParsedContent(
                        platform="twitter",
                        platform_name=self.display_name,
                        content_type="推文",
                        url=str(data.get("url") or canonical),
                        body=text,
                        author_name=author_name or handle,
                        author_handle=f"@{handle}" if handle else "",
                        publish_time=publish_time,
                    )
        except Exception:
            pass

        headers = {}
        cookie = await ctx.cookies.get_cookie("twitter")
        if cookie:
            headers["Cookie"] = cookie
        resp = await ctx.http.get(url, use_proxy=True, headers=headers)
        meta = extract_og_meta(resp.text)
        title = meta.get("og:title") or meta.get("page_title") or ""
        desc = meta.get("og:description") or ""
        if (not title and not desc) or (title.strip() == "X" and not desc):
            raise RuntimeError(
                "X 原站返回客户端页面，需开启公共接口或提供已登录浏览器环境"
            )
        return ParsedContent(
            platform="twitter",
            platform_name=self.display_name,
            content_type="推文",
            url=url,
            title=title,
            body=desc,
            cover_url=meta.get("og:image", ""),
        )
