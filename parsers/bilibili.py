"""Bilibili parser supporting videos (BV/av), dynamic/opus posts, and articles (cv)."""

from __future__ import annotations

import hashlib
import re
import time
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

from ..core.http_client import DEFAULT_USER_AGENT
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
    format_count,
    format_duration,
    format_timestamp,
)

BV_PATTERN = re.compile(r"BV[0-9A-Za-z]{10}")
AV_PATTERN = re.compile(r"/video/av(\d+)", re.IGNORECASE)
CV_PATTERN = re.compile(r"/read/cv(\d+)", re.IGNORECASE)
OPUS_PATTERN = re.compile(r"(?:opus|t\.bilibili\.com)/(\d+)", re.IGNORECASE)

MIXIN_KEY_ENC_TAB = [
    46,
    47,
    18,
    2,
    53,
    8,
    23,
    32,
    15,
    50,
    10,
    31,
    58,
    3,
    45,
    35,
    27,
    43,
    5,
    49,
    33,
    9,
    42,
    19,
    29,
    28,
    14,
    39,
    12,
    38,
    41,
    13,
    37,
    48,
    7,
    16,
    24,
    55,
    40,
    61,
    26,
    17,
    0,
    1,
    60,
    51,
    30,
    4,
    22,
    25,
    54,
    21,
    56,
    59,
    6,
    63,
    57,
    62,
    11,
    36,
    20,
    34,
    44,
    52,
]


def _sign_wbi(params: dict[str, Any], img_key: str, sub_key: str) -> dict[str, Any]:
    raw_key = img_key + sub_key
    mixin_key = "".join(raw_key[i] for i in MIXIN_KEY_ENC_TAB if i < len(raw_key))[:32]
    signed = {k: str(v) for k, v in params.items()}
    signed["wts"] = str(int(time.time()))
    filtered = {
        k: "".join(ch for ch in v if ch not in "!'()*")
        for k, v in sorted(signed.items())
    }
    query = urlencode(filtered)
    signed["w_rid"] = hashlib.md5((query + mixin_key).encode("utf-8")).hexdigest()
    return signed


def _fix_url(url: str) -> str:
    if url.startswith("//"):
        return f"https:{url}"
    if url.startswith("http://") and "hdslb.com" in url:
        return "https://" + url[len("http://") :]
    return url


class BilibiliParser(BaseParser):
    """Parser for bilibili.com videos, articles, and dynamic/opus posts."""

    platform_id = "bilibili"
    display_name = "B站"

    def match(self, url: str) -> bool:
        host = (urlparse(url).hostname or "").lower()
        return any(
            domain == host or host.endswith(f".{domain}")
            for domain in ("bilibili.com", "b23.tv", "bili2233.cn")
        )

    async def parse(
        self,
        url: str,
        source: ExtractedSource,
        ctx: ParseContext,
    ) -> ParsedContent:
        cookie = await ctx.cookies.get_cookie("bilibili")
        headers = {
            "User-Agent": DEFAULT_USER_AGENT,
            "Referer": "https://www.bilibili.com/",
        }
        if cookie:
            headers["Cookie"] = cookie

        if bv_match := BV_PATTERN.search(url):
            return await self._parse_video(
                url, headers, ctx, bvid=bv_match.group(0), aid=None
            )
        if av_match := AV_PATTERN.search(url):
            return await self._parse_video(
                url, headers, ctx, bvid=None, aid=av_match.group(1)
            )
        if cv_match := CV_PATTERN.search(url):
            return await self._parse_article(url, headers, ctx, cv_id=cv_match.group(1))
        if opus_match := OPUS_PATTERN.search(url):
            return await self._parse_dynamic(
                url, headers, ctx, dyn_id=opus_match.group(1)
            )

        raise ValueError(f"Unsupported Bilibili URL pattern: {url}")

    async def _parse_video(
        self,
        url: str,
        headers: dict[str, str],
        ctx: ParseContext,
        *,
        bvid: str | None,
        aid: str | None,
    ) -> ParsedContent:
        params: dict[str, Any] = {"bvid": bvid} if bvid else {"aid": aid}
        resp = await ctx.http.get(
            "https://api.bilibili.com/x/web-interface/view",
            headers=headers,
            params=params,
        )
        payload = resp.json()
        if payload.get("code") != 0 or not payload.get("data"):
            raise RuntimeError(f"Bilibili view API error: {payload.get('message')}")
        data = payload["data"]
        owner = data.get("owner") or {}
        stat = data.get("stat") or {}
        pages = data.get("pages") or []
        duration = int(data.get("duration") or 0)
        resolved_bvid = str(data.get("bvid") or bvid or "")
        resolved_aid = data.get("aid")
        cid = data.get("cid")
        page_idx = 1
        qs = parse_qs(urlparse(url).query)
        if qs.get("p") and qs["p"][0].isdigit():
            page_idx = max(1, int(qs["p"][0]))
            if page_idx <= len(pages):
                cid = pages[page_idx - 1].get("cid") or cid
                duration = int(pages[page_idx - 1].get("duration") or duration)

        canonical_url = (
            f"https://www.bilibili.com/video/{resolved_bvid}" if resolved_bvid else url
        )
        if page_idx > 1:
            canonical_url += f"?p={page_idx}"

        dim = data.get("dimension") or {}
        specs: list[SpecItem] = []
        if duration:
            specs.append(SpecItem("时长", format_duration(duration)))
        if dim.get("width") and dim.get("height"):
            specs.append(SpecItem("分辨率", f"{dim['width']}×{dim['height']}"))
        if len(pages) > 1:
            specs.append(SpecItem("分P", f"{page_idx}/{len(pages)}"))
        if data.get("tname"):
            specs.append(SpecItem("分区", str(data["tname"])))
        if resolved_bvid:
            specs.append(SpecItem("BV号", resolved_bvid))

        stats = [
            StatItem("播放", format_count(stat.get("view", 0))),
            StatItem("弹幕", format_count(stat.get("danmaku", 0))),
            StatItem("点赞", format_count(stat.get("like", 0))),
            StatItem("投币", format_count(stat.get("coin", 0))),
            StatItem("收藏", format_count(stat.get("favorite", 0))),
            StatItem("评论", format_count(stat.get("reply", 0))),
        ]

        tags: list[str] = []
        if resolved_bvid:
            tags = await self._fetch_tags(resolved_bvid, headers, ctx)

        comments: list[CommentItem] = []
        if ctx.config.show_hot_comments and resolved_aid:
            comments = await self._fetch_replies(
                oid=str(resolved_aid), rtype=1, headers=headers, ctx=ctx
            )

        media: list[MediaItem] = []
        if (
            ctx.config.download_video
            and cid
            and resolved_bvid
            and duration <= ctx.config.max_video_seconds
        ):
            play_url = await self._fetch_progressive_mp4(
                resolved_bvid, int(cid), headers, ctx
            )
            if play_url:
                media.append(
                    MediaItem(
                        kind="video",
                        url=play_url,
                        referer="https://www.bilibili.com/",
                        duration_seconds=float(duration),
                    )
                )

        transcript = ""
        if ctx.config.enable_llm_summary and cid and resolved_bvid:
            transcript = await self._fetch_subtitle_text(
                resolved_bvid, int(cid), headers, ctx
            )

        return ParsedContent(
            platform="bilibili",
            platform_name=self.display_name,
            content_type="视频",
            url=canonical_url,
            title=str(data.get("title") or ""),
            body=str(data.get("desc") or "").strip(),
            author_name=str(owner.get("name") or ""),
            author_handle=f"UID {owner['mid']}" if owner.get("mid") else "",
            author_avatar=_fix_url(str(owner.get("face") or "")),
            publish_time=format_timestamp(data.get("pubdate")),
            cover_url=_fix_url(str(data.get("pic") or "")),
            cover_referer="https://www.bilibili.com/",
            stats=stats,
            specs=specs,
            tags=tags,
            comments=comments,
            media=media,
            transcript_text=transcript,
            extra={"duration": format_duration(duration)},
        )

    async def _fetch_tags(
        self, bvid: str, headers: dict[str, str], ctx: ParseContext
    ) -> list[str]:
        try:
            resp = await ctx.http.get(
                "https://api.bilibili.com/x/web-interface/view/detail/tag",
                headers=headers,
                params={"bvid": bvid},
            )
            items = resp.json().get("data") or []
            return [str(t.get("tag_name")) for t in items[:8] if t.get("tag_name")]
        except Exception:
            return []

    async def _fetch_replies(
        self, *, oid: str, rtype: int, headers: dict[str, str], ctx: ParseContext
    ) -> list[CommentItem]:
        try:
            resp = await ctx.http.get(
                "https://api.bilibili.com/x/v2/reply",
                headers=headers,
                params={"type": rtype, "oid": oid, "sort": 2, "ps": 5, "pn": 1},
            )
            replies = (resp.json().get("data") or {}).get("replies") or []
            results: list[CommentItem] = []
            for rep in replies[: ctx.config.max_comments]:
                member = rep.get("member") or {}
                content = rep.get("content") or {}
                text = str(content.get("message") or "").strip()
                if not text:
                    continue
                results.append(
                    CommentItem(
                        author=str(member.get("uname") or "用户"),
                        text=text,
                        likes=f"👍 {format_count(rep.get('like', 0))}",
                        avatar_url=_fix_url(str(member.get("avatar") or "")),
                        time_text=format_timestamp(rep.get("ctime")),
                    )
                )
            return results
        except Exception:
            return []

    async def _fetch_progressive_mp4(
        self, bvid: str, cid: int, headers: dict[str, str], ctx: ParseContext
    ) -> str:
        """Fetch a single-stream progressive MP4 URL (zero ffmpeg dependency)."""
        qn = {"1080p": 80, "720p": 64, "480p": 32, "360p": 16}.get(
            ctx.config.video_quality, 64
        )
        params: dict[str, Any] = {
            "bvid": bvid,
            "cid": cid,
            "qn": qn,
            "fnval": 1,
            "platform": "html5",
            "high_quality": 1 if qn >= 64 else 0,
        }
        img_key, sub_key = await ctx.cookies.get_bilibili_wbi_keys()
        endpoint = "https://api.bilibili.com/x/player/playurl"
        if img_key and sub_key:
            params = _sign_wbi(params, img_key, sub_key)
            endpoint = "https://api.bilibili.com/x/player/wbi/playurl"
        try:
            resp = await ctx.http.get(endpoint, headers=headers, params=params)
            durl = (resp.json().get("data") or {}).get("durl") or []
            if durl and isinstance(durl[0], dict):
                return str(durl[0].get("url") or "")
        except Exception:
            return ""
        return ""

    async def _fetch_subtitle_text(
        self, bvid: str, cid: int, headers: dict[str, str], ctx: ParseContext
    ) -> str:
        try:
            resp = await ctx.http.get(
                "https://api.bilibili.com/x/player/v2",
                headers=headers,
                params={"bvid": bvid, "cid": cid},
            )
            subs = ((resp.json().get("data") or {}).get("subtitle") or {}).get(
                "subtitles"
            ) or []
            if not subs:
                return ""
            sub_url = _fix_url(str(subs[0].get("subtitle_url") or ""))
            if not sub_url:
                return ""
            sub_resp = await ctx.http.get(sub_url, headers=headers)
            body = sub_resp.json().get("body") or []
            return " ".join(
                str(line.get("content") or "").strip()
                for line in body
                if line.get("content")
            )[:4000]
        except Exception:
            return ""

    async def _parse_article(
        self, url: str, headers: dict[str, str], ctx: ParseContext, *, cv_id: str
    ) -> ParsedContent:
        resp = await ctx.http.get(
            "https://api.bilibili.com/x/article/viewinfo",
            headers=headers,
            params={"id": cv_id},
        )
        payload = resp.json()
        if payload.get("code") != 0 or not payload.get("data"):
            raise RuntimeError(f"Bilibili article API error: {payload.get('message')}")
        data = payload["data"]
        stats_raw = data.get("stats") or {}
        images = [_fix_url(str(u)) for u in (data.get("image_urls") or []) if u]
        cover = images[0] if images else ""
        media = [
            MediaItem(kind="image", url=u, referer="https://www.bilibili.com/")
            for u in images
        ]
        comments = []
        if ctx.config.show_hot_comments:
            comments = await self._fetch_replies(
                oid=cv_id, rtype=12, headers=headers, ctx=ctx
            )
        return ParsedContent(
            platform="bilibili",
            platform_name=self.display_name,
            content_type="专栏",
            url=f"https://www.bilibili.com/read/cv{cv_id}",
            title=str(data.get("title") or ""),
            body=str(data.get("summary") or "").strip(),
            author_name=str(data.get("author_name") or ""),
            publish_time=format_timestamp(
                data.get("publish_time") or data.get("ctime")
            ),
            cover_url=cover,
            cover_referer="https://www.bilibili.com/",
            stats=[
                StatItem("阅读", format_count(stats_raw.get("view", 0))),
                StatItem("点赞", format_count(stats_raw.get("like", 0))),
                StatItem("投币", format_count(stats_raw.get("coin", 0))),
                StatItem("收藏", format_count(stats_raw.get("favorite", 0))),
                StatItem("评论", format_count(stats_raw.get("reply", 0))),
            ],
            specs=[SpecItem("CV号", f"cv{cv_id}")],
            comments=comments,
            media=media,
        )

    async def _parse_dynamic(
        self, url: str, headers: dict[str, str], ctx: ParseContext, *, dyn_id: str
    ) -> ParsedContent:
        resp = await ctx.http.get(
            "https://api.bilibili.com/x/polymer/web-dynamic/v1/detail",
            headers=headers,
            params={"id": dyn_id, "features": "itemOpusStyle"},
        )
        payload = resp.json()
        item = (payload.get("data") or {}).get("item")
        if payload.get("code") != 0 or not item:
            raise RuntimeError(f"Bilibili dynamic API error: {payload.get('message')}")
        modules = item.get("modules") or {}
        author = modules.get("module_author") or {}
        dynamic = modules.get("module_dynamic") or {}
        stat = modules.get("module_stat") or {}
        desc_text = str(((dynamic.get("desc") or {}).get("text")) or "").strip()
        major = dynamic.get("major") or {}
        title = ""
        images: list[str] = []
        if major.get("type") == "MAJOR_TYPE_DRAW":
            images = [
                _fix_url(str(it.get("src") or ""))
                for it in ((major.get("draw") or {}).get("items") or [])
                if it.get("src")
            ]
        elif major.get("type") == "MAJOR_TYPE_OPUS":
            opus = major.get("opus") or {}
            title = str(opus.get("title") or "")
            summary = opus.get("summary") or {}
            if summary.get("text"):
                desc_text = str(summary["text"]).strip()
            images = [
                _fix_url(str(p.get("url") or ""))
                for p in (opus.get("pics") or [])
                if p.get("url")
            ]
        elif major.get("type") == "MAJOR_TYPE_ARCHIVE":
            archive = major.get("archive") or {}
            title = str(archive.get("title") or "")
            desc_text = desc_text or str(archive.get("desc") or "")
            if archive.get("cover"):
                images.append(_fix_url(str(archive["cover"])))

        basic = item.get("basic") or {}
        comment_oid = str(basic.get("comment_id_str") or dyn_id)
        comment_type = int(basic.get("comment_type") or 17)
        comments = []
        if ctx.config.show_hot_comments:
            comments = await self._fetch_replies(
                oid=comment_oid, rtype=comment_type, headers=headers, ctx=ctx
            )

        return ParsedContent(
            platform="bilibili",
            platform_name=self.display_name,
            content_type="动态",
            url=f"https://www.bilibili.com/opus/{dyn_id}",
            title=title,
            body=desc_text,
            author_name=str(author.get("name") or ""),
            author_handle=f"UID {author['mid']}" if author.get("mid") else "",
            author_avatar=_fix_url(str(author.get("face") or "")),
            publish_time=str(
                author.get("pub_time") or format_timestamp(author.get("pub_ts"))
            ),
            cover_url=images[0] if images else "",
            cover_referer="https://www.bilibili.com/",
            stats=[
                StatItem(
                    "点赞", format_count((stat.get("like") or {}).get("count", 0))
                ),
                StatItem(
                    "评论", format_count((stat.get("comment") or {}).get("count", 0))
                ),
                StatItem(
                    "转发", format_count((stat.get("forward") or {}).get("count", 0))
                ),
            ],
            comments=comments,
            media=[
                MediaItem(kind="image", url=u, referer="https://www.bilibili.com/")
                for u in images
            ],
        )
