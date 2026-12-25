"""Douyin parser supporting share links, videos, and image notes."""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import parse_qs, urlparse

from ..core.http_client import MOBILE_USER_AGENT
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
    extract_assigned_json,
    extract_og_meta,
    format_count,
    format_duration,
    format_timestamp,
)

AWEME_ID_PATTERN = re.compile(r"/(?:video|note|share/video|share/note)/(\d+)")


def _find_aweme_dict(obj: Any) -> dict[str, Any] | None:
    if isinstance(obj, dict):
        if "aweme_detail" in obj and isinstance(obj["aweme_detail"], dict):
            return obj["aweme_detail"]
        if (
            "item_list" in obj
            and isinstance(obj["item_list"], list)
            and obj["item_list"]
        ):
            first = obj["item_list"][0]
            if isinstance(first, dict) and ("desc" in first or "author" in first):
                return first
        if "videoInfoRes" in obj and isinstance(obj["videoInfoRes"], dict):
            items = obj["videoInfoRes"].get("item_list") or []
            if items and isinstance(items[0], dict):
                return items[0]
        for val in obj.values():
            found = _find_aweme_dict(val)
            if found:
                return found
    elif isinstance(obj, list):
        for elem in obj:
            found = _find_aweme_dict(elem)
            if found:
                return found
    return None


class DouyinParser(BaseParser):
    """Parser for douyin.com / v.douyin.com / iesdouyin.com links."""

    platform_id = "douyin"
    display_name = "抖音"

    def match(self, url: str) -> bool:
        host = (urlparse(url).hostname or "").lower()
        return any(
            domain == host or host.endswith(f".{domain}")
            for domain in ("douyin.com", "iesdouyin.com")
        )

    async def parse(
        self,
        url: str,
        source: ExtractedSource,
        ctx: ParseContext,
    ) -> ParsedContent:
        parsed = urlparse(url)
        qs = parse_qs(parsed.query)
        aweme_id = ""
        if m := AWEME_ID_PATTERN.search(parsed.path):
            aweme_id = m.group(1)
        elif qs.get("modal_id"):
            aweme_id = qs["modal_id"][0]

        cookie = await ctx.cookies.get_cookie("douyin")
        headers = {
            "User-Agent": MOBILE_USER_AGENT,
            "Referer": "https://www.iesdouyin.com/",
        }
        if cookie:
            headers["Cookie"] = cookie

        target_url = (
            f"https://www.iesdouyin.com/share/video/{aweme_id}/" if aweme_id else url
        )
        resp = await ctx.http.get(target_url, headers=headers)
        page_html = resp.text

        router_data = extract_assigned_json(
            page_html, "window._ROUTER_DATA ="
        ) or extract_assigned_json(page_html, "RENDER_DATA")
        item = _find_aweme_dict(router_data) if router_data else None
        if item:
            return self._from_item(item, aweme_id, url)

        # Fallback: inspect escaped JSON script tags or OpenGraph meta.
        if m_json := re.search(r'id="RENDER_DATA"[^>]*>([^<]+)</script>', page_html):
            from urllib.parse import unquote

            try:
                decoded = json.loads(unquote(m_json.group(1)))
                found = _find_aweme_dict(decoded)
                if found:
                    return self._from_item(found, aweme_id, url)
            except Exception:
                pass

        meta = extract_og_meta(page_html)
        title = (
            meta.get("og:title") or source.hint_title or meta.get("page_title") or ""
        )
        desc = meta.get("og:description") or source.hint_desc or ""
        if not title and not desc:
            raise RuntimeError("Douyin share page returned no parseable metadata")
        canonical = f"https://www.douyin.com/video/{aweme_id}" if aweme_id else url
        return ParsedContent(
            platform="douyin",
            platform_name=self.display_name,
            content_type="视频",
            url=canonical,
            title=title,
            body=desc,
            cover_url=meta.get("og:image") or source.hint_cover or "",
            cover_referer="https://www.douyin.com/",
        )

    def _from_item(
        self, item: dict[str, Any], aweme_id: str, original_url: str
    ) -> ParsedContent:
        resolved_id = str(item.get("aweme_id") or aweme_id or "")
        author = item.get("author") or {}
        stats_raw = item.get("statistics") or {}
        video = item.get("video") or {}
        music = item.get("music") or {}
        images_raw = item.get("images") or []

        duration_ms = int(video.get("duration") or 0)
        duration_sec = (
            duration_ms / 1000.0 if duration_ms > 1000 else float(duration_ms)
        )

        media: list[MediaItem] = []
        cover = ""
        is_note = bool(images_raw)
        if is_note:
            for img in images_raw:
                urls = img.get("url_list") or []
                if urls:
                    u = str(urls[0])
                    cover = cover or u
                    media.append(
                        MediaItem(
                            kind="image", url=u, referer="https://www.douyin.com/"
                        )
                    )
        else:
            cover_urls = (video.get("cover") or {}).get("url_list") or []
            if cover_urls:
                cover = str(cover_urls[0])
            play_urls = (video.get("play_addr") or {}).get("url_list") or []
            if play_urls:
                # Replace watermarked endpoint when standard play path is present.
                play_url = str(play_urls[0]).replace("playwm", "play")
                media.append(
                    MediaItem(
                        kind="video",
                        url=play_url,
                        referer="https://www.douyin.com/",
                        duration_seconds=duration_sec or None,
                    )
                )

        avatar_urls = (author.get("avatar_thumb") or {}).get("url_list") or []
        avatar = str(avatar_urls[0]) if avatar_urls else ""

        tags = [
            str(t.get("hashtag_name"))
            for t in (item.get("text_extra") or [])
            if isinstance(t, dict) and t.get("hashtag_name")
        ][:6]

        specs: list[SpecItem] = []
        if duration_sec and not is_note:
            specs.append(SpecItem("时长", format_duration(duration_sec)))
        if music.get("title"):
            specs.append(SpecItem("配乐", str(music["title"])[:24]))
        if is_note:
            specs.append(SpecItem("图集", f"{len(images_raw)} 张"))

        canonical = (
            f"https://www.douyin.com/{'note' if is_note else 'video'}/{resolved_id}"
            if resolved_id
            else original_url
        )

        desc_text = str(item.get("desc") or "").strip()
        return ParsedContent(
            platform="douyin",
            platform_name=self.display_name,
            content_type="图文" if is_note else "视频",
            url=canonical,
            title=desc_text[:120],
            body=desc_text[120:].strip() if len(desc_text) > 120 else "",
            author_name=str(author.get("nickname") or ""),
            author_avatar=avatar,
            publish_time=format_timestamp(item.get("create_time")),
            cover_url=cover,
            cover_referer="https://www.douyin.com/",
            stats=[
                StatItem("点赞", format_count(stats_raw.get("digg_count", 0))),
                StatItem("评论", format_count(stats_raw.get("comment_count", 0))),
                StatItem("收藏", format_count(stats_raw.get("collect_count", 0))),
                StatItem("分享", format_count(stats_raw.get("share_count", 0))),
            ],
            specs=specs,
            tags=tags,
            media=media,
            extra={"duration": format_duration(duration_sec)} if duration_sec else {},
        )
