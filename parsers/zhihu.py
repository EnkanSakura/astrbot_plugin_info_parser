"""Zhihu parser supporting anonymous answer API and zhuanlan articles."""

from __future__ import annotations

import re
from urllib.parse import urlparse

from ..core.html_sanitize import sanitize_rich_html
from ..core.http_client import DEFAULT_USER_AGENT
from ..core.models import ExtractedSource, ParsedContent, SpecItem, StatItem
from .base import (
    BaseParser,
    ParseContext,
    clean_html_text,
    extract_og_meta,
    format_count,
    format_timestamp,
)

ANSWER_PATTERN = re.compile(r"/question/(\d+)/answer/(\d+)")
ARTICLE_PATTERN = re.compile(r"/p/(\d+)")


class ZhihuParser(BaseParser):
    """Parser for zhihu.com answers and zhuanlan.zhihu.com articles."""

    platform_id = "zhihu"
    display_name = "知乎"

    def match(self, url: str) -> bool:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        if host in {"www.zhihu.com", "zhihu.com"}:
            return bool(ANSWER_PATTERN.search(parsed.path))
        if host == "zhuanlan.zhihu.com":
            return bool(ARTICLE_PATTERN.search(parsed.path))
        return False

    async def parse(
        self,
        url: str,
        source: ExtractedSource,
        ctx: ParseContext,
    ) -> ParsedContent:
        base_headers = {
            "User-Agent": DEFAULT_USER_AGENT,
            "Referer": "https://www.zhihu.com/",
        }
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        cookie = await ctx.cookies.get_cookie("zhihu")
        auth_headers = {**base_headers, "Cookie": cookie} if cookie else base_headers
        api_error = ""

        try:
            if m_ans := ANSWER_PATTERN.search(parsed.path):
                question_id, answer_id = m_ans.group(1), m_ans.group(2)
                # Prefer anonymous api.zhihu.com first (never send Cookie unless needed).
                try:
                    return await self._parse_answer(
                        answer_id=answer_id,
                        question_id=question_id,
                        url=url,
                        endpoint=f"https://api.zhihu.com/v4/answers/{answer_id}",
                        headers=base_headers,
                        ctx=ctx,
                    )
                except Exception as anon_exc:
                    if not cookie:
                        raise
                    api_error = str(anon_exc)
                    return await self._parse_answer(
                        answer_id=answer_id,
                        question_id=question_id,
                        url=url,
                        endpoint=f"https://www.zhihu.com/api/v4/answers/{answer_id}",
                        headers=auth_headers,
                        ctx=ctx,
                    )
            if host == "zhuanlan.zhihu.com" and (
                m_art := ARTICLE_PATTERN.search(parsed.path)
            ):
                return await self._parse_article(m_art.group(1), url, auth_headers, ctx)
            raise ValueError(
                f"Only Zhihu answers and zhuanlan articles are supported: {url}"
            )
        except ValueError:
            raise
        except Exception as exc:
            api_error = str(exc) if not api_error else f"{api_error}; {exc}"

        try:
            return await self._parse_html_fallback(url, auth_headers, ctx)
        except Exception as exc:
            if api_error:
                raise RuntimeError(f"知乎解析失败: {api_error}") from exc
            raise

    async def _parse_answer(
        self,
        *,
        answer_id: str,
        question_id: str,
        url: str,
        endpoint: str,
        headers: dict[str, str],
        ctx: ParseContext,
    ) -> ParsedContent:
        resp = await ctx.http.get(
            endpoint,
            headers=headers,
            params={
                "include": "content,voteup_count,comment_count,created_time,question,author"
            },
        )
        if resp.status_code in {401, 403}:
            try:
                err_msg = (resp.json().get("error") or {}).get("message") or ""
            except Exception:
                err_msg = ""
            raise RuntimeError(err_msg or f"HTTP {resp.status_code}")
        resp.raise_for_status()
        data = resp.json()
        if str(data.get("id") or "") and str(data["id"]) != answer_id:
            raise RuntimeError("知乎回答 ID 校验不一致")
        author = data.get("author") or {}
        question = data.get("question") or {}
        if (
            question_id
            and str(question.get("id") or "")
            and str(question["id"]) != question_id
        ):
            raise RuntimeError("知乎问题 ID 校验不一致")
        raw_html = str(data.get("content") or "")
        if not raw_html.strip():
            raise RuntimeError("知乎回答正文为空")
        return ParsedContent(
            platform="zhihu",
            platform_name=self.display_name,
            content_type="回答",
            url=url,
            title=str(question.get("title") or ""),
            body=clean_html_text(raw_html),
            body_html=sanitize_rich_html(raw_html),
            full_content_html=sanitize_rich_html(
                raw_html, allow_images=True, base_url="https://www.zhihu.com/"
            ),
            full_body=True,
            author_name=str(author.get("name") or ""),
            author_badge=str(author.get("headline") or "")[:24],
            author_avatar=str(author.get("avatar_url") or ""),
            publish_time=format_timestamp(data.get("created_time")),
            cover_referer="https://www.zhihu.com/",
            stats=[
                StatItem("赞同", format_count(data.get("voteup_count", 0))),
                StatItem("评论", format_count(data.get("comment_count", 0))),
            ],
            specs=[SpecItem("回答ID", answer_id)],
        )

    async def _parse_article(
        self, article_id: str, url: str, headers: dict[str, str], ctx: ParseContext
    ) -> ParsedContent:
        resp = await ctx.http.get(
            f"https://zhuanlan.zhihu.com/api/articles/{article_id}",
            headers=headers,
        )
        if resp.status_code in {401, 403}:
            try:
                err_msg = (resp.json().get("error") or {}).get("message") or ""
            except Exception:
                err_msg = ""
            raise RuntimeError(err_msg or f"HTTP {resp.status_code}")
        resp.raise_for_status()
        data = resp.json()
        if str(data.get("id") or "") and str(data["id"]) != article_id:
            raise RuntimeError("知乎专栏文章 ID 校验不一致")
        author = data.get("author") or {}
        raw_html = str(data.get("content") or data.get("excerpt") or "")
        return ParsedContent(
            platform="zhihu",
            platform_name=self.display_name,
            content_type="专栏文章",
            url=f"https://zhuanlan.zhihu.com/p/{article_id}",
            title=str(data.get("title") or ""),
            body=clean_html_text(raw_html),
            body_html=sanitize_rich_html(raw_html),
            full_content_html=sanitize_rich_html(
                raw_html, allow_images=True, base_url="https://zhuanlan.zhihu.com/"
            ),
            full_body=True,
            author_name=str(author.get("name") or ""),
            author_badge=str(author.get("headline") or "")[:24],
            author_avatar=str(author.get("avatar_url") or ""),
            publish_time=format_timestamp(data.get("created")),
            cover_url=str(data.get("image_url") or ""),
            cover_referer="https://zhuanlan.zhihu.com/",
            stats=[
                StatItem("赞同", format_count(data.get("voteup_count", 0))),
                StatItem("评论", format_count(data.get("comment_count", 0))),
            ],
            specs=[SpecItem("文章ID", article_id)],
            tags=[
                str(t.get("name"))
                for t in (data.get("topics") or [])[:6]
                if t.get("name")
            ],
        )

    async def _parse_html_fallback(
        self, url: str, headers: dict[str, str], ctx: ParseContext
    ) -> ParsedContent:
        resp = await ctx.http.get(url, headers=headers)
        final_url = str(resp.url)
        final_path = urlparse(final_url).path.lower()
        meta = extract_og_meta(resp.text)
        title = (meta.get("og:title") or meta.get("page_title") or "").strip()
        desc = (meta.get("og:description") or meta.get("description") or "").strip()
        clean_title = title.replace(" - 知乎", "").strip()
        if (
            "/signin" in final_path
            or "/account/unhuman" in final_path
            or "安全验证" in title
            or (
                clean_title
                in {"知乎", "有问题，就会有答案", "知乎 - 有问题，就会有答案"}
                and not desc
            )
        ):
            raise RuntimeError("知乎页面触发登录或安全验证，请检查 Cookie")
        if not clean_title and not desc:
            raise RuntimeError("Zhihu HTML fallback returned no metadata")
        parsed = urlparse(url)
        is_article = (parsed.hostname or "").lower() == "zhuanlan.zhihu.com" or bool(
            ARTICLE_PATTERN.search(parsed.path)
        )
        return ParsedContent(
            platform="zhihu",
            platform_name=self.display_name,
            content_type="专栏文章" if is_article else "回答",
            url=url,
            title=clean_title,
            body=desc,
            full_body=True,
            cover_url=meta.get("og:image", ""),
            cover_referer=(
                "https://zhuanlan.zhihu.com/"
                if is_article
                else "https://www.zhihu.com/"
            ),
        )
