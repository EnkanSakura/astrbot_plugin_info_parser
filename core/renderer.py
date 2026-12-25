"""Card rendering via AstrBot html_render with inline Data URIs and media downloads."""

from __future__ import annotations

import base64
import io
from pathlib import Path
from typing import Any

from PIL import Image as PILImage

from astrbot.api import logger as astrbot_logger

from .cache import TempMediaManager
from .config import PluginConfig
from .http_client import DEFAULT_USER_AGENT, HttpClient
from .models import (
    OVERSEAS_PLATFORMS,
    PLATFORM_BRAND_COLORS,
    DownloadedMedia,
    ParsedContent,
    ParseResultBundle,
)

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"
EMOJI_FONT_PATH = (
    Path(__file__).resolve().parent.parent / "assets" / "fonts" / "Twemoji.Mozilla.ttf"
)
MAX_INLINE_IMAGE_BYTES = 12 * 1024 * 1024  # allow full-res covers before Pillow resize
MAX_TOTAL_DATA_URI_CHARS = 1_800_000  # stay safely under remote T2I 413 limits

# Cookie isolation: never leak session/auth headers to third-party or media CDNs.
SENSITIVE_MEDIA_HEADERS: frozenset[str] = frozenset(
    {
        "cookie",
        "authorization",
        "proxy-authorization",
        "x-csrf-token",
        "x-xsrf-token",
    }
)

# (single_max_w, single_max_h, grid_max_dim, jpeg_quality, total_data_uri_budget)
IMAGE_QUALITY_PRESETS: dict[str, tuple[int, int, int, int, int]] = {
    "original": (1440, 1440, 720, 92, 2_400_000),
    "high": (1080, 960, 560, 82, 1_800_000),
    "medium": (840, 720, 440, 72, 1_300_000),
    "low": (600, 540, 320, 60, 900_000),
}


def _strip_sensitive_headers(headers: dict[str, str]) -> dict[str, str]:
    return {
        k: v for k, v in headers.items() if k.lower() not in SENSITIVE_MEDIA_HEADERS
    }


def _apply_twitter_img_quality(url: str, quality: str) -> str:
    if "pbs.twimg.com/media/" not in url or "name=" not in url:
        return url
    target = {
        "original": "name=orig",
        "high": "name=large",
        "medium": "name=medium",
        "low": "name=small",
    }.get(quality, "name=large")
    for token in ("name=orig", "name=large", "name=medium", "name=small"):
        if token in url:
            return url.replace(token, target)
    return url


def contains_emoji_or_flag(text: str) -> bool:
    """Return True if ``text`` contains emoji/regional-indicator codepoints."""
    for ch in text:
        cp = ord(ch)
        if (
            0x1F1E6 <= cp <= 0x1F1FF  # Regional indicator flags
            or 0x1F300 <= cp <= 0x1FAFF  # Pictographs, emoticons, symbols
            or 0x2600 <= cp <= 0x27BF  # Misc symbols & dingbats
        ):
            return True
    return False


def _truncate_text(text: str, limit: int) -> str:
    cleaned = text.strip()
    if limit <= 0 or len(cleaned) <= limit:
        return cleaned
    return cleaned[:limit].rstrip() + "…"


def _compress_to_data_uri(
    raw_bytes: bytes,
    *,
    max_width: int,
    max_height: int,
    quality: int = 78,
) -> str:
    """Decode, resize, and re-encode image bytes into a compact JPEG Data URI."""
    with PILImage.open(io.BytesIO(raw_bytes)) as img:
        if img.mode in ("RGBA", "LA", "P"):
            bg = PILImage.new("RGB", img.size, (255, 255, 255))
            rgba = img.convert("RGBA")
            bg.paste(rgba, mask=rgba.split()[-1])
            work = bg
        else:
            work = img.convert("RGB")
        work.thumbnail((max_width, max_height), PILImage.Resampling.LANCZOS)
        out = io.BytesIO()
        work.save(out, format="JPEG", quality=quality, optimize=True)
    encoded = base64.b64encode(out.getvalue()).decode("ascii")
    return f"data:image/jpeg;base64,{encoded}"


def format_fallback_text(content: ParsedContent, config: PluginConfig) -> str:
    """Build readable plain-text summary used when html_render fails."""
    pcfg = config.for_platform(content.platform)
    lines: list[str] = [f"【{content.platform_name} · {content.content_type}】"]
    if pcfg.show_basic_info:
        if content.title:
            lines.append(f"标题：{content.title}")
        if content.author_name:
            author = content.author_name
            if content.author_handle:
                author += f" ({content.author_handle})"
            lines.append(f"作者：{author}")
        if content.publish_time:
            lines.append(f"时间：{content.publish_time}")
        if content.stats:
            lines.append(
                "数据：" + " · ".join(f"{s.label} {s.value}" for s in content.stats)
            )
    if pcfg.show_specs and content.specs:
        lines.append(
            "规格：" + " | ".join(f"{s.label}: {s.value}" for s in content.specs)
        )
    if pcfg.show_body_preview and content.body:
        lines.append("")
        lines.append(_truncate_text(content.body, pcfg.max_body_chars))
    if content.summary_text:
        lines.append("")
        lines.append(f"AI 摘要：{content.summary_text}")
    if pcfg.show_hot_comments and content.comments and pcfg.max_comments > 0:
        lines.append("")
        lines.append("热门评论：")
        for idx, c in enumerate(content.comments[: pcfg.max_comments], start=1):
            suffix = f" ({c.likes})" if c.likes else ""
            if c.quote_author or c.quote_text:
                q_head = f"{c.quote_author}：" if c.quote_author else ""
                q_body = _truncate_text(c.quote_text, 60) if c.quote_text else ""
                lines.append(
                    f"{idx}. {c.author}{suffix}\n"
                    f"   > {q_head}{q_body}\n"
                    f"   {_truncate_text(c.text, 120)}"
                )
            else:
                lines.append(
                    f"{idx}. {c.author}{suffix}: {_truncate_text(c.text, 120)}"
                )
    if pcfg.include_normalized_url and content.url:
        lines.append("")
        lines.append(f"原链接：{content.url}")
    return "\n".join(lines).strip()


class CardRenderer:
    """Renders platform-native HTML cards and downloads media attachments."""

    def __init__(
        self,
        *,
        plugin: Any,
        config: PluginConfig,
        http_client: HttpClient,
        temp_manager: TempMediaManager,
        logger: Any = None,
    ) -> None:
        self._plugin = plugin
        self._config = config
        self._http = http_client
        self._temp = temp_manager
        self._logger = logger or astrbot_logger
        self._base_css_cache: str | None = None
        self._emoji_font_css_cache: str | None = None

    def _load_emoji_font_css(self) -> str:
        if self._emoji_font_css_cache is None:
            if EMOJI_FONT_PATH.is_file():
                b64 = base64.b64encode(EMOJI_FONT_PATH.read_bytes()).decode("ascii")
                self._emoji_font_css_cache = (
                    '@font-face { font-family: "TwemojiBundled"; '
                    f'src: url("data:font/ttf;base64,{b64}") format("truetype"); '
                    "font-display: swap; }\n"
                )
            else:
                self._emoji_font_css_cache = ""
        return self._emoji_font_css_cache

    def _load_template(self, platform: str) -> str:
        path = TEMPLATES_DIR / f"{platform}.html"
        if not path.exists():
            path = TEMPLATES_DIR / "bilibili.html"
        return path.read_text(encoding="utf-8")

    def _load_base_css(self) -> str:
        if self._base_css_cache is None:
            css_path = TEMPLATES_DIR / "_base.css"
            self._base_css_cache = (
                css_path.read_text(encoding="utf-8") if css_path.exists() else ""
            )
        return self._base_css_cache

    async def _fetch_data_uri(
        self,
        url: str,
        *,
        use_proxy: bool,
        headers: dict[str, str],
        max_width: int,
        max_height: int,
        quality: int,
    ) -> str:
        if not url:
            return ""
        if url.startswith("data:image/"):
            return url
        try:
            raw, _ = await self._http.download_bytes(
                url,
                max_bytes=MAX_INLINE_IMAGE_BYTES,
                use_proxy=use_proxy,
                headers=headers,
            )
            uri = _compress_to_data_uri(
                raw, max_width=max_width, max_height=max_height, quality=quality
            )
            if self._config.debug_log:
                self._logger.info(
                    "[InfoParser DEBUG] Inline image ok: url=%s bytes=%d uri_chars=%d",
                    url[:120],
                    len(raw),
                    len(uri),
                )
            return uri
        except Exception as exc:
            if self._config.debug_log:
                self._logger.info(
                    "[InfoParser DEBUG] Inline image skipped: url=%s err=%s",
                    url[:120],
                    exc,
                )
            else:
                self._logger.debug("Inline image fetch skipped (%s): %s", url, exc)
            return ""

    async def _build_template_data(self, content: ParsedContent) -> dict[str, Any]:
        pcfg = self._config.for_platform(content.platform)
        use_proxy = content.platform in OVERSEAS_PLATFORMS
        img_quality = self._config.image_quality
        single_w, single_h, grid_dim, jpeg_q, uri_budget = IMAGE_QUALITY_PRESETS.get(
            img_quality, IMAGE_QUALITY_PRESETS["high"]
        )
        base_headers: dict[str, str] = {"User-Agent": DEFAULT_USER_AGENT}
        if content.cover_referer:
            base_headers["Referer"] = content.cover_referer
        elif content.url:
            base_headers["Referer"] = content.url
        base_headers.update(_strip_sensitive_headers(content.headers))

        budget_used = 0
        cover_data_uri = ""
        avatar_data_uri = ""
        media_grid: list[dict[str, Any]] = []

        # Populate multi-image grids for Twitter/X (up to 4), Bilibili dynamics (up to 9),
        # and XiaoHeiHe posts (up to 9).
        is_bili_dynamic = (
            content.platform == "bilibili" and content.content_type == "动态"
        )
        grid_candidates = (
            content.media[:4]
            if content.platform == "twitter"
            else (
                [m for m in content.media if m.kind == "image"][:9]
                if is_bili_dynamic or content.platform == "xiaoheihe"
                else []
            )
        )
        if pcfg.show_basic_info and grid_candidates:
            single_item = len(grid_candidates) == 1
            for item in grid_candidates:
                preview_url = item.thumbnail_url if item.kind == "video" else item.url
                if not preview_url:
                    continue
                preview_url = _apply_twitter_img_quality(
                    preview_url,
                    "large" if img_quality == "original" else img_quality,
                )
                if budget_used >= uri_budget:
                    break
                uri = await self._fetch_data_uri(
                    preview_url,
                    use_proxy=use_proxy,
                    headers=base_headers,
                    max_width=single_w if single_item else grid_dim,
                    max_height=single_h if single_item else grid_dim,
                    quality=jpeg_q if single_item else max(58, jpeg_q - 6),
                )
                if uri:
                    budget_used += len(uri)
                    media_grid.append({"src": uri, "is_video": item.kind == "video"})

        if pcfg.show_basic_info:
            if content.cover_url and not media_grid:
                inline_cover_url = _apply_twitter_img_quality(
                    content.cover_url,
                    "large" if img_quality == "original" else img_quality,
                )
                cover_data_uri = await self._fetch_data_uri(
                    inline_cover_url,
                    use_proxy=use_proxy,
                    headers=base_headers,
                    max_width=single_w,
                    max_height=single_h,
                    quality=jpeg_q,
                )
                budget_used += len(cover_data_uri)
            if content.author_avatar and budget_used < uri_budget:
                avatar_data_uri = await self._fetch_data_uri(
                    content.author_avatar,
                    use_proxy=use_proxy,
                    headers=base_headers,
                    max_width=144,
                    max_height=144,
                    quality=78,
                )
                budget_used += len(avatar_data_uri)

        body_text = ""
        body_html = ""
        if pcfg.show_body_preview:
            if content.body_html:
                body_html = content.body_html
            if content.body:
                body_text = (
                    content.body.strip()
                    if content.full_body
                    else _truncate_text(content.body, pcfg.max_body_chars)
                )

        comments_payload: list[dict[str, str]] = []
        if pcfg.show_hot_comments and pcfg.max_comments > 0:
            for comment in content.comments[: pcfg.max_comments]:
                c_avatar = ""
                if comment.avatar_url and budget_used + 40_000 < uri_budget:
                    c_avatar = await self._fetch_data_uri(
                        comment.avatar_url,
                        use_proxy=use_proxy,
                        headers=base_headers,
                        max_width=88,
                        max_height=88,
                        quality=72,
                    )
                    budget_used += len(c_avatar)
                comments_payload.append(
                    {
                        "author": comment.author,
                        "text": _truncate_text(comment.text, 160),
                        "likes": comment.likes,
                        "time_text": comment.time_text,
                        "avatar": c_avatar,
                        "quote_author": comment.quote_author,
                        "quote_text": _truncate_text(comment.quote_text, 90),
                    }
                )

        # If body + cover exceeded the T2I safe threshold, retry without comment avatars.
        if budget_used > uri_budget:
            for item in comments_payload:
                item["avatar"] = ""

        combined_text = " ".join(
            [
                content.title,
                content.author_name,
                body_text,
                content.summary_text,
                *(c["text"] for c in comments_payload),
            ]
        )
        base_css = self._load_base_css()
        if contains_emoji_or_flag(combined_text):
            base_css = self._load_emoji_font_css() + base_css

        return {
            "base_css": base_css,
            "brand_color": PLATFORM_BRAND_COLORS.get(content.platform, "#334155"),
            "platform": content.platform,
            "platform_name": content.platform_name,
            "content_type": content.content_type,
            "url": content.url,
            "show_basic_info": pcfg.show_basic_info,
            "show_body_preview": pcfg.show_body_preview,
            "show_hot_comments": pcfg.show_hot_comments,
            "show_specs": pcfg.show_specs,
            "title": content.title,
            "author_name": content.author_name,
            "author_handle": content.author_handle,
            "author_badge": content.author_badge,
            "author_avatar": avatar_data_uri,
            "publish_time": content.publish_time,
            "cover_image": cover_data_uri,
            "stats": [{"label": s.label, "value": s.value} for s in content.stats],
            "specs": [{"label": s.label, "value": s.value} for s in content.specs],
            "tags": content.tags[:8] if pcfg.show_specs else [],
            "body": body_text,
            "body_html": body_html,
            "media_grid": media_grid,
            "summary_text": content.summary_text,
            "comments": comments_payload,
            "extra": content.extra,
        }

    async def download_attachments(
        self, content: ParsedContent
    ) -> list[DownloadedMedia]:
        """Download eligible images and short videos within configured limits."""
        downloaded: list[DownloadedMedia] = []
        use_proxy = content.platform in OVERSEAS_PLATFORMS
        image_count = 0
        video_added = False
        max_image_bytes = 15 * 1024 * 1024
        max_video_bytes = self._config.max_video_mb * 1024 * 1024

        for item in content.media:
            headers = {"User-Agent": DEFAULT_USER_AGENT}
            if item.referer:
                headers["Referer"] = item.referer
            elif content.cover_referer:
                headers["Referer"] = content.cover_referer
            headers.update(_strip_sensitive_headers(content.headers))
            headers.update(_strip_sensitive_headers(item.headers))

            download_url = item.url
            if item.kind == "image":
                download_url = _apply_twitter_img_quality(
                    download_url, self._config.image_quality
                )

            if item.kind == "image":
                if (
                    not self._config.download_images
                    or image_count >= self._config.max_images
                ):
                    continue
                try:
                    path, size = await self._http.download_to_temp(
                        download_url,
                        max_bytes=max_image_bytes,
                        default_suffix=".jpg",
                        use_proxy=use_proxy,
                        headers=headers,
                    )
                    downloaded.append(
                        DownloadedMedia(
                            kind="image",
                            path=str(path),
                            source_url=item.url,
                            size_bytes=size,
                        )
                    )
                    image_count += 1
                    if self._config.debug_log:
                        self._logger.info(
                            "[InfoParser DEBUG] Image downloaded: platform=%s idx=%d bytes=%d url=%s",
                            content.platform,
                            image_count,
                            size,
                            item.url[:120],
                        )
                except Exception as exc:
                    if self._config.debug_log:
                        self._logger.info(
                            "[InfoParser DEBUG] Image download failed: platform=%s err=%s url=%s",
                            content.platform,
                            exc,
                            item.url[:120],
                        )
                    else:
                        self._logger.debug(
                            "Image download failed (%s): %s", item.url, exc
                        )
            elif item.kind == "video":
                if video_added or not self._config.download_video:
                    continue
                if (
                    item.duration_seconds is not None
                    and item.duration_seconds > self._config.max_video_seconds
                ):
                    self._logger.info(
                        "Skipping %s video download: duration %.1fs exceeds %ds limit.",
                        content.platform,
                        item.duration_seconds,
                        self._config.max_video_seconds,
                    )
                    continue
                try:
                    path, size = await self._http.download_to_temp(
                        item.url,
                        max_bytes=max_video_bytes,
                        default_suffix=".mp4",
                        use_proxy=use_proxy,
                        headers=headers,
                    )
                    downloaded.append(
                        DownloadedMedia(
                            kind="video",
                            path=str(path),
                            source_url=item.url,
                            size_bytes=size,
                        )
                    )
                    video_added = True
                    if self._config.debug_log:
                        self._logger.info(
                            "[InfoParser DEBUG] Video downloaded: platform=%s bytes=%d dur=%s url=%s",
                            content.platform,
                            size,
                            item.duration_seconds,
                            item.url[:120],
                        )
                except Exception as exc:
                    if self._config.debug_log:
                        self._logger.info(
                            "[InfoParser DEBUG] Video download failed: platform=%s err=%s url=%s",
                            content.platform,
                            exc,
                            item.url[:120],
                        )
                    else:
                        self._logger.debug(
                            "Video download failed (%s): %s", item.url, exc
                        )

        # If html_render falls back and no image attachment was queued, grab the cover image.
        return downloaded

    async def ensure_fallback_cover(
        self, content: ParsedContent, attachments: list[DownloadedMedia]
    ) -> list[DownloadedMedia]:
        """Ensure a cover image is available when falling back to text+image forward nodes."""
        if any(a.kind == "image" for a in attachments) or not content.cover_url:
            return attachments
        headers = {"User-Agent": DEFAULT_USER_AGENT}
        if content.cover_referer:
            headers["Referer"] = content.cover_referer
        headers.update(_strip_sensitive_headers(content.headers))
        try:
            path, size = await self._http.download_to_temp(
                content.cover_url,
                max_bytes=10 * 1024 * 1024,
                default_suffix=".jpg",
                use_proxy=content.platform in OVERSEAS_PLATFORMS,
                headers=headers,
            )
            attachments.insert(
                0,
                DownloadedMedia(
                    kind="image",
                    path=str(path),
                    source_url=content.cover_url,
                    size_bytes=size,
                ),
            )
        except Exception as exc:
            self._logger.debug("Fallback cover download failed: %s", exc)
        return attachments

    async def render_and_prepare(
        self, content: ParsedContent, *, umo: str | None = None
    ) -> ParseResultBundle:
        """Render cards via AstrBot ``html_render`` (same pipeline as GitHub README)."""
        from .full_content import build_full_content_data, is_long_or_mixed_content

        bundle = ParseResultBundle(content=content)
        pcfg = self._config.for_platform(content.platform)

        # Resolve effective Yamibo per-board mode or general auto long/mixed detection.
        mode = "auto"
        if content.platform == "yamibo":
            extra = content.extra or {}
            mode = self._config.yamibo_render_mode(
                fid=str(extra.get("forum_fid") or ""),
                forum_name=str(extra.get("forum_name") or ""),
            )
        if mode == "auto" and is_long_or_mixed_content(content, pcfg.max_body_chars):
            mode = "full_image"
        bundle.send_mode = mode

        need_full_image = mode in {"full_image", "forward_brief_and_image"}
        need_brief_card = mode in {"auto", "brief", "forward_brief_and_image"}

        if need_full_image and pcfg.prefer_html_render:
            try:
                _, _, _, jpeg_q, uri_budget = IMAGE_QUALITY_PRESETS.get(
                    self._config.image_quality, IMAGE_QUALITY_PRESETS["high"]
                )
                full_tmpl = self._load_template("full_content")
                full_data = await build_full_content_data(
                    content=content,
                    http_client=self._http,
                    base_css=self._load_base_css(),
                    emoji_font_css=self._load_emoji_font_css(),
                    uri_budget=uri_budget,
                    quality=jpeg_q,
                    strip_sensitive_fn=_strip_sensitive_headers,
                    compress_fn=_compress_to_data_uri,
                    contains_emoji_fn=contains_emoji_or_flag,
                    logger=self._logger,
                )
                full_rendered = await self._plugin.html_render(
                    full_tmpl,
                    full_data,
                    return_url=False,
                    options={
                        "type": "png",
                        "full_page": True,
                        "viewport_width": 900,
                        "viewport_height": 100,
                        "device_scale_factor_level": "high",
                    },
                    umo=umo,
                )
                if full_rendered and isinstance(full_rendered, str):
                    if full_rendered.startswith(("http://", "https://")):
                        bundle.full_content_image_url = full_rendered
                    elif Path(full_rendered).exists():
                        bundle.full_content_image_path = full_rendered
                    if self._config.debug_log:
                        self._logger.info(
                            "[InfoParser DEBUG] Full-content card rendered: platform=%s mode=%s target=%s",
                            content.platform,
                            mode,
                            bundle.full_content_image_path
                            or bundle.full_content_image_url,
                        )
            except Exception as exc:
                self._logger.warning(
                    "Full-content html_render failed for %s (%s); falling back to brief card.",
                    content.platform,
                    exc,
                )

            if not (bundle.full_content_image_path or bundle.full_content_image_url):
                need_brief_card = True
                if mode == "full_image":
                    bundle.send_mode = "brief"
        elif need_full_image:
            need_brief_card = True
            if mode == "full_image":
                bundle.send_mode = "brief"

        if need_brief_card and pcfg.prefer_html_render:
            try:
                tmpl = self._load_template(content.platform)
                data = await self._build_template_data(content)
                rendered = await self._plugin.html_render(
                    tmpl,
                    data,
                    return_url=False,
                    options={
                        "type": "png",
                        "full_page": True,
                        "viewport_width": 680,
                        "viewport_height": 100,
                        "device_scale_factor_level": "high",
                    },
                    umo=umo,
                )
                if rendered and isinstance(rendered, str):
                    if rendered.startswith(("http://", "https://")):
                        bundle.card_image_url = rendered
                    elif Path(rendered).exists():
                        bundle.card_image_path = rendered
                    else:
                        bundle.used_fallback = True
                        bundle.fallback_error = f"Unexpected render result: {rendered}"
                    if self._config.debug_log:
                        self._logger.info(
                            "[InfoParser DEBUG] html_render result: platform=%s fallback=%s target=%s",
                            content.platform,
                            bundle.used_fallback,
                            bundle.card_image_path
                            or bundle.card_image_url
                            or bundle.fallback_error,
                        )
                else:
                    bundle.used_fallback = True
                    bundle.fallback_error = "Empty html_render output"
            except Exception as exc:
                self._logger.warning(
                    "html_render failed for %s (%s); falling back to forward message.",
                    content.platform,
                    exc,
                )
                bundle.used_fallback = True
                bundle.fallback_error = str(exc)

            # Render optional secondary cards (e.g. GitHub full README dark card).
            if not bundle.used_fallback and content.extra_cards:
                for extra_idx, extra_spec in enumerate(content.extra_cards, start=1):
                    tmpl_name = str(extra_spec.get("template") or "")
                    if not tmpl_name:
                        continue
                    try:
                        extra_tmpl = self._load_template(tmpl_name)
                        extra_data = {
                            "base_css": self._load_base_css(),
                            "platform": content.platform,
                            "platform_name": content.platform_name,
                            "title": extra_spec.get("title") or content.title,
                            "url": content.url,
                            "html_content": extra_spec.get("html_content") or "",
                            "subtitle": extra_spec.get("subtitle") or "",
                            "_extra_index": extra_idx,
                        }
                        extra_rendered = await self._plugin.html_render(
                            extra_tmpl,
                            extra_data,
                            return_url=False,
                            options={
                                "type": "png",
                                "full_page": True,
                                "viewport_width": 900,
                                "viewport_height": 100,
                                "device_scale_factor_level": "high",
                            },
                            umo=umo,
                        )
                        if extra_rendered and isinstance(extra_rendered, str):
                            if extra_rendered.startswith(("http://", "https://")):
                                bundle.extra_card_urls.append(extra_rendered)
                            elif Path(extra_rendered).exists():
                                bundle.extra_card_paths.append(extra_rendered)
                            if self._config.debug_log:
                                self._logger.info(
                                    "[InfoParser DEBUG] Extra card %d rendered: template=%s target=%s",
                                    extra_idx,
                                    tmpl_name,
                                    extra_rendered,
                                )
                    except Exception as exc:
                        self._logger.warning(
                            "Extra card render failed (%s): %s", tmpl_name, exc
                        )
        elif need_brief_card:
            bundle.used_fallback = True

        bundle.attachments = await self.download_attachments(content)
        if bundle.used_fallback:
            bundle.attachments = await self.ensure_fallback_cover(
                content, bundle.attachments
            )
        return bundle
