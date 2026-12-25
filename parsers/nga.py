"""NGA forum parser preferring anonymous app_api.php with Cookie fallback."""

from __future__ import annotations

import re
import time
from urllib.parse import parse_qs, urlparse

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
from .base import BaseParser, ParseContext, clean_html_text, format_timestamp

NGA_HOSTS: frozenset[str] = frozenset(
    {"bbs.nga.cn", "nga.178.com", "ngabbs.com", "g.nga.cn", "nga.cn"}
)
NGA_APP_UA = "NGA_skull/6.0.5(iPhone10,3;iOS 12.0.1)"
DEFAULT_ATTACH_PREFIX = "https://img.nga.cn/attachments/"


def _strip_bbcode(text: str) -> str:
    cleaned = re.sub(
        r"\[img\].*?\[/img\]", "[图片]", text, flags=re.IGNORECASE | re.DOTALL
    )
    cleaned = re.sub(
        r"<b>\s*Reply to \[pid=[^\]]+\]Reply\[/pid\]\s*Post by \[uid=[^\]]+\]([^(\[]+)\[/uid\]\s*\([^)]*\)\s*</b>",
        lambda m: f"回复 {m.group(1).strip()}：",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(r"\[s:[^\]]+\]", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\[/?[a-zA-Z0-9_=,#\s:.-]+?\]", "", cleaned)
    cleaned = clean_html_text(cleaned)
    return cleaned.strip()


def _normalize_attach_url(raw: str, prefix: str = DEFAULT_ATTACH_PREFIX) -> str:
    src = (raw or "").strip()
    if src.startswith("./"):
        return f"{prefix.rstrip('/')}/{src[2:]}"
    if src.startswith("//"):
        return f"https:{src}"
    if src.startswith(("http://", "https://")):
        return src
    if src and not src.startswith("data:"):
        return f"{prefix.rstrip('/')}/{src.lstrip('/')}"
    return ""


def _extract_nga_images(
    text: str, *, attach_prefix: str = DEFAULT_ATTACH_PREFIX
) -> list[str]:
    urls: list[str] = []
    for raw in re.findall(
        r"\[img\](.*?)\[/img\]", text, flags=re.IGNORECASE | re.DOTALL
    ):
        norm = _normalize_attach_url(raw, attach_prefix)
        if norm and norm not in urls:
            urls.append(norm)
    return urls


def _extract_attach_images(
    post: dict, attach_prefix: str = DEFAULT_ATTACH_PREFIX
) -> list[str]:
    raw_att = post.get("attches") or post.get("attachs") or []
    urls: list[str] = []
    if isinstance(raw_att, dict):
        items = list(raw_att.values())
    elif isinstance(raw_att, list):
        items = raw_att
    else:
        return urls
    for item in items:
        if not isinstance(item, dict):
            continue
        atype = str(item.get("type") or "").lower()
        attach_url = str(item.get("attachurl") or item.get("url") or "")
        if attach_url and (not atype or atype == "img"):
            norm = _normalize_attach_url(attach_url, attach_prefix)
            if norm and norm not in urls:
                urls.append(norm)
    return urls


def _extract_avatar(author_info: dict) -> str:
    avatar = str(author_info.get("avatar") or "")
    if avatar.startswith("//"):
        return f"https:{avatar}"
    return avatar if avatar.startswith(("http://", "https://")) else ""


class NgaParser(BaseParser):
    """Parser for NGA forum thread links."""

    platform_id = "nga"
    display_name = "NGA"

    def match(self, url: str) -> bool:
        host = (urlparse(url).hostname or "").lower()
        return host in NGA_HOSTS

    async def parse(
        self,
        url: str,
        source: ExtractedSource,
        ctx: ParseContext,
    ) -> ParsedContent:
        qs = parse_qs(urlparse(url).query)
        tid = qs.get("tid", [""])[0]
        if not tid:
            raise ValueError(f"Unsupported NGA URL (missing tid): {url}")
        canonical_url = f"https://bbs.nga.cn/read.php?tid={tid}"

        # Prefer anonymous client endpoint first (no user login Cookie needed).
        anon_error = ""
        try:
            return await self._parse_anonymous_app_api(tid, canonical_url, ctx)
        except Exception as exc:
            anon_error = str(exc)

        cookie = await ctx.cookies.get_cookie("nga")
        if not cookie:
            raise RuntimeError(f"NGA 免登录接口失败：{anon_error}")

        headers = {
            "User-Agent": DEFAULT_USER_AGENT,
            "Referer": "https://bbs.nga.cn/",
            "Cookie": cookie,
        }
        resp = await ctx.http.get(
            "https://bbs.nga.cn/read.php",
            headers=headers,
            params={"tid": tid, "__output": "11"},
        )
        try:
            payload = resp.json()
        except Exception:
            payload = None
        if isinstance(payload, dict):
            if payload.get("error"):
                err_val = payload["error"]
                err_msg = str(
                    err_val[0] if isinstance(err_val, list) and err_val else err_val
                )
                raise RuntimeError(
                    f"NGA 解析失败：{anon_error}; Cookie 回退失败：{err_msg}"
                )
            data = payload.get("data")
            if isinstance(data, dict) and data.get("__T"):
                return self._from_json(data, tid, canonical_url, ctx)

        soup = BeautifulSoup(resp.text, "lxml")
        title = ""
        if soup.title and soup.title.string:
            title = re.sub(r"\s*NGA玩家社区$", "", soup.title.string.strip())
        content_el = soup.select_one("#postcontent0, .postcontent")
        body = content_el.get_text("\n", strip=True) if content_el else ""
        if not title and not body:
            raise RuntimeError(f"NGA 解析失败：{anon_error}")
        return ParsedContent(
            platform="nga",
            platform_name=self.display_name,
            content_type="主题帖",
            url=canonical_url,
            title=title or source.hint_title or f"NGA 帖子 {tid}",
            body=body,
            specs=[SpecItem("TID", tid)],
        )

    async def _parse_anonymous_app_api(
        self, tid: str, canonical_url: str, ctx: ParseContext
    ) -> ParsedContent:
        ts = str(int(time.time()))
        resp = await ctx.http.post(
            "https://ngabbs.com/app_api.php?__lib=post&__act=list",
            data={"tid": tid},
            headers={
                "User-Agent": NGA_APP_UA,
                "X-User-Agent": NGA_APP_UA,
                "Cookie": f"guestJs={ts}",
            },
        )
        resp.raise_for_status()
        payload = resp.json()
        if not isinstance(payload, dict) or payload.get("code") != 0:
            msg = (
                payload.get("msg") if isinstance(payload, dict) else "invalid response"
            )
            raise RuntimeError(str(msg or "app_api returned error"))
        posts = payload.get("result") or []
        if not isinstance(posts, list) or not posts or not isinstance(posts[0], dict):
            raise RuntimeError("app_api returned empty post list")

        first_post = posts[0]
        if str(first_post.get("tid") or "") and str(first_post["tid"]) != tid:
            raise RuntimeError("NGA 帖子 ID 校验不一致")
        if int(first_post.get("lou") or 0) != 0:
            raise RuntimeError("NGA 响应首项并非主楼")

        attach_prefix = str(payload.get("attachPrefix") or DEFAULT_ATTACH_PREFIX)
        raw_content = str(first_post.get("content") or "")
        imgs = _extract_nga_images(raw_content, attach_prefix=attach_prefix)
        for att_url in _extract_attach_images(first_post, attach_prefix=attach_prefix):
            if att_url not in imgs:
                imgs.append(att_url)
        body = _strip_bbcode(raw_content)

        author_info = (
            first_post.get("author")
            if isinstance(first_post.get("author"), dict)
            else {}
        )
        author_uid = str(author_info.get("uid") or payload.get("tauthorid") or "")
        raw_author_name = str(author_info.get("username") or "").strip()
        if not raw_author_name or raw_author_name.startswith("UID:"):
            raw_author_name = str(payload.get("tauthor") or raw_author_name)

        comments: list[CommentItem] = []
        if ctx.config.show_hot_comments and ctx.config.max_comments > 0:
            for rep in posts[1:]:
                if len(comments) >= ctx.config.max_comments:
                    break
                if not isinstance(rep, dict):
                    continue
                rep_text = _strip_bbcode(str(rep.get("content") or ""))
                if not rep_text:
                    continue
                rep_author = (
                    rep.get("author") if isinstance(rep.get("author"), dict) else {}
                )
                rep_uid = str(rep_author.get("uid") or "")
                rep_name = str(rep_author.get("username") or f"UID {rep_uid}")
                comments.append(
                    CommentItem(
                        author=rep_name,
                        text=rep_text,
                        likes=f"{rep.get('lou', '?')}楼",
                        avatar_url=_extract_avatar(rep_author),
                        time_text=str(rep.get("postdate") or ""),
                    )
                )

        forum_name = str(payload.get("forum_name") or "")
        total_rows = int(payload.get("vrows") or len(posts))
        stats = [StatItem("回复", str(max(0, total_rows - 1)))]
        if first_post.get("vote_good"):
            stats.append(StatItem("赞同", str(first_post["vote_good"])))
        specs = [SpecItem("TID", tid)]
        if forum_name:
            specs.insert(0, SpecItem("版块", forum_name))

        publish_time = format_timestamp(first_post.get("postdatetimestamp")) or str(
            first_post.get("postdate") or ""
        )
        return ParsedContent(
            platform="nga",
            platform_name=self.display_name,
            content_type="主题帖",
            url=canonical_url,
            title=str(payload.get("tsubject") or first_post.get("subject") or ""),
            body=body,
            author_name=raw_author_name,
            author_handle=f"UID {author_uid}" if author_uid else "",
            author_avatar=_extract_avatar(author_info),
            publish_time=publish_time,
            cover_url=imgs[0] if imgs else "",
            cover_referer="https://bbs.nga.cn/",
            stats=stats,
            specs=specs,
            comments=comments,
            media=[
                MediaItem(kind="image", url=u, referer="https://bbs.nga.cn/")
                for u in imgs
            ],
            extra={"forum_name": forum_name},
        )

    def _from_json(
        self, data: dict, tid: str, canonical_url: str, ctx: ParseContext
    ) -> ParsedContent:
        thread = data.get("__T") or {}
        forum = data.get("__F") or {}
        users = data.get("__U") or {}
        replies_raw = data.get("__R") or {}

        posts: list[dict] = []
        if isinstance(replies_raw, list):
            posts = [p for p in replies_raw if isinstance(p, dict)]
        elif isinstance(replies_raw, dict):
            posts = [
                replies_raw[k]
                for k in sorted(
                    (k for k in replies_raw if str(k).isdigit()),
                    key=int,
                )
                if isinstance(replies_raw[k], dict)
            ]

        title = str(thread.get("subject") or "")
        forum_name = str(forum.get("name") or "")
        first_post = posts[0] if posts else {}
        if not title:
            title = str(first_post.get("subject") or "")
        raw_content = str(first_post.get("content") or "")
        imgs = _extract_nga_images(raw_content)
        body = _strip_bbcode(raw_content)

        author_uid = str(thread.get("authorid") or first_post.get("authorid") or "")
        author_info = (
            users.get(author_uid)
            if isinstance(users, dict) and isinstance(users.get(author_uid), dict)
            else {}
        )
        author_name = str(author_info.get("username") or thread.get("author") or "")
        author_avatar = _extract_avatar(author_info)

        comments: list[CommentItem] = []
        if ctx.config.show_hot_comments:
            for rep in posts[1:]:
                if len(comments) >= ctx.config.max_comments:
                    break
                rep_text = _strip_bbcode(str(rep.get("content") or ""))
                if not rep_text:
                    continue
                rep_uid = str(rep.get("authorid") or "")
                rep_info = (
                    users.get(rep_uid)
                    if isinstance(users, dict) and isinstance(users.get(rep_uid), dict)
                    else {}
                )
                rep_user = rep_info.get("username") or f"UID {rep_uid}"
                comments.append(
                    CommentItem(
                        author=str(rep_user),
                        text=rep_text,
                        likes=f"{rep.get('lou', '?')}楼",
                    )
                )

        stats = [StatItem("回复", str(thread.get("replies", 0)))]
        if thread.get("recommend"):
            stats.append(StatItem("点赞", str(thread["recommend"])))
        specs = [SpecItem("TID", tid)]
        if forum_name:
            specs.insert(0, SpecItem("版块", forum_name))

        return ParsedContent(
            platform="nga",
            platform_name=self.display_name,
            content_type="主题帖",
            url=canonical_url,
            title=title,
            body=body,
            author_name=author_name,
            author_handle=f"UID {author_uid}" if author_uid else "",
            author_avatar=author_avatar,
            publish_time=format_timestamp(thread.get("postdate")),
            cover_url=imgs[0] if imgs else "",
            cover_referer="https://bbs.nga.cn/",
            stats=stats,
            specs=specs,
            comments=comments,
            media=[
                MediaItem(kind="image", url=u, referer="https://bbs.nga.cn/")
                for u in imgs
            ],
            extra={"forum_name": forum_name},
        )
