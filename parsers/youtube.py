"""YouTube parser using watch page metadata and optional oEmbed public API."""

from __future__ import annotations

import re
from urllib.parse import parse_qs, urlparse

from ..core.models import ExtractedSource, ParsedContent, SpecItem, StatItem
from .base import (
    BaseParser,
    ParseContext,
    extract_assigned_json,
    extract_og_meta,
    format_count,
    format_duration,
)

VIDEO_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{11}$")
SHORTS_PATTERN = re.compile(r"/(?:shorts|live|embed)/([A-Za-z0-9_-]{11})")


def _extract_youtube_id(url: str) -> str:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if host == "youtu.be":
        candidate = parsed.path.strip("/").split("/", 1)[0]
        return candidate if VIDEO_ID_PATTERN.match(candidate) else ""
    qs = parse_qs(parsed.query)
    if qs.get("v") and VIDEO_ID_PATTERN.match(qs["v"][0]):
        return qs["v"][0]
    if m := SHORTS_PATTERN.search(parsed.path):
        return m.group(1)
    return ""


class YouTubeParser(BaseParser):
    """Parser for youtube.com / youtu.be video links."""

    platform_id = "youtube"
    display_name = "YouTube"

    def match(self, url: str) -> bool:
        host = (urlparse(url).hostname or "").lower()
        return any(
            domain == host or host.endswith(f".{domain}")
            for domain in ("youtube.com", "youtu.be")
        )

    async def parse(
        self,
        url: str,
        source: ExtractedSource,
        ctx: ParseContext,
    ) -> ParsedContent:
        video_id = _extract_youtube_id(url)
        if not video_id:
            raise ValueError(f"Unsupported YouTube URL: {url}")
        canonical_url = f"https://www.youtube.com/watch?v={video_id}"
        thumbnail = f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"

        title = ""
        author = ""
        body = ""
        publish_time = ""
        duration_sec = 0
        stats: list[StatItem] = []
        specs: list[SpecItem] = [SpecItem("视频ID", video_id)]
        tags: list[str] = []

        try:
            resp = await ctx.http.get(
                canonical_url,
                use_proxy=True,
                headers={"Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"},
            )
            player = extract_assigned_json(
                resp.text, "var ytInitialPlayerResponse ="
            ) or extract_assigned_json(resp.text, "ytInitialPlayerResponse =")
            if isinstance(player, dict):
                vd = player.get("videoDetails") or {}
                micro = (player.get("microformat") or {}).get(
                    "playerMicroformatRenderer"
                ) or {}
                title = str(vd.get("title") or "")
                author = str(vd.get("author") or "")
                body = str(vd.get("shortDescription") or "").strip()
                duration_sec = int(vd.get("lengthSeconds") or 0)
                if vd.get("viewCount"):
                    stats.append(StatItem("观看", format_count(vd["viewCount"])))
                if micro.get("publishDate"):
                    publish_time = str(micro["publishDate"])
                if micro.get("category"):
                    specs.append(SpecItem("分区", str(micro["category"])))
                tags = [str(k) for k in (vd.get("keywords") or [])[:8]]
                thumbs = ((vd.get("thumbnail") or {}).get("thumbnails")) or []
                if thumbs:
                    thumbnail = str(thumbs[-1].get("url") or thumbnail)
            if not title:
                meta = extract_og_meta(resp.text)
                candidate = meta.get("og:title") or meta.get("page_title") or ""
                if candidate.strip() not in {"- YouTube", "YouTube"}:
                    title = candidate
                body = body or meta.get("og:description") or ""
                thumbnail = meta.get("og:image") or thumbnail
        except Exception:
            pass

        # Use YouTube's own first-party oEmbed endpoint (no third-party relay).
        if not title or not author:
            try:
                oembed = await ctx.http.get(
                    "https://www.youtube.com/oembed",
                    use_proxy=True,
                    params={"url": canonical_url, "format": "json"},
                )
                if oembed.status_code == 200:
                    data = oembed.json()
                    title = title or str(data.get("title") or "")
                    author = author or str(data.get("author_name") or "")
                    thumbnail = str(data.get("thumbnail_url") or thumbnail)
            except Exception:
                pass

        if not title:
            raise RuntimeError("Failed to extract YouTube video metadata")
        if duration_sec:
            specs.insert(0, SpecItem("时长", format_duration(duration_sec)))

        return ParsedContent(
            platform="youtube",
            platform_name=self.display_name,
            content_type="Shorts" if "/shorts/" in url else "视频",
            url=canonical_url,
            title=title,
            body=body,
            author_name=author,
            publish_time=publish_time,
            cover_url=thumbnail,
            stats=stats,
            specs=specs,
            tags=tags,
            extra={"duration": format_duration(duration_sec)} if duration_sec else {},
        )
