"""Weibo parser using m.weibo.cn JSON API with automatic visitor cookies."""

from __future__ import annotations

import re
from urllib.parse import urlparse

from ..core.http_client import MOBILE_USER_AGENT
from ..core.models import (
    CommentItem,
    ExtractedSource,
    MediaItem,
    ParsedContent,
    SpecItem,
    StatItem,
)
from .base import (
    BaseParser,
    ParseContext,
    clean_html_text,
    format_count,
    format_rfc2822_timestamp,
)

STATUS_ID_PATTERN = re.compile(r"/(?:status|detail|\d+)/([A-Za-z0-9]+)")
HASHTAG_PATTERN = re.compile(r"#([^#\n]{1,30})#")


class WeiboParser(BaseParser):
    """Parser for weibo.com / m.weibo.cn / weibo.cn posts."""

    platform_id = "weibo"
    display_name = "微博"

    def match(self, url: str) -> bool:
        host = (urlparse(url).hostname or "").lower()
        return any(
            domain == host or host.endswith(f".{domain}")
            for domain in ("weibo.com", "weibo.cn", "t.cn")
        )

    async def parse(
        self,
        url: str,
        source: ExtractedSource,
        ctx: ParseContext,
    ) -> ParsedContent:
        match = STATUS_ID_PATTERN.search(urlparse(url).path)
        if not match:
            raise ValueError(f"Unsupported Weibo URL: {url}")
        weibo_id = match.group(1)
        cookie = await ctx.cookies.get_cookie("weibo")
        headers = {
            "User-Agent": MOBILE_USER_AGENT,
            "Referer": f"https://m.weibo.cn/detail/{weibo_id}",
            "X-Requested-With": "XMLHttpRequest",
            "MWeibo-Pwa": "1",
        }
        if cookie:
            headers["Cookie"] = cookie

        resp = await ctx.http.get(
            "https://m.weibo.cn/statuses/show",
            headers=headers,
            params={"id": weibo_id},
        )
        payload = resp.json()
        data = payload.get("data")
        if payload.get("ok") != 1 or not isinstance(data, dict):
            raise RuntimeError(f"Weibo API returned error: {payload.get('msg')}")

        user = data.get("user") or {}
        body = clean_html_text(str(data.get("text") or ""))
        retweet = data.get("retweeted_status")
        if isinstance(retweet, dict):
            r_user = (retweet.get("user") or {}).get("screen_name") or ""
            r_text = clean_html_text(str(retweet.get("text") or ""))
            body += f"\n\n转发 @{r_user}：{r_text}"

        pics_source = (
            data.get("pics")
            or (retweet.get("pics") if isinstance(retweet, dict) else [])
            or []
        )
        images: list[str] = []
        media: list[MediaItem] = []
        for pic in pics_source:
            if ctx.config.image_quality == "low":
                chosen = pic.get("url") or (pic.get("large") or {}).get("url") or ""
            else:
                chosen = (pic.get("large") or {}).get("url") or pic.get("url") or ""
            if chosen:
                images.append(str(chosen))
                media.append(
                    MediaItem(
                        kind="image", url=str(chosen), referer="https://weibo.com/"
                    )
                )

        page_info = data.get("page_info") or {}
        cover = images[0] if images else ""
        if page_info.get("type") == "video":
            pic_url = ((page_info.get("page_pic") or {}).get("url")) or ""
            if pic_url and not cover:
                cover = str(pic_url)
            urls = page_info.get("urls") or {}
            vq = ctx.config.video_quality
            order = (
                ("mp4_ld_mp4", "mp4_hd_mp4", "mp4_720p_mp4")
                if vq == "360p"
                else (
                    ("mp4_hd_mp4", "mp4_720p_mp4", "mp4_ld_mp4")
                    if vq == "480p"
                    else ("mp4_720p_mp4", "mp4_hd_mp4", "mp4_ld_mp4")
                )
            )
            vid_url = (
                next((urls.get(k) for k in order if urls.get(k)), "")
                or ((page_info.get("media_info") or {}).get("stream_url"))
                or ""
            )
            dur = (page_info.get("media_info") or {}).get("duration")
            if vid_url:
                media.append(
                    MediaItem(
                        kind="video",
                        url=str(vid_url),
                        referer="https://weibo.com/",
                        duration_seconds=float(dur) if dur else None,
                    )
                )

        comments: list[CommentItem] = []
        if ctx.config.show_hot_comments and data.get("id"):
            comments = await self._fetch_hot_comments(str(data["id"]), headers, ctx)

        tags = HASHTAG_PATTERN.findall(body)[:6]
        specs: list[SpecItem] = []
        if data.get("region_name"):
            specs.append(
                SpecItem("IP属地", str(data["region_name"]).replace("发布于 ", ""))
            )

        verified_reason = str(user.get("verified_reason") or "").strip()
        if len(verified_reason) > 20:
            verified_reason = verified_reason[:19].rstrip() + "…"

        return ParsedContent(
            platform="weibo",
            platform_name=self.display_name,
            content_type="视频微博" if page_info.get("type") == "video" else "微博",
            url=f"https://m.weibo.cn/detail/{data.get('id') or weibo_id}",
            body=body,
            author_name=str(user.get("screen_name") or ""),
            author_avatar=str(
                user.get("avatar_hd") or user.get("profile_image_url") or ""
            ),
            author_badge=verified_reason,
            publish_time=format_rfc2822_timestamp(str(data.get("created_at") or "")),
            cover_url=cover,
            cover_referer="https://weibo.com/",
            stats=[
                StatItem("转发", format_count(data.get("reposts_count", 0))),
                StatItem("评论", format_count(data.get("comments_count", 0))),
                StatItem("点赞", format_count(data.get("attitudes_count", 0))),
            ],
            specs=specs,
            tags=tags,
            comments=comments,
            media=media,
            extra={"source": str(data.get("source") or "")},
        )

    async def _fetch_hot_comments(
        self, mid: str, headers: dict[str, str], ctx: ParseContext
    ) -> list[CommentItem]:
        try:
            resp = await ctx.http.get(
                "https://m.weibo.cn/comments/hotflow",
                headers=headers,
                params={"id": mid, "mid": mid, "max_id_type": 0},
            )
            items = ((resp.json().get("data") or {}).get("data")) or []
            results: list[CommentItem] = []
            for item in items[: ctx.config.max_comments]:
                user = item.get("user") or {}
                text = clean_html_text(str(item.get("text") or ""))
                if not text:
                    continue
                results.append(
                    CommentItem(
                        author=str(user.get("screen_name") or "网友"),
                        text=text,
                        likes=f"👍 {format_count(item.get('like_count', 0))}",
                        avatar_url=str(user.get("profile_image_url") or ""),
                    )
                )
            return results
        except Exception:
            return []
