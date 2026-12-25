"""Baidu Tieba post parser (tieba.baidu.com)."""

from __future__ import annotations

import re
from urllib.parse import urlparse

from bs4 import BeautifulSoup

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
    clean_html_text,
    extract_og_meta,
    format_count,
    format_timestamp,
)

POST_ID_PATTERN = re.compile(r"/p/(\d+)")


def _tieba_avatar(portrait: str) -> str:
    if not portrait:
        return ""
    if portrait.startswith(("http://", "https://")):
        return portrait
    return f"https://gss0.bdstatic.com/6LZ1dD3d1sgCo2Kml5_Y_D3/sys/portrait/item/{portrait}"


class TiebaParser(BaseParser):
    """Parser for tieba.baidu.com/p/<id> threads."""

    platform_id = "tieba"
    display_name = "百度贴吧"

    def match(self, url: str) -> bool:
        host = (urlparse(url).hostname or "").lower()
        return host == "tieba.baidu.com" or host.endswith(".tieba.baidu.com")

    async def parse(
        self,
        url: str,
        source: ExtractedSource,
        ctx: ParseContext,
    ) -> ParsedContent:
        match = POST_ID_PATTERN.search(urlparse(url).path)
        if not match:
            raise ValueError(f"Unsupported Tieba URL: {url}")
        tid = match.group(1)
        canonical_url = f"https://tieba.baidu.com/p/{tid}"

        cookie = await ctx.cookies.get_cookie("tieba")
        headers = {
            "User-Agent": DEFAULT_USER_AGENT,
            "Referer": canonical_url,
        }
        if cookie:
            headers["Cookie"] = cookie

        # Prefer structured mobile web JSON API (works even when PC returns SPA shell).
        try:
            api_resp = await ctx.http.get(
                "https://tieba.baidu.com/mg/p/getPbData",
                headers=headers,
                params={"kz": tid, "pn": "1", "rn": "10", "format": "json"},
            )
            payload = api_resp.json()
            data = payload.get("data") if isinstance(payload, dict) else None
            if isinstance(data, dict) and data.get("post_list"):
                return self._from_api(data, tid, canonical_url, ctx)
        except Exception:
            pass

        resp = await ctx.http.get(canonical_url, headers=headers)
        final_host = (urlparse(str(resp.url)).hostname or "").lower()
        page_html = resp.text
        soup = BeautifulSoup(page_html, "lxml")
        meta = extract_og_meta(page_html)

        title_el = soup.select_one("h1.core_title_txt, h3.core_title_txt")
        title = (
            title_el.get_text(strip=True)
            if title_el
            else (meta.get("og:title") or meta.get("page_title") or "")
        )
        title = re.sub(r"_百度贴吧$", "", title).strip()
        if (
            "wappass.baidu.com" in final_host
            or title in {"百度安全验证", "安全验证"}
            or "百度安全验证" in (meta.get("page_title") or "")
        ):
            raise RuntimeError("百度贴吧触发安全验证，需要配置 Cookie 或稍后重试")

        forum_el = soup.select_one("a.card_title_fname")
        forum_name = forum_el.get_text(strip=True) if forum_el else ""

        posts = soup.select("div.l_post")
        author_name = ""
        author_avatar = ""
        publish_time = ""
        body = ""
        media: list[MediaItem] = []
        comments: list[CommentItem] = []

        for idx, post in enumerate(posts):
            author_el = post.select_one("a.p_author_name")
            name = author_el.get_text(strip=True) if author_el else ""
            content_el = post.select_one("div.d_post_content")
            text = content_el.get_text("\n", strip=True) if content_el else ""
            if idx == 0:
                author_name = name
                body = text
                avatar_el = post.select_one("a.p_author_face img")
                if avatar_el:
                    author_avatar = str(
                        avatar_el.get("data-tb-lazyload") or avatar_el.get("src") or ""
                    )
                for tail in post.select("span.tail-info"):
                    txt = tail.get_text(strip=True)
                    if re.match(r"\d{4}-\d{2}-\d{2}", txt):
                        publish_time = txt
                        break
                if content_el:
                    for img in content_el.select("img.BDE_Image"):
                        src = str(img.get("src") or "").strip()
                        if src.startswith(("http://", "https://")):
                            media.append(
                                MediaItem(
                                    kind="image",
                                    url=src,
                                    referer="https://tieba.baidu.com/",
                                )
                            )
            elif (
                ctx.config.show_hot_comments and len(comments) < ctx.config.max_comments
            ):
                if text:
                    comments.append(
                        CommentItem(
                            author=name or "吧友", text=text, likes=f"{idx + 1}楼"
                        )
                    )

        reply_count_el = soup.select_one("span.red")
        stats: list[StatItem] = []
        if reply_count_el and reply_count_el.get_text(strip=True).isdigit():
            stats.append(StatItem("回复", reply_count_el.get_text(strip=True)))

        if (not title and not body) or (title == "百度贴吧" and not body):
            raise RuntimeError("百度贴吧页面未返回帖子内容（可能触发验证或 SPA 渲染）")

        specs: list[SpecItem] = [SpecItem("贴号", tid)]
        if forum_name:
            specs.insert(
                0,
                SpecItem(
                    "贴吧",
                    f"{forum_name}吧" if not forum_name.endswith("吧") else forum_name,
                ),
            )

        return ParsedContent(
            platform="tieba",
            platform_name=self.display_name,
            content_type="帖子",
            url=canonical_url,
            title=title,
            body=body or meta.get("og:description") or "",
            author_name=author_name,
            author_avatar=author_avatar,
            publish_time=publish_time,
            cover_url=media[0].url if media else meta.get("og:image", ""),
            cover_referer="https://tieba.baidu.com/",
            stats=stats,
            specs=specs,
            comments=comments,
            media=media,
            extra={"forum_name": forum_name},
        )

    def _from_api(
        self, data: dict, tid: str, canonical_url: str, ctx: ParseContext
    ) -> ParsedContent:
        forum = data.get("forum") or {}
        thread = data.get("thread") or {}
        post_list = [p for p in (data.get("post_list") or []) if isinstance(p, dict)]
        op = post_list[0] if post_list else {}
        forum_name = str(forum.get("name") or "")

        title = str(thread.get("title") or op.get("title") or "").strip()
        if not title:
            for p in post_list[1:]:
                candidate = str(p.get("title") or "").strip()
                if candidate:
                    title = re.sub(r"^回复[:：]\s*", "", candidate).strip()
                    break

        op_author = op.get("author") or {}
        author_name = str(
            op_author.get("show_nickname")
            or op_author.get("name_show")
            or op_author.get("name")
            or ""
        )
        author_avatar = _tieba_avatar(str(op_author.get("portrait") or ""))

        text_parts: list[str] = []
        media: list[MediaItem] = []
        for seg in op.get("content") or []:
            if not isinstance(seg, dict):
                continue
            seg_type = seg.get("type")
            if seg_type in {0, 1, 4} and seg.get("text"):
                text_parts.append(clean_html_text(str(seg["text"])))
            elif seg_type == 3 and seg.get("src"):
                img_url = str(seg["src"]).strip()
                if img_url.startswith("http://"):
                    img_url = "https://" + img_url[len("http://") :]
                media.append(
                    MediaItem(
                        kind="image",
                        url=img_url,
                        referer="https://tieba.baidu.com/",
                    )
                )

        comments: list[CommentItem] = []
        if ctx.config.show_hot_comments:
            for rep in post_list[1:]:
                if len(comments) >= ctx.config.max_comments:
                    break
                rep_text = " ".join(
                    clean_html_text(str(s.get("text") or ""))
                    for s in (rep.get("content") or [])
                    if isinstance(s, dict)
                    and s.get("type") in {0, 1, 4}
                    and s.get("text")
                ).strip()
                if not rep_text:
                    continue
                rep_author = rep.get("author") or {}
                rep_name = str(
                    rep_author.get("show_nickname")
                    or rep_author.get("name_show")
                    or "吧友"
                )
                agree_num = ((rep.get("agree") or {}).get("agree_num")) or 0
                floor_label = f"{rep.get('floor', '?')}楼"
                if agree_num:
                    floor_label += f" · 👍 {format_count(agree_num)}"
                comments.append(
                    CommentItem(
                        author=rep_name,
                        text=rep_text,
                        likes=floor_label,
                        avatar_url=_tieba_avatar(str(rep_author.get("portrait") or "")),
                    )
                )

        stats: list[StatItem] = []
        agree = (thread.get("agree") or {}).get("agree_num")
        if agree is not None:
            stats.append(StatItem("点赞", format_count(agree)))
        if thread.get("reply_num") is not None:
            stats.append(StatItem("回复", format_count(thread["reply_num"])))

        specs: list[SpecItem] = [SpecItem("贴号", tid)]
        if forum_name:
            specs.insert(
                0,
                SpecItem(
                    "贴吧",
                    f"{forum_name}吧" if not forum_name.endswith("吧") else forum_name,
                ),
            )
        if media:
            specs.append(SpecItem("配图", f"{len(media)} 张"))

        return ParsedContent(
            platform="tieba",
            platform_name=self.display_name,
            content_type="帖子",
            url=canonical_url,
            title=title or f"贴吧帖子 {tid}",
            body="\n".join(p for p in text_parts if p).strip(),
            author_name=author_name,
            author_avatar=author_avatar,
            publish_time=format_timestamp(op.get("time") or thread.get("create_time")),
            cover_url=media[0].url if media else "",
            cover_referer="https://tieba.baidu.com/",
            stats=stats,
            specs=specs,
            comments=comments,
            media=media,
            extra={"forum_name": forum_name},
        )
