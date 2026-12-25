"""Base parser interface, registry, and shared formatting/HTML helpers."""

from __future__ import annotations

import html
import json
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any

from bs4 import BeautifulSoup

from ..core.config import PluginConfig
from ..core.cookie_manager import CookieManager
from ..core.http_client import HttpClient
from ..core.models import ExtractedSource, ParsedContent, PlatformId

CN_TZ = timezone(timedelta(hours=8))


def format_count(value: Any) -> str:
    """Format large integer counters compactly (e.g. 12500 -> ``1.2万``)."""
    try:
        num = int(float(value))
    except (TypeError, ValueError):
        return str(value) if value not in (None, "") else ""
    if num >= 100_000_000:
        return f"{num / 100_000_000:.1f}亿"
    if num >= 10_000:
        return f"{num / 10_000:.1f}万"
    return str(num)


def format_duration(seconds: float | int | None) -> str:
    """Format seconds as ``MM:SS`` or ``HH:MM:SS``."""
    if seconds is None:
        return ""
    total = max(0, int(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def format_timestamp(ts: Any) -> str:
    """Format Unix timestamp (seconds or ms) into ``YYYY-MM-DD HH:MM`` (UTC+8)."""
    try:
        val = float(ts)
    except (TypeError, ValueError):
        return ""
    if val <= 0:
        return ""
    if val > 10_000_000_000:
        val /= 1000.0
    try:
        return datetime.fromtimestamp(val, tz=CN_TZ).strftime("%Y-%m-%d %H:%M")
    except (OSError, OverflowError, ValueError):
        return ""


def format_rfc2822_timestamp(raw: str) -> str:
    """Format RFC 2822 dates (used by Weibo/Twitter APIs) into ``YYYY-MM-DD HH:MM``."""
    text = (raw or "").strip()
    if not text:
        return ""
    try:
        dt = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return text
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=CN_TZ)
    return dt.astimezone(CN_TZ).strftime("%Y-%m-%d %H:%M")


def clean_html_text(raw: str) -> str:
    """Strip HTML tags and normalize whitespace without splitting inline tags."""
    if not raw:
        return ""
    soup = BeautifulSoup(raw, "lxml")
    for br in soup.find_all("br"):
        br.replace_with("\n")
    for block in soup.find_all(
        ["p", "div", "li", "tr", "blockquote", "h1", "h2", "h3", "h4", "h5", "h6"]
    ):
        block.insert_before("\n")
        block.insert_after("\n")
    text = soup.get_text("")
    lines = [
        re.sub(r"[ \t\r\f\v\u00a0]+", " ", line).strip() for line in text.splitlines()
    ]
    compact = "\n".join(line for line in lines if line)
    return html.unescape(compact).strip()


def extract_og_meta(page_html: str) -> dict[str, str]:
    """Extract OpenGraph/meta title, description, image, and author from HTML."""
    soup = BeautifulSoup(page_html, "lxml")
    out: dict[str, str] = {}
    if soup.title and soup.title.string:
        out["page_title"] = soup.title.string.strip()
    for tag in soup.find_all("meta"):
        key = str(tag.get("property") or tag.get("name") or "").strip().lower()
        val = str(tag.get("content") or "").strip()
        if key and val and key not in out:
            out[key] = html.unescape(val)
    return out


def extract_assigned_json(page_html: str, marker: str) -> dict[str, Any] | None:
    """Extract a JSON object assigned after ``marker`` using balanced brace scanning."""
    idx = page_html.find(marker)
    if idx < 0:
        return None
    start = page_html.find("{", idx)
    if start < 0:
        return None
    depth = 0
    in_string = False
    escaped = False
    for pos in range(start, len(page_html)):
        ch = page_html[pos]
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                raw_json = page_html[start : pos + 1]
                raw_json = re.sub(r":\s*undefined\b", ": null", raw_json)
                raw_json = re.sub(r":\s*NaN\b", ": null", raw_json)
                raw_json = re.sub(r":\s*-?Infinity\b", ": null", raw_json)
                raw_json = re.sub(r"new\s+Map\([^)]*\)", "{}", raw_json)
                raw_json = re.sub(r"new\s+Set\([^)]*\)", "[]", raw_json)
                try:
                    loaded = json.loads(raw_json)
                    return loaded if isinstance(loaded, dict) else None
                except json.JSONDecodeError:
                    return None
    return None


@dataclass(slots=True)
class ParseContext:
    """Shared dependencies passed into each platform parser."""

    http: HttpClient
    cookies: CookieManager
    config: PluginConfig


class BaseParser(ABC):
    """Abstract base class for every platform parser."""

    platform_id: PlatformId
    display_name: str

    @abstractmethod
    def match(self, url: str) -> bool:
        """Return True when this parser handles the given canonical URL."""

    @abstractmethod
    async def parse(
        self,
        url: str,
        source: ExtractedSource,
        ctx: ParseContext,
    ) -> ParsedContent:
        """Fetch and normalize structured content for ``url``."""


class ParserRegistry:
    """Ordered registry mapping URLs to enabled platform parsers."""

    def __init__(self, parsers: list[BaseParser] | None = None) -> None:
        self._parsers: list[BaseParser] = list(parsers or [])

    def register(self, parser: BaseParser) -> None:
        """Append a parser instance to the registry."""
        self._parsers.append(parser)

    def match(self, url: str, config: PluginConfig | None = None) -> BaseParser | None:
        """Find the first enabled parser matching ``url``."""
        for parser in self._parsers:
            if config is not None and not config.is_platform_enabled(
                parser.platform_id
            ):
                continue
            if parser.match(url):
                return parser
        return None


def build_default_registry() -> ParserRegistry:
    """Instantiate and register all 13 built-in platform parsers."""
    from .bilibili import BilibiliParser
    from .douyin import DouyinParser
    from .github import GitHubParser
    from .nga import NgaParser
    from .tieba import TiebaParser
    from .twitter import TwitterParser
    from .wechat import WeChatParser
    from .weibo import WeiboParser
    from .xiaoheihe import XiaoHeiHeParser
    from .xiaohongshu import XiaoHongShuParser
    from .yamibo import YamiboParser
    from .youtube import YouTubeParser
    from .zhihu import ZhihuParser

    return ParserRegistry(
        [
            BilibiliParser(),
            DouyinParser(),
            XiaoHongShuParser(),
            ZhihuParser(),
            WeiboParser(),
            TwitterParser(),
            YouTubeParser(),
            GitHubParser(),
            WeChatParser(),
            XiaoHeiHeParser(),
            TiebaParser(),
            NgaParser(),
            YamiboParser(),
        ]
    )
