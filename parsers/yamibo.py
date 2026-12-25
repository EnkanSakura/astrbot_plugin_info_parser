"""Yamibo (百合会 Discuz! forum) thread parser."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import parse_qs, urljoin, urlparse

from bs4 import BeautifulSoup

from ..core.html_sanitize import sanitize_rich_html
from ..core.http_client import DEFAULT_USER_AGENT
from ..core.models import (
    CommentItem,
    ExtractedSource,
    MediaItem,
    ParsedContent,
    SpecItem,
    StatItem,
)
from .base import BaseParser, ParseContext

THREAD_PATTERN = re.compile(r"/thread-(\d+)-\d+-\d+\.html", re.IGNORECASE)
EDIT_BANNER_PATTERN = re.compile(r"^本帖最后由.*?编辑\s*", re.DOTALL)
QUOTE_HEADER_PATTERN = re.compile(r"^(.+?)\s+(?:发表于|發表於)\s+(.+)$")


def _extract_tid(url: str) -> str:
    parsed = urlparse(url)
    if m := THREAD_PATTERN.search(parsed.path):
        return m.group(1)
    qs = parse_qs(parsed.query)
    if qs.get("tid") and qs["tid"][0].isdigit():
        return qs["tid"][0]
    return ""


def _extract_discuz_text(el: Any) -> str:
    """Extract readable text preserving real ``<br>``/block breaks without splitting inline tags."""
    if el is None:
        return ""
    frag = BeautifulSoup(str(el), "lxml")
    for br in frag.find_all("br"):
        br.replace_with("\n")
    for block in frag.find_all(["p", "div", "li", "tr"]):
        block.insert_before("\n")
        block.insert_after("\n")
    raw_lines = [
        re.sub(r"[ \t\r\f\v\u00a0]+", " ", line).strip()
        for line in frag.get_text("").splitlines()
    ]
    return "\n".join(line for line in raw_lines if line)


def _split_discuz_reply(msg_el: Any) -> tuple[str, str, str]:
    """Split a Discuz reply element into ``(quote_author, quote_text, reply_text)``."""
    if msg_el is None:
        return "", "", ""
    msg_copy = BeautifulSoup(str(msg_el), "lxml")
    for junk in msg_copy.select(
        ".tip, .aimg_tip, .pstatus, .attach_nopermission, i.pstatus"
    ):
        junk.decompose()

    quote_author = ""
    quote_text = ""
    quote_el = msg_copy.select_one(".quote, blockquote")
    if quote_el is not None:
        lines = [line for line in _extract_discuz_text(quote_el).splitlines() if line]
        if lines:
            if m_head := QUOTE_HEADER_PATTERN.match(lines[0]):
                q_user = m_head.group(1).strip()
                q_time = m_head.group(2).strip()
                quote_author = (
                    f"回复 {q_user} · {q_time}" if q_time else f"回复 {q_user}"
                )
                quote_text = " ".join(lines[1:])
            else:
                quote_text = " ".join(lines)
        for q in msg_copy.select(".quote, blockquote"):
            q.decompose()

    reply_text = _extract_discuz_text(msg_copy)
    reply_text = EDIT_BANNER_PATTERN.sub("", reply_text).strip()
    return quote_author, quote_text, reply_text


def _resolve_yamibo_img(src: str, base_url: str) -> str:
    cleaned = src.strip()
    if not cleaned or cleaned.startswith("data:"):
        return ""
    if "static/image/smiley" in cleaned or "static/image/common" in cleaned:
        return ""
    if cleaned.startswith("//"):
        return f"https:{cleaned}"
    return urljoin(base_url, cleaned)


class YamiboParser(BaseParser):
    """Parser for bbs.yamibo.com Discuz! forum threads."""

    platform_id = "yamibo"
    display_name = "百合会"

    def match(self, url: str) -> bool:
        host = (urlparse(url).hostname or "").lower()
        return host == "bbs.yamibo.com" or host.endswith(".yamibo.com")

    async def parse(
        self,
        url: str,
        source: ExtractedSource,
        ctx: ParseContext,
    ) -> ParsedContent:
        tid = _extract_tid(url)
        if not tid:
            raise ValueError(f"Unsupported Yamibo URL (missing tid): {url}")
        canonical_url = f"https://bbs.yamibo.com/thread-{tid}-1-1.html"

        cookie = await ctx.cookies.get_cookie("yamibo")
        headers = {
            "User-Agent": DEFAULT_USER_AGENT,
            "Referer": "https://bbs.yamibo.com/",
        }
        if cookie:
            headers["Cookie"] = cookie

        resp = await ctx.http.get(canonical_url, headers=headers)
        soup = BeautifulSoup(resp.text, "lxml")

        subject_el = soup.select_one("#thread_subject")
        title = subject_el.get_text(strip=True) if subject_el else ""
        if not title and soup.title and soup.title.string:
            title = re.sub(r"\s*-\s*百合会.*$", "", soup.title.string.strip())
            title = re.sub(r"\s*-\s*Powered by Discuz!.*$", "", title).strip()

        breadcrumbs = [a.get_text(strip=True) for a in soup.select("#pt .z a")]
        forum_name = breadcrumbs[-2] if len(breadcrumbs) >= 2 else ""
        forum_fid = ""
        for a in soup.select('#pt .z a[href*="forum-"], #pt .z a[href*="fid="]'):
            href = str(a.get("href") or "")
            if m_fid := re.search(r"forum-(\d+)-\d+\.html|fid=(\d+)", href):
                forum_fid = m_fid.group(1) or m_fid.group(2)

        stats: list[StatItem] = []
        hm = soup.select_one("#postlist .hm")
        if hm:
            hm_text = hm.get_text(" ", strip=True)
            if m_view := re.search(r"查看[:：]?\s*(\d+)", hm_text):
                stats.append(StatItem("查看", m_view.group(1)))
            if m_rep := re.search(r"回复[:：]?\s*(\d+)", hm_text):
                stats.append(StatItem("回复", m_rep.group(1)))

        posts = soup.select('#postlist > div[id^="post_"]')
        author_name = ""
        author_avatar = ""
        publish_time = ""
        body = ""
        full_content_html = ""
        media: list[MediaItem] = []
        comments: list[CommentItem] = []

        for idx, post in enumerate(posts):
            author_el = post.select_one(".authi .xw1")
            name = author_el.get_text(strip=True) if author_el else ""
            em_el = post.select_one(".authi em")
            time_text = (
                em_el.get_text(strip=True).replace("发表于 ", "") if em_el else ""
            )
            msg_el = post.select_one(".t_f")
            raw_text = msg_el.get_text("\n", strip=True) if msg_el else ""
            clean_text = EDIT_BANNER_PATTERN.sub("", raw_text).strip()

            if idx == 0:
                author_name = name
                publish_time = time_text
                body = clean_text
                if msg_el is not None:
                    msg_copy = BeautifulSoup(str(msg_el), "lxml")
                    for junk in msg_copy.select(
                        ".tip, .aimg_tip, .pstatus, .attach_nopermission, i.pstatus"
                    ):
                        junk.decompose()
                    raw_msg_html = str(msg_copy.body or msg_copy)
                    pattl_el = post.select_one(".pattl")
                    if pattl_el is not None:
                        pattl_copy = BeautifulSoup(str(pattl_el), "lxml")
                        for junk in pattl_copy.select(
                            ".tip, .aimg_tip, .attnm, .tattl dt, .attach_nopermission, p.xg1"
                        ):
                            junk.decompose()
                        for dl_el in pattl_copy.select("dl.tattl"):
                            for txt_node in dl_el.select("p"):
                                if any(
                                    k in txt_node.get_text()
                                    for k in (
                                        "下载次数",
                                        "下载附件",
                                        "保存到相册",
                                        "上传",
                                    )
                                ):
                                    txt_node.decompose()
                        raw_msg_html += "\n" + str(pattl_copy.body or pattl_copy)
                    full_content_html = sanitize_rich_html(
                        raw_msg_html, allow_images=True, base_url=canonical_url
                    )
                    full_content_html = re.sub(
                        r"本帖最后由.*?编辑\s*", "", full_content_html, count=1
                    )
                avatar_el = post.select_one(".avatar img")
                if avatar_el and avatar_el.get("src"):
                    author_avatar = _resolve_yamibo_img(
                        str(avatar_el["src"]), canonical_url
                    )
                seen_urls: set[str] = set()
                for img in post.select(".t_f img, .pattl img"):
                    raw_src = str(
                        img.get("zoomfile") or img.get("file") or img.get("src") or ""
                    )
                    resolved = _resolve_yamibo_img(raw_src, canonical_url)
                    if resolved and resolved not in seen_urls:
                        seen_urls.add(resolved)
                        media.append(
                            MediaItem(
                                kind="image",
                                url=resolved,
                                referer="https://bbs.yamibo.com/",
                            )
                        )
            elif (
                ctx.config.show_hot_comments and len(comments) < ctx.config.max_comments
            ):
                q_author, q_text, reply_text = _split_discuz_reply(msg_el)
                if reply_text or q_text:
                    c_ava = ""
                    c_ava_el = post.select_one(".avatar img")
                    if c_ava_el and c_ava_el.get("src"):
                        c_ava = _resolve_yamibo_img(str(c_ava_el["src"]), canonical_url)
                    comments.append(
                        CommentItem(
                            author=name or "坛友",
                            text=reply_text,
                            likes=f"{idx + 1}楼",
                            avatar_url=c_ava,
                            time_text=time_text,
                            quote_author=q_author,
                            quote_text=q_text,
                        )
                    )

        if not title and not body:
            raise RuntimeError("百合会帖子需登录或无法读取内容（请检查 Cookie）")

        specs: list[SpecItem] = [SpecItem("TID", tid)]
        if forum_name:
            specs.insert(0, SpecItem("版块", forum_name))
        if media:
            specs.append(SpecItem("配图", f"{len(media)} 张"))

        return ParsedContent(
            platform="yamibo",
            platform_name=self.display_name,
            content_type="主题帖",
            url=canonical_url,
            title=title,
            body=body,
            full_content_html=full_content_html,
            author_name=author_name,
            author_avatar=author_avatar,
            publish_time=publish_time,
            cover_url=media[0].url if media else "",
            cover_referer="https://bbs.yamibo.com/",
            stats=stats,
            specs=specs,
            comments=comments,
            media=media,
            extra={"forum_name": forum_name, "forum_fid": forum_fid},
        )
