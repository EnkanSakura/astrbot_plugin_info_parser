"""Typed wrapper over AstrBot plugin configuration dict."""

from __future__ import annotations

import json
from typing import Any

DISPLAY_BOOL_FIELDS: tuple[str, ...] = (
    "show_basic_info",
    "show_body_preview",
    "show_hot_comments",
    "show_specs",
    "include_normalized_url",
    "prefer_html_render",
)
DISPLAY_INT_FIELDS: tuple[str, ...] = ("max_body_chars", "max_comments")
DISPLAY_FIELDS: tuple[str, ...] = DISPLAY_BOOL_FIELDS + DISPLAY_INT_FIELDS
YAMIBO_RENDER_MODES: frozenset[str] = frozenset(
    {"auto", "brief", "full_image", "forward_brief_and_image"}
)


def _to_int(value: Any, default: int, minimum: int = 0) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, parsed)


def _to_str_set(value: Any) -> set[str]:
    if not isinstance(value, list):
        return set()
    return {str(item).strip() for item in value if str(item).strip()}


class PluginConfig:
    """Read-only accessor for the plugin's nested ``_conf_schema.json`` config."""

    def __init__(self, raw: dict[str, Any] | None = None) -> None:
        self._raw = raw if raw is not None else {}

    def _section(self, name: str) -> dict[str, Any]:
        section = self._raw.get(name)
        return section if isinstance(section, dict) else {}

    # General & filtering
    @property
    def enabled(self) -> bool:
        return bool(self._section("general").get("enabled", True))

    @property
    def enable_group(self) -> bool:
        return bool(self._section("general").get("enable_group", True))

    @property
    def enable_private(self) -> bool:
        return bool(self._section("general").get("enable_private", True))

    @property
    def group_filter_mode(self) -> str:
        mode = str(self._section("general").get("group_filter_mode", "blacklist"))
        return mode if mode in {"blacklist", "whitelist"} else "blacklist"

    @property
    def group_filter_list(self) -> set[str]:
        return _to_str_set(self._section("general").get("group_filter_list", []))

    @property
    def private_filter_mode(self) -> str:
        mode = str(self._section("general").get("private_filter_mode", "blacklist"))
        return mode if mode in {"blacklist", "whitelist"} else "blacklist"

    @property
    def private_filter_list(self) -> set[str]:
        return _to_str_set(self._section("general").get("private_filter_list", []))

    @property
    def cooldown_seconds(self) -> int:
        return _to_int(self._section("general").get("cooldown_seconds", 60), 60, 0)

    @property
    def cache_ttl_seconds(self) -> int:
        return _to_int(self._section("general").get("cache_ttl_seconds", 600), 600, 0)

    @property
    def debug_reply_error(self) -> bool:
        return bool(self._section("general").get("debug_reply_error", False))

    @property
    def debug_log(self) -> bool:
        return bool(self._section("general").get("debug_log", False))

    # Display toggles
    @property
    def show_basic_info(self) -> bool:
        return bool(self._section("display").get("show_basic_info", True))

    @property
    def show_body_preview(self) -> bool:
        return bool(self._section("display").get("show_body_preview", True))

    @property
    def max_body_chars(self) -> int:
        return _to_int(self._section("display").get("max_body_chars", 280), 280, 0)

    @property
    def show_hot_comments(self) -> bool:
        return bool(self._section("display").get("show_hot_comments", True))

    @property
    def max_comments(self) -> int:
        return _to_int(self._section("display").get("max_comments", 3), 3, 0)

    @property
    def show_specs(self) -> bool:
        return bool(self._section("display").get("show_specs", True))

    @property
    def include_normalized_url(self) -> bool:
        return bool(self._section("display").get("include_normalized_url", True))

    @property
    def prefer_html_render(self) -> bool:
        return bool(self._section("display").get("prefer_html_render", True))

    # Media limits
    @property
    def download_images(self) -> bool:
        return bool(self._section("media").get("download_images", True))

    @property
    def max_images(self) -> int:
        return _to_int(self._section("media").get("max_images", 9), 9, 0)

    @property
    def download_video(self) -> bool:
        return bool(self._section("media").get("download_video", True))

    @property
    def max_video_mb(self) -> int:
        return _to_int(self._section("media").get("max_video_mb", 30), 30, 1)

    @property
    def max_video_seconds(self) -> int:
        return _to_int(self._section("media").get("max_video_seconds", 180), 180, 1)

    @property
    def image_quality(self) -> str:
        val = str(self._section("media").get("image_quality", "high")).strip().lower()
        return val if val in {"original", "high", "medium", "low"} else "high"

    @property
    def video_quality(self) -> str:
        val = str(self._section("media").get("video_quality", "720p")).strip().lower()
        return val if val in {"1080p", "720p", "480p", "360p"} else "720p"

    @property
    def temp_cleanup_seconds(self) -> int:
        return _to_int(
            self._section("media").get("temp_cleanup_seconds", 3600), 3600, 60
        )

    @property
    def cleanup_after_send(self) -> bool:
        return bool(self._section("media").get("cleanup_after_send", True))

    # LLM summary
    @property
    def enable_llm_summary(self) -> bool:
        return bool(self._section("llm").get("enable_summary", False))

    @property
    def llm_provider_id(self) -> str:
        return str(self._section("llm").get("provider_id", "")).strip()

    @property
    def max_summary_chars(self) -> int:
        return _to_int(self._section("llm").get("max_summary_chars", 120), 120, 20)

    # Network & overseas public APIs
    @property
    def proxy(self) -> str:
        return str(self._section("network").get("proxy", "")).strip()

    @property
    def timeout_seconds(self) -> int:
        return _to_int(self._section("network").get("timeout_seconds", 15), 15, 3)

    @property
    def enable_overseas_public_api(self) -> bool:
        return bool(self._section("network").get("enable_overseas_public_api", True))

    @property
    def fxtwitter_endpoint(self) -> str:
        val = str(
            self._section("network").get(
                "fxtwitter_endpoint", "https://api.fxtwitter.com"
            )
        ).strip()
        return (val or "https://api.fxtwitter.com").rstrip("/")

    @property
    def vxtwitter_endpoint(self) -> str:
        val = str(
            self._section("network").get(
                "vxtwitter_endpoint", "https://api.vxtwitter.com"
            )
        ).strip()
        return (val or "https://api.vxtwitter.com").rstrip("/")

    @property
    def enable_playwright_fallback(self) -> bool:
        return bool(self._section("network").get("enable_playwright_fallback", False))

    # Platforms & cookies
    def is_platform_enabled(self, platform_id: str) -> bool:
        """Return whether the specified platform parser is enabled."""
        return bool(self._section("platforms").get(platform_id, True))

    @property
    def auto_guest_cookie(self) -> bool:
        return bool(self._section("cookies").get("auto_guest_cookie", True))

    @property
    def enable_browser_import(self) -> bool:
        return bool(self._section("cookies").get("enable_browser_import", False))

    @property
    def browser_name(self) -> str:
        name = str(self._section("cookies").get("browser_name", "auto")).lower()
        return name if name in {"auto", "chrome", "edge", "firefox"} else "auto"

    def manual_cookie(self, platform_id: str) -> str:
        """Return manually configured cookie string for a platform."""
        return str(self._section("cookies").get(platform_id, "")).strip()

    @property
    def github_token(self) -> str:
        return str(self._section("cookies").get("github_token", "")).strip()

    # Per-platform display overrides
    def platform_overrides(self) -> dict[str, dict[str, Any]]:
        """Parse per-platform card display overrides from ``platform_display``."""
        raw = self._raw.get("platform_display")
        parsed: Any = raw
        if isinstance(raw, str):
            text = raw.strip()
            if not text:
                return {}
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError:
                return {}
        if not isinstance(parsed, dict):
            return {}
        out: dict[str, dict[str, Any]] = {}
        for pid, entry in parsed.items():
            if not isinstance(entry, dict):
                continue
            cleaned: dict[str, Any] = {}
            for key in DISPLAY_BOOL_FIELDS:
                if key in entry:
                    cleaned[key] = bool(entry[key])
            for key in DISPLAY_INT_FIELDS:
                if key in entry:
                    cleaned[key] = _to_int(entry[key], 0, 0)
            if cleaned:
                out[str(pid)] = cleaned
        return out

    def effective_display(self, platform_id: str) -> dict[str, Any]:
        """Return resolved card display settings for ``platform_id``."""
        base: dict[str, Any] = {
            "show_basic_info": self.show_basic_info,
            "show_body_preview": self.show_body_preview,
            "max_body_chars": self.max_body_chars,
            "show_hot_comments": self.show_hot_comments,
            "max_comments": self.max_comments,
            "show_specs": self.show_specs,
            "include_normalized_url": self.include_normalized_url,
            "prefer_html_render": self.prefer_html_render,
        }
        override = self.platform_overrides().get(platform_id)
        if override:
            base.update(override)
        return base

    def for_platform(self, platform_id: str) -> _PlatformConfigView:
        """Return a config view with per-platform display overrides applied."""
        return _PlatformConfigView(self, platform_id)

    def yamibo_board_config(self) -> dict[str, Any]:
        """Parse Yamibo per-board render mode settings."""
        raw = self._raw.get("yamibo_board_modes")
        parsed: Any = raw
        if isinstance(raw, str):
            text = raw.strip()
            if not text:
                return {"default": "auto", "boards": {}}
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError:
                return {"default": "auto", "boards": {}}
        if not isinstance(parsed, dict):
            return {"default": "auto", "boards": {}}
        default_mode = str(parsed.get("default") or "auto").strip()
        if default_mode not in YAMIBO_RENDER_MODES:
            default_mode = "auto"
        boards_in = parsed.get("boards")
        boards: dict[str, str] = {}
        if isinstance(boards_in, dict):
            for key, mode in boards_in.items():
                k = str(key).strip()
                m = str(mode).strip()
                if k.isdigit() and m in YAMIBO_RENDER_MODES:
                    boards[k] = m
        return {"default": default_mode, "boards": boards}

    def yamibo_render_mode(self, *, fid: str = "", forum_name: str = "") -> str:
        """Resolve render mode for a Yamibo thread strictly by numeric board fid."""
        del forum_name
        cfg = self.yamibo_board_config()
        boards: dict[str, str] = cfg["boards"]
        clean_fid = (fid or "").strip()
        if clean_fid.isdigit() and clean_fid in boards:
            return boards[clean_fid]
        return str(cfg["default"])

    def is_session_allowed(
        self,
        *,
        is_group: bool,
        group_id: str,
        user_id: str,
    ) -> bool:
        """Evaluate global, group/private, and blacklist/whitelist filters."""
        if not self.enabled:
            return False
        if is_group:
            if not self.enable_group:
                return False
            entries = self.group_filter_list
            if self.group_filter_mode == "whitelist":
                return group_id in entries
            return group_id not in entries
        if not self.enable_private:
            return False
        entries = self.private_filter_list
        if self.private_filter_mode == "whitelist":
            return user_id in entries
        return user_id not in entries


class _PlatformConfigView:
    """Thin proxy over ``PluginConfig`` applying one platform's display overrides."""

    def __init__(self, base: PluginConfig, platform_id: str) -> None:
        self._base = base
        self._display = base.effective_display(platform_id)

    def __getattr__(self, name: str) -> Any:
        if name in self._display:
            return self._display[name]
        return getattr(self._base, name)
