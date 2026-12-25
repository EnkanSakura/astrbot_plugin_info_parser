"""XiaoHongShu parser extracting notes from ``window.__INITIAL_STATE__`` or meta tags."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlparse

from ..core.http_client import DEFAULT_USER_AGENT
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
    format_timestamp,
)

NOTE_ID_PATTERN = re.compile(r"/(?:explore|discovery/item|notes?)/([0-9a-fA-F]{16,32})")


def _normalize_xhs_img(url: str) -> str:
    if url.startswith("http://"):
        return "https://" + url[len("http://") :]
    if url.startswith("//"):
        return f"https:{url}"
    return url


def _find_note_detail(state: dict[str, Any], note_id: str) -> dict[str, Any] | None:
    note_section = state.get("note") or {}
    detail_map = note_section.get("noteDetailMap") or {}
    if isinstance(detail_map, dict):
        if note_id and note_id in detail_map:
            entry = detail_map[note_id]
            if isinstance(entry, dict) and isinstance(entry.get("note"), dict):
                return entry["note"]
        for entry in detail_map.values():
            if isinstance(entry, dict) and isinstance(entry.get("note"), dict):
                return entry["note"]
    return None


class XiaoHongShuParser(BaseParser):
    """Parser for xiaohongshu.com / xhslink.com notes."""

    platform_id = "xiaohongshu"
    display_name = "小红书"

    def match(self, url: str) -> bool:
        host = (urlparse(url).hostname or "").lower()
        return any(
            domain == host or host.endswith(f".{domain}")
            for domain in ("xiaohongshu.com", "xhslink.com")
        )

    async def parse(
        self,
        url: str,
        source: ExtractedSource,
        ctx: ParseContext,
    ) -> ParsedContent:
        cookie = await ctx.cookies.get_cookie("xiaohongshu")
        headers = {
            "User-Agent": DEFAULT_USER_AGENT,
            "Referer": "https://www.xiaohongshu.com/",
        }
        if cookie:
            headers["Cookie"] = cookie

        resp = await ctx.http.get(url, headers=headers)
        final_url = str(resp.url)
        final_path = urlparse(final_url).path.lower()
        note_id = ""
        if m := NOTE_ID_PATTERN.search(urlparse(final_url).path):
            note_id = m.group(1)

        state = extract_assigned_json(resp.text, "window.__INITIAL_STATE__=")
        note = _find_note_detail(state, note_id) if isinstance(state, dict) else None
        if note:
            user = note.get("user") or {}
            interact = note.get("interactInfo") or {}
            note_type = "视频" if note.get("type") == "video" else "图文"
            media: list[MediaItem] = []
            cover = ""
            for img in note.get("imageList") or []:
                u = _normalize_xhs_img(
                    str(
                        img.get("urlDefault")
                        or img.get("urlPre")
                        or img.get("url")
                        or ""
                    )
                )
                if u:
                    cover = cover or u
                    media.append(
                        MediaItem(
                            kind="image",
                            url=u,
                            referer="https://www.xiaohongshu.com/",
                        )
                    )
            video_info = note.get("video") or {}
            if note.get("type") == "video":
                stream = (video_info.get("media") or {}).get("stream") or {}
                target_h = {"1080p": 1080, "720p": 720, "480p": 480, "360p": 360}.get(
                    ctx.config.video_quality, 720
                )
                candidates: list[dict[str, Any]] = []
                for key in ("h264", "EF4", "EF5", "h265", *stream.keys()):
                    entries = stream.get(key)
                    if not isinstance(entries, list):
                        continue
                    for entry in entries:
                        if isinstance(entry, dict) and (
                            entry.get("masterUrl") or entry.get("backupUrls")
                        ):
                            candidates.append(entry)
                picked: dict[str, Any] | None = None
                if candidates:
                    picked = min(
                        candidates,
                        key=lambda e: abs(int(e.get("height") or target_h) - target_h),
                    )
                if picked is not None:
                    raw_vid = str(
                        picked.get("masterUrl") or (picked.get("backupUrls") or [""])[0]
                    )
                    if raw_vid:
                        media.append(
                            MediaItem(
                                kind="video",
                                url=_normalize_xhs_img(raw_vid),
                                referer="https://www.xiaohongshu.com/",
                                duration_seconds=(
                                    float(picked["duration"]) / 1000.0
                                    if picked.get("duration")
                                    else None
                                ),
                            )
                        )
            tags = [
                str(t.get("name"))
                for t in (note.get("tagList") or [])[:8]
                if isinstance(t, dict) and t.get("name")
            ]
            specs = []
            if note.get("ipLocation"):
                specs.append(SpecItem("IP属地", str(note["ipLocation"])))
            if len(media) > 1:
                specs.append(SpecItem("媒体", f"{len(media)} 项"))

            canonical = (
                f"https://www.xiaohongshu.com/explore/{note_id}" if note_id else url
            )
            return ParsedContent(
                platform="xiaohongshu",
                platform_name=self.display_name,
                content_type=note_type,
                url=canonical,
                title=str(note.get("title") or "").strip(),
                body=re.sub(
                    r"\s*#[^#\n]+\[话题\]#", "", str(note.get("desc") or "")
                ).strip(),
                author_name=str(user.get("nickname") or ""),
                author_avatar=_normalize_xhs_img(str(user.get("avatar") or "")),
                publish_time=format_timestamp(note.get("time")),
                cover_url=cover,
                cover_referer="https://www.xiaohongshu.com/",
                stats=[
                    StatItem("点赞", format_count(interact.get("likedCount", 0))),
                    StatItem("收藏", format_count(interact.get("collectedCount", 0))),
                    StatItem("评论", format_count(interact.get("commentCount", 0))),
                    StatItem("分享", format_count(interact.get("shareCount", 0))),
                ],
                specs=specs,
                tags=tags,
                media=media,
            )

        if "/login" in final_path:
            raise RuntimeError("小红书链接需要登录 Cookie 或有效 xsec_token")

        meta = extract_og_meta(resp.text)
        title = (
            meta.get("og:title") or source.hint_title or meta.get("page_title") or ""
        )
        desc = meta.get("og:description") or source.hint_desc or ""
        if (not title and not desc) or (
            title.strip() in {"小红书 - 你的生活兴趣社区", "小红书"} and not desc
        ):
            raise RuntimeError("小红书页面需要登录 Cookie 或有效 xsec_token")
        return ParsedContent(
            platform="xiaohongshu",
            platform_name=self.display_name,
            content_type="笔记",
            url=url,
            title=title.replace(" - 小红书", ""),
            body=desc,
            cover_url=_normalize_xhs_img(
                meta.get("og:image") or source.hint_cover or ""
            ),
            cover_referer="https://www.xiaohongshu.com/",
        )
