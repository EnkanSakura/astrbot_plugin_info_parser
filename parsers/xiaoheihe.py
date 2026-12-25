"""XiaoHeiHe (Heybox) parser with optional Playwright passive listener."""

from __future__ import annotations

import html as html_lib
import json
import re
from html.parser import HTMLParser
from typing import Any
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
from .base import (
    BaseParser,
    ParseContext,
    clean_html_text,
    extract_og_meta,
    format_count,
    format_timestamp,
)

LINK_ID_PATTERN = re.compile(r"/link/([A-Za-z0-9]+)")
EMOTE_PATTERN = re.compile(r"\[cube_([^\]]+)\]")
MAX_IMAGE_GRID = 9


def _normalize_media_url(value: Any) -> str:
    url = str(value or "").strip()
    if url.startswith("//"):
        url = f"https:{url}"
    parsed = urlparse(url)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        return ""
    return url


def _image_dedup_key(url: str) -> str:
    """Normalize XiaoHeiHe CDN URLs by upload path, ignoring host & resize params."""
    parsed = urlparse(url)
    path = parsed.path or url
    return path.rstrip("/").lower()


def _apply_image_quality(url: str, quality: str) -> str:
    """Adjust Qiniu-style ``imageMogr2`` resize parameters to match configured quality."""
    if not url or "imageMogr2" not in url:
        return url
    base = url.split("?", 1)[0]
    if quality == "original":
        return base
    bounds = {
        "high": "1280x1920",
        "medium": "850x1450",
        "low": "540x960",
    }.get(quality, "1280x1920")
    return (
        f"{base}?imageMogr2/auto-orient/ignore-error/1/format/jpg/thumbnail/{bounds}%3E"
    )


def _extract_link_id(url: str) -> str:
    parsed = urlparse(url)
    if m := LINK_ID_PATTERN.search(parsed.path):
        return m.group(1)
    qs = parse_qs(parsed.query)
    if qs.get("link_id"):
        return str(qs["link_id"][0]).strip()
    return ""


def _parse_cookie_string(cookie_header: str) -> list[dict[str, str]]:
    cookies: list[dict[str, str]] = []
    for part in (cookie_header or "").split(";"):
        if "=" not in part:
            continue
        name, val = part.strip().split("=", 1)
        name = name.strip()
        val = val.strip()
        if name:
            cookies.append(
                {
                    "name": name,
                    "value": val,
                    "domain": ".xiaoheihe.cn",
                    "path": "/",
                }
            )
    return cookies


class _InlineHtmlExtractor(HTMLParser):
    """Collect text segments and inline ``<img>`` URLs in document order."""

    def __init__(self) -> None:
        super().__init__()
        self.text_parts: list[str] = []
        self.images: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_l = tag.lower()
        if tag_l in {"br", "p", "div", "li"}:
            self.text_parts.append("\n")
        elif tag_l == "img":
            attr_map = {k.lower(): (v or "") for k, v in attrs}
            src = (
                attr_map.get("data-original")
                or attr_map.get("data-src")
                or attr_map.get("src")
                or ""
            )
            norm = _normalize_media_url(src)
            if norm:
                self.images.append(norm)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in {"p", "div", "li", "h1", "h2", "h3", "h4"}:
            self.text_parts.append("\n")

    def handle_data(self, data: str) -> None:
        self.text_parts.append(data)


def _extract_bbs_text_and_media(
    link_obj: dict[str, Any], *, image_quality: str
) -> tuple[str, list[MediaItem], str]:
    """Parse XiaoHeiHe rich-text JSON blocks into body, deduped media, and interleaved HTML."""
    text_parts: list[str] = []
    html_parts: list[str] = []
    media: list[MediaItem] = []
    seen_img_keys: set[str] = set()
    seen_video_urls: set[str] = set()

    def add_image(raw_url: Any, *, emit_html: bool = False) -> None:
        norm = _normalize_media_url(raw_url)
        if not norm:
            return
        final_url = _apply_image_quality(norm, image_quality)
        key = _image_dedup_key(norm)
        if key in seen_img_keys:
            return
        seen_img_keys.add(key)
        media.append(
            MediaItem(
                kind="image",
                url=final_url,
                referer="https://www.xiaoheihe.cn/",
            )
        )
        if emit_html:
            html_parts.append(f'<img src="{html_lib.escape(final_url, quote=True)}" />')

    def add_video(raw_url: Any, thumb: Any = "") -> None:
        norm = _normalize_media_url(raw_url)
        if not norm or norm in seen_video_urls:
            return
        seen_video_urls.add(norm)
        media.append(
            MediaItem(
                kind="video",
                url=norm,
                thumbnail_url=_normalize_media_url(thumb),
                referer="https://www.xiaoheihe.cn/",
            )
        )

    def consume_html_or_text(raw: str) -> None:
        if "<" in raw and ">" in raw:
            parser = _InlineHtmlExtractor()
            parser.feed(raw)
            parser.close()
            cleaned = "\n".join(
                line.strip()
                for line in "".join(parser.text_parts).splitlines()
                if line.strip()
            )
            if cleaned:
                text_parts.append(cleaned)
                for line in cleaned.splitlines():
                    html_parts.append(f"<p>{html_lib.escape(line)}</p>")
            for img_url in parser.images:
                add_image(img_url, emit_html=True)
        else:
            cleaned = clean_html_text(raw)
            if cleaned:
                text_parts.append(cleaned)
                for line in cleaned.splitlines():
                    html_parts.append(f"<p>{html_lib.escape(line)}</p>")

    raw_text = link_obj.get("text")
    blocks: list[Any] | None = None
    if isinstance(raw_text, list):
        blocks = raw_text
    elif isinstance(raw_text, str):
        stripped = raw_text.strip()
        if stripped.startswith("["):
            try:
                loaded = json.loads(stripped)
                if isinstance(loaded, list):
                    blocks = loaded
            except json.JSONDecodeError:
                blocks = None

    if blocks is not None:
        for block in blocks:
            if isinstance(block, str):
                consume_html_or_text(block)
                continue
            if not isinstance(block, dict):
                continue
            btype = str(block.get("type") or "").strip().lower()
            if btype in {"img", "image", "gif"}:
                add_image(
                    block.get("url") or block.get("src") or block.get("thumb"),
                    emit_html=True,
                )
            elif btype in {"video", "m3u8"}:
                add_video(
                    block.get("url") or block.get("video_url"),
                    block.get("thumb") or block.get("cover"),
                )
            elif btype in {"text", "html"} or block.get("text"):
                consume_html_or_text(str(block.get("text") or ""))
                if block.get("url") and str(block.get("url")).startswith("http"):
                    if btype == "video":
                        add_video(block.get("url"), block.get("thumb"))
    elif isinstance(raw_text, str) and raw_text.strip():
        consume_html_or_text(raw_text)

    for img in link_obj.get("imgs") or []:
        if isinstance(img, dict):
            add_image(img.get("url") or img.get("thumb"), emit_html=True)
        elif isinstance(img, str):
            add_image(img, emit_html=True)

    if link_obj.get("video_url"):
        add_video(link_obj.get("video_url"), link_obj.get("thumb"))
    if not any(m.kind == "image" for m in media) and link_obj.get("thumb"):
        add_image(link_obj["thumb"], emit_html=True)

    body = "\n\n".join(part for part in text_parts if part).strip()
    if not body and link_obj.get("description"):
        body = clean_html_text(str(link_obj["description"]))
    full_content_html = "\n".join(html_parts) if html_parts else ""
    return body, media, full_content_html


def _validate_link_identity(link_obj: dict[str, Any], requested_id: str) -> None:
    """Reject responses whose post ID does not match the requested link ID."""
    if not requested_id:
        return
    returned_ids = {
        str(link_obj.get(k)).strip()
        for k in ("link_id", "linkid", "id")
        if link_obj.get(k) not in (None, "")
    }
    share_id = _extract_link_id(str(link_obj.get("share_url") or ""))
    if not returned_ids or requested_id in returned_ids:
        return
    if share_id and share_id == requested_id:
        return
    # Allow alphanumeric share alias resolving to numeric internal linkid.
    if not requested_id.isdigit() and all(v.isdigit() for v in returned_ids):
        if not share_id:
            return
    raise RuntimeError("小黑盒接口返回了其他帖子的数据（ID 校验不一致）")


def _extract_hot_comments(comments_raw: Any, max_comments: int) -> list[CommentItem]:
    """Extract main floor replies only (first item per floor), sorted by likes."""
    if not isinstance(comments_raw, list) or max_comments <= 0:
        return []
    candidates: list[tuple[int, CommentItem]] = []
    seen_ids: set[str] = set()
    for floor in comments_raw:
        if not isinstance(floor, dict):
            continue
        entries = floor.get("comment")
        main = (
            entries[0]
            if isinstance(entries, list) and entries and isinstance(entries[0], dict)
            else (floor if "text" in floor else None)
        )
        if not main:
            continue
        cid = str(main.get("commentid") or main.get("id") or "")
        if cid and cid in seen_ids:
            continue
        if cid:
            seen_ids.add(cid)
        text = str(main.get("text") or "").strip()
        if main.get("imgs") and "[图片]" not in text:
            text = f"{text} [图片]".strip() if text else "[图片]"
        text = EMOTE_PATTERN.sub(r"[\1]", text)
        if not text:
            continue
        user = main.get("user") if isinstance(main.get("user"), dict) else {}
        up_count = int(main.get("up") or 0)
        ip_loc = str(main.get("ip_location") or "").strip()
        time_text = format_timestamp(main.get("create_at"))
        if ip_loc:
            time_text = f"{time_text} · {ip_loc}" if time_text else ip_loc
        avatar = _normalize_media_url(user.get("avatar") or user.get("avartar") or "")
        candidates.append(
            (
                up_count,
                CommentItem(
                    author=str(user.get("username") or user.get("nickname") or "网友"),
                    text=text,
                    likes=f"👍 {format_count(up_count)}",
                    avatar_url=avatar,
                    time_text=time_text,
                ),
            )
        )
    candidates.sort(key=lambda pair: pair[0], reverse=True)
    return [item for _, item in candidates[:max_comments]]


class XiaoHeiHeParser(BaseParser):
    """Parser for xiaoheihe.cn / api.xiaoheihe.cn posts and articles."""

    platform_id = "xiaoheihe"
    display_name = "小黑盒"

    def match(self, url: str) -> bool:
        host = (urlparse(url).hostname or "").lower()
        return any(
            domain == host or host.endswith(f".{domain}")
            for domain in ("xiaoheihe.cn", "heybox.cn")
        )

    async def parse(
        self,
        url: str,
        source: ExtractedSource,
        ctx: ParseContext,
    ) -> ParsedContent:
        link_id = _extract_link_id(url)
        cookie = await ctx.cookies.get_cookie("xiaoheihe")
        headers = {
            "User-Agent": DEFAULT_USER_AGENT,
            "Referer": "https://www.xiaoheihe.cn/",
        }
        if cookie:
            headers["Cookie"] = cookie

        pw_error = ""
        if link_id and ctx.config.enable_playwright_fallback:
            try:
                payload = await self._fetch_via_playwright(link_id, cookie, ctx)
                return self._from_link_tree(payload, link_id, ctx)
            except Exception as exc:
                pw_error = str(exc)

        if link_id:
            try:
                api_resp = await ctx.http.get(
                    "https://api.xiaoheihe.cn/bbs/app/link/tree",
                    headers=headers,
                    params={"link_id": link_id, "h_src": "web"},
                )
                payload = api_resp.json()
                if payload.get("status") == "ok" and (
                    (payload.get("result") or {}).get("link")
                ):
                    return self._from_link_tree(payload, link_id, ctx)
            except Exception:
                pass

        # Fallback: QQ card hint metadata or non-SPA HTML OG tags.
        if source.hint_title or source.hint_desc:
            return ParsedContent(
                platform="xiaoheihe",
                platform_name=self.display_name,
                content_type="卡片预览",
                url=f"https://www.xiaoheihe.cn/app/bbs/link/{link_id}"
                if link_id
                else url,
                title=source.hint_title.replace(" - 小黑盒", ""),
                body=source.hint_desc,
                cover_url=_normalize_media_url(source.hint_cover),
                cover_referer="https://www.xiaoheihe.cn/",
                specs=[SpecItem("来源", "分享卡片预览（未获取正文与评论）")],
            )

        resp = await ctx.http.get(url, headers=headers)
        meta = extract_og_meta(resp.text)
        soup = BeautifulSoup(resp.text, "lxml")
        title = meta.get("og:title") or meta.get("page_title") or ""
        desc = meta.get("og:description") or ""
        if not desc:
            p = soup.select_one("article")
            if p:
                desc = p.get_text("\n", strip=True)
        if (not title and not desc) or (
            title.strip() in {"小黑盒 - 八千万游戏玩家社区", "小黑盒"} and not desc
        ):
            if pw_error:
                raise RuntimeError(f"小黑盒解析失败：{pw_error}")
            raise RuntimeError(
                "小黑盒接口需要浏览器环境：请在配置中开启 enable_playwright_fallback、"
                "在运行环境中手动安装 Playwright 与 Chromium，并在 Cookie 管理页填写完整小黑盒 Cookie"
            )
        return ParsedContent(
            platform="xiaoheihe",
            platform_name=self.display_name,
            content_type="资讯",
            url=url,
            title=title.replace(" - 小黑盒", ""),
            body=desc,
            cover_url=_normalize_media_url(meta.get("og:image") or ""),
            cover_referer="https://www.xiaoheihe.cn/",
        )

    async def _fetch_via_playwright(
        self, link_id: str, cookie: str, ctx: ParseContext
    ) -> dict[str, Any]:
        """Load the public page in Chromium and passively read its ``link/tree`` JSON."""
        try:
            from playwright.async_api import async_playwright
        except ImportError as exc:
            raise RuntimeError(
                "未安装 playwright，请在运行环境中执行 pip install playwright 且安装 Chromium"
            ) from exc

        cookies = _parse_cookie_string(cookie)
        if not cookies:
            raise RuntimeError(
                "未配置小黑盒 Cookie（需包含 pkey、user_pkey、heybox_id、x_xhh_tokenid）"
            )

        target_url = f"https://www.xiaoheihe.cn/app/bbs/link/{link_id}"
        result_holder: dict[str, Any] = {}
        auth_state: dict[str, str] = {}
        timeout_ms = max(15_000, ctx.config.timeout_seconds * 1000)

        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True)
            try:
                browser_ctx = await browser.new_context(
                    user_agent=DEFAULT_USER_AGENT,
                    viewport={"width": 1280, "height": 900},
                    locale="zh-CN",
                )
                await browser_ctx.add_cookies(cookies)
                page = await browser_ctx.new_page()

                async def on_response(resp: Any) -> None:
                    pu = urlparse(str(resp.url))
                    if "api.xiaoheihe.cn" not in pu.netloc:
                        return
                    if "json" not in str(resp.headers.get("content-type", "")):
                        return
                    try:
                        data = await resp.json()
                    except Exception:
                        return
                    if not isinstance(data, dict):
                        return
                    status = str(data.get("status") or "")
                    if pu.path == "/account/restore_login" and status == "login":
                        auth_state["error"] = (
                            "小黑盒 Cookie 未登录或已失效，请重新获取完整 Cookie"
                        )
                    elif pu.path == "/bbs/app/link/tree":
                        if status == "show_captcha":
                            auth_state["error"] = (
                                "小黑盒触发人机验证（show_captcha），请稍后重试或更新 Cookie"
                            )
                        elif status == "ok" and isinstance(data.get("result"), dict):
                            result_holder["payload"] = data
                        elif status == "failed":
                            auth_state["error"] = str(
                                data.get("msg") or "小黑盒接口返回 failed"
                            )

                page.on("response", on_response)
                try:
                    await page.goto(
                        target_url, wait_until="domcontentloaded", timeout=timeout_ms
                    )
                except Exception:
                    if "payload" not in result_holder and "error" not in auth_state:
                        raise
                for _ in range(30):
                    if "payload" in result_holder or "error" in auth_state:
                        break
                    await page.wait_for_timeout(500)
            finally:
                await browser.close()

        if "payload" in result_holder:
            return result_holder["payload"]
        if "error" in auth_state:
            raise RuntimeError(auth_state["error"])
        raise RuntimeError("等待小黑盒页面响应超时，未捕获到帖子数据")

    def _from_link_tree(
        self, payload: dict[str, Any], requested_id: str, ctx: ParseContext
    ) -> ParsedContent:
        res = payload.get("result") or {}
        link_obj = res.get("link") or {}
        if not isinstance(link_obj, dict) or not link_obj:
            raise RuntimeError("小黑盒响应缺少 result.link 字段")
        _validate_link_identity(link_obj, requested_id)

        user = link_obj.get("user") if isinstance(link_obj.get("user"), dict) else {}
        body, media, full_content_html = _extract_bbs_text_and_media(
            link_obj, image_quality=ctx.config.image_quality
        )
        imgs = [m.url for m in media if m.kind == "image"]

        topics: list[str] = []
        for t in (link_obj.get("topics") or [])[:6]:
            if isinstance(t, dict) and t.get("name"):
                topics.append(str(t["name"]))
        for h in (link_obj.get("hashtags") or [])[:4]:
            if isinstance(h, dict) and h.get("name"):
                name = str(h["name"])
                if name not in topics:
                    topics.append(name)
            elif isinstance(h, str) and h.strip() and h.strip() not in topics:
                topics.append(h.strip())

        comments: list[CommentItem] = []
        if ctx.config.show_hot_comments and ctx.config.max_comments > 0:
            try:
                comments = _extract_hot_comments(
                    res.get("comments"), ctx.config.max_comments
                )
            except Exception:
                comments = []

        canonical_id = str(link_obj.get("linkid") or requested_id)
        level = (user.get("level_info") or {}).get("level")
        badge = f"Lv.{level}" if level else ""
        ip_loc = str(link_obj.get("ip_location") or "").strip()
        publish_time = format_timestamp(link_obj.get("create_at"))
        if ip_loc:
            publish_time = f"{publish_time} · {ip_loc}" if publish_time else ip_loc

        stats: list[StatItem] = []
        likes_val = link_obj.get("link_award_num") or link_obj.get("up") or 0
        stats.append(StatItem("获赞", format_count(likes_val)))
        if link_obj.get("favour_count"):
            stats.append(StatItem("收藏", format_count(link_obj["favour_count"])))
        stats.append(StatItem("评论", format_count(link_obj.get("comment_num", 0))))
        if link_obj.get("forward_num"):
            stats.append(StatItem("转发", format_count(link_obj["forward_num"])))

        specs = [SpecItem("帖子ID", canonical_id)]
        if len(imgs) > 1:
            specs.append(SpecItem("图片", f"{len(imgs)} 张"))

        return ParsedContent(
            platform="xiaoheihe",
            platform_name=self.display_name,
            content_type="文章" if link_obj.get("is_article") else "帖子",
            url=f"https://www.xiaoheihe.cn/app/bbs/link/{canonical_id}",
            title=str(link_obj.get("title") or ""),
            body=body,
            full_content_html=full_content_html,
            author_name=str(user.get("username") or user.get("nickname") or ""),
            author_badge=badge,
            author_avatar=_normalize_media_url(
                user.get("avatar") or user.get("avartar") or ""
            ),
            publish_time=publish_time,
            cover_url=imgs[0] if imgs else "",
            cover_referer="https://www.xiaoheihe.cn/",
            stats=stats,
            specs=specs,
            tags=topics[:6],
            comments=comments,
            media=media[:MAX_IMAGE_GRID]
            if not any(m.kind == "video" for m in media)
            else media,
        )
