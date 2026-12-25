"""Data models shared across extraction, parsing, rendering, and sending."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

PlatformId = Literal[
    "bilibili",
    "douyin",
    "xiaohongshu",
    "zhihu",
    "weibo",
    "twitter",
    "youtube",
    "github",
    "wechat",
    "xiaoheihe",
    "tieba",
    "nga",
    "yamibo",
]

PLATFORM_DISPLAY_NAMES: dict[str, str] = {
    "bilibili": "B站",
    "douyin": "抖音",
    "xiaohongshu": "小红书",
    "zhihu": "知乎",
    "weibo": "微博",
    "twitter": "X",
    "youtube": "YouTube",
    "github": "GitHub",
    "wechat": "微信公众号",
    "xiaoheihe": "小黑盒",
    "tieba": "百度贴吧",
    "nga": "NGA",
    "yamibo": "百合会",
}

PLATFORM_BRAND_COLORS: dict[str, str] = {
    "bilibili": "#FB7299",
    "douyin": "#161823",
    "xiaohongshu": "#FF2442",
    "zhihu": "#0066FF",
    "weibo": "#E6162D",
    "twitter": "#0F1419",
    "youtube": "#FF0000",
    "github": "#24292F",
    "wechat": "#07C160",
    "xiaoheihe": "#111827",
    "tieba": "#3385FF",
    "nga": "#C8A04A",
    "yamibo": "#D96B8A",
}

OVERSEAS_PLATFORMS: frozenset[str] = frozenset({"twitter", "youtube", "github"})
ALL_PLATFORM_IDS: tuple[str, ...] = (
    "bilibili",
    "douyin",
    "xiaohongshu",
    "zhihu",
    "weibo",
    "twitter",
    "youtube",
    "github",
    "wechat",
    "xiaoheihe",
    "tieba",
    "nga",
    "yamibo",
)
COMMENT_SUPPORTED_PLATFORMS: frozenset[str] = frozenset(
    {"bilibili", "weibo", "xiaoheihe", "tieba", "nga", "yamibo"}
)
DOMESTIC_COOKIE_PLATFORMS: tuple[str, ...] = (
    "bilibili",
    "douyin",
    "xiaohongshu",
    "zhihu",
    "weibo",
    "xiaoheihe",
    "tieba",
    "nga",
    "yamibo",
)
GUEST_COOKIE_PLATFORMS: tuple[str, ...] = ("bilibili", "douyin", "weibo")


@dataclass(slots=True)
class ExtractedSource:
    """Raw URL extracted from an OneBot v11 message."""

    raw_url: str
    normalized_url: str
    source_type: Literal["text", "json", "xml", "share", "music"]
    hint_title: str = ""
    hint_desc: str = ""
    hint_cover: str = ""


@dataclass(slots=True)
class StatItem:
    """Single key-value engagement or metric counter."""

    label: str
    value: str


@dataclass(slots=True)
class SpecItem:
    """Additional metadata badge such as duration, resolution, or language."""

    label: str
    value: str


@dataclass(slots=True)
class CommentItem:
    """Hot comment preview entry."""

    author: str
    text: str
    likes: str = ""
    avatar_url: str = ""
    time_text: str = ""
    quote_author: str = ""
    quote_text: str = ""


@dataclass(slots=True)
class MediaItem:
    """Image or video attachment associated with parsed content."""

    kind: Literal["image", "video"]
    url: str
    referer: str = ""
    thumbnail_url: str = ""
    duration_seconds: float | None = None
    headers: dict[str, str] = field(default_factory=dict)
    local_path: str | None = None
    content_type: str = ""


@dataclass(slots=True)
class ParsedContent:
    """Normalized representation returned by every platform parser."""

    platform: PlatformId
    platform_name: str
    content_type: str
    url: str
    title: str = ""
    body: str = ""
    body_html: str = ""
    full_content_html: str = ""
    full_body: bool = False
    author_name: str = ""
    author_handle: str = ""
    author_avatar: str = ""
    author_badge: str = ""
    publish_time: str = ""
    cover_url: str = ""
    cover_referer: str = ""
    stats: list[StatItem] = field(default_factory=list)
    specs: list[SpecItem] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    comments: list[CommentItem] = field(default_factory=list)
    media: list[MediaItem] = field(default_factory=list)
    transcript_text: str = ""
    summary_text: str = ""
    extra: dict[str, str] = field(default_factory=dict)
    extra_cards: list[dict[str, str]] = field(default_factory=list)
    headers: dict[str, str] = field(default_factory=dict)

    @property
    def node_nickname(self) -> str:
        """Display name used for OneBot forward message nodes."""
        return f"{self.platform_name} + 解析助手"


@dataclass(slots=True)
class DownloadedMedia:
    """Downloaded attachment prepared for sending."""

    kind: Literal["image", "video"]
    path: str
    source_url: str
    size_bytes: int


@dataclass(slots=True)
class ParseResultBundle:
    """Full parsed result and rendered/downloaded outputs ready to send."""

    content: ParsedContent
    card_image_path: str | None = None
    card_image_url: str | None = None
    full_content_image_path: str | None = None
    full_content_image_url: str | None = None
    send_mode: str = ""
    extra_card_paths: list[str] = field(default_factory=list)
    extra_card_urls: list[str] = field(default_factory=list)
    attachments: list[DownloadedMedia] = field(default_factory=list)
    used_fallback: bool = False
    fallback_error: str = ""
