"""AstrBot plugin entry point for social/video link and card parsing on aiocqhttp."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from quart import jsonify, request

from astrbot.api import AstrBotConfig
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star

from .core.cache import CooldownTracker, TempMediaManager, TTLCache
from .core.config import (
    DISPLAY_BOOL_FIELDS,
    DISPLAY_INT_FIELDS,
    YAMIBO_RENDER_MODES,
    PluginConfig,
)
from .core.cookie_manager import CookieManager
from .core.extractor import (
    extract_candidate_sources,
    is_short_link,
    normalize_url,
)
from .core.http_client import HttpClient
from .core.llm_summary import maybe_generate_summary
from .core.models import (
    ALL_PLATFORM_IDS,
    COMMENT_SUPPORTED_PLATFORMS,
    DOMESTIC_COOKIE_PLATFORMS,
    GUEST_COOKIE_PLATFORMS,
    PLATFORM_BRAND_COLORS,
    PLATFORM_DISPLAY_NAMES,
    ExtractedSource,
    ParsedContent,
)
from .core.preview_samples import render_preview_html
from .core.qr_login import BilibiliQrLoginService
from .core.renderer import CardRenderer
from .core.sender import send_bundle, send_debug_error
from .parsers import ParseContext, build_default_registry

PLUGIN_NAME = "astrbot_plugin_info_parser"
SCHEMA_PATH = Path(__file__).resolve().parent / "_conf_schema.json"
PROXY_SHORT_HOSTS: frozenset[str] = frozenset({"t.co", "youtu.be"})


def _load_conf_schema() -> dict[str, Any]:
    if not SCHEMA_PATH.is_file():
        return {}
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


def _coerce_config_value(field_schema: dict[str, Any], raw_val: Any) -> Any:
    ftype = str(field_schema.get("type") or "string")
    default = field_schema.get("default")
    if ftype == "bool":
        if isinstance(raw_val, bool):
            return raw_val
        if isinstance(raw_val, str):
            return raw_val.strip().lower() in {"1", "true", "yes", "on"}
        return bool(raw_val)
    if ftype == "int":
        try:
            num = int(raw_val)
        except (TypeError, ValueError):
            num = int(default) if isinstance(default, (int, float)) else 0
        return max(0, num)
    if ftype == "list":
        if isinstance(raw_val, list):
            return [str(x).strip() for x in raw_val if str(x).strip()]
        if isinstance(raw_val, str):
            return [
                item.strip()
                for line in raw_val.splitlines()
                for item in line.split(",")
                if item.strip()
            ]
        return list(default) if isinstance(default, list) else []
    text = str(raw_val if raw_val is not None else "")
    options = field_schema.get("options")
    if isinstance(options, list) and options and text not in options:
        return default if default in options else options[0]
    return text


class InfoParserPlugin(Star):
    """Automatically parses social/video links, miniapps, and JSON/XML cards."""

    def __init__(self, context: Context, config: AstrBotConfig) -> None:
        super().__init__(context)
        self.raw_config = config
        self.cfg = PluginConfig(config)
        self.temp_manager = TempMediaManager()
        self.http_client = HttpClient(self.cfg, self.temp_manager)
        self.cookie_manager = CookieManager(
            plugin=self,
            config=self.cfg,
            http_client=self.http_client,
            logger=self.logger,
        )
        self.qr_login = BilibiliQrLoginService(
            http_client=self.http_client,
            cookie_manager=self.cookie_manager,
            logger=self.logger,
        )
        self.renderer = CardRenderer(
            plugin=self,
            config=self.cfg,
            http_client=self.http_client,
            temp_manager=self.temp_manager,
            logger=self.logger,
        )
        self.registry = build_default_registry()
        self.cooldown = CooldownTracker()
        self.cache: TTLCache[ParsedContent] = TTLCache(max_entries=256)
        self._cleanup_task: asyncio.Task[None] | None = None
        self._delayed_deletes: set[asyncio.Task[None]] = set()
        self._register_web_apis()

    def _register_web_apis(self) -> None:
        self.context.register_web_api(
            f"/{PLUGIN_NAME}/cookies/status",
            self._api_cookie_status,
            ["GET"],
            "Get masked cookie status for supported domestic platforms",
        )
        self.context.register_web_api(
            f"/{PLUGIN_NAME}/cookies/refresh_guest",
            self._api_refresh_guest,
            ["POST"],
            "Refresh anonymous visitor cookie for a domestic platform",
        )
        self.context.register_web_api(
            f"/{PLUGIN_NAME}/cookies/import_browser",
            self._api_import_browser,
            ["POST"],
            "Attempt opt-in local browser cookie import for a platform",
        )
        self.context.register_web_api(
            f"/{PLUGIN_NAME}/cookies/clear",
            self._api_clear_cookie,
            ["POST"],
            "Clear stored auto/QR cookie for a platform",
        )
        self.context.register_web_api(
            f"/{PLUGIN_NAME}/cookies/save_manual",
            self._api_save_cookie_config,
            ["POST"],
            "Save manual Cookie/Token or global cookie settings into plugin config",
        )
        self.context.register_web_api(
            f"/{PLUGIN_NAME}/cookies/bilibili/qr/start",
            self._api_bili_qr_start,
            ["POST"],
            "Generate a Bilibili Web passport login QR code",
        )
        self.context.register_web_api(
            f"/{PLUGIN_NAME}/cookies/bilibili/qr/poll",
            self._api_bili_qr_poll,
            ["GET"],
            "Poll Bilibili QR login session status",
        )
        self.context.register_web_api(
            f"/{PLUGIN_NAME}/config/schema_and_values",
            self._api_config_get,
            ["GET"],
            "Fetch plugin configuration schema and current values",
        )
        self.context.register_web_api(
            f"/{PLUGIN_NAME}/config/save",
            self._api_config_save,
            ["POST"],
            "Validate and persist plugin configuration changes",
        )
        self.context.register_web_api(
            f"/{PLUGIN_NAME}/platforms/preview_html",
            self._api_platform_preview_html,
            ["GET"],
            "Render a sandboxed sample card HTML preview for a platform",
        )

    async def initialize(self) -> None:
        """Load persisted cookies, purge stale temp files, and start periodic cleanup."""
        await self.cookie_manager.load()
        self.temp_manager.cleanup_expired(self.cfg.temp_cleanup_seconds)
        self._cleanup_task = asyncio.create_task(self._periodic_cleanup_loop())

    async def terminate(self) -> None:
        """Cancel background cleanup tasks and close HTTP pools."""
        if self._cleanup_task is not None:
            self._cleanup_task.cancel()
            try:
                await self._cleanup_task
            except asyncio.CancelledError:
                pass
            self._cleanup_task = None
        for task in list(self._delayed_deletes):
            task.cancel()
        self._delayed_deletes.clear()
        await self.http_client.close()

    async def _periodic_cleanup_loop(self) -> None:
        interval = 600
        while True:
            await asyncio.sleep(interval)
            try:
                removed = self.temp_manager.cleanup_expired(
                    self.cfg.temp_cleanup_seconds
                )
                if removed:
                    self.logger.debug("Cleaned %d expired temp media files.", removed)
            except Exception as exc:
                self.logger.debug("Periodic temp cleanup error: %s", exc)

    def _dlog(self, msg: str, *args: object) -> None:
        if self.cfg.debug_log:
            self.logger.info("[InfoParser DEBUG] " + msg, *args)

    def _schedule_delayed_delete(
        self, paths: list[str], delay_seconds: float = 120.0
    ) -> None:
        if not paths:
            return

        async def _worker() -> None:
            try:
                await asyncio.sleep(delay_seconds)
                self.temp_manager.remove_files(paths)
            except asyncio.CancelledError:
                return

        task = asyncio.create_task(_worker())
        self._delayed_deletes.add(task)
        task.add_done_callback(self._delayed_deletes.discard)

    async def _match_first_supported(
        self, sources: list[ExtractedSource]
    ) -> tuple[object, str, ExtractedSource] | None:
        for src in sources:
            candidate_url = src.raw_url
            if is_short_link(candidate_url):
                host = (urlparse(candidate_url).hostname or "").lower()
                candidate_url = await self.http_client.resolve_redirects(
                    candidate_url,
                    use_proxy=host in PROXY_SHORT_HOSTS,
                )
            canonical = normalize_url(candidate_url)
            parser = self.registry.match(canonical, self.cfg)
            if parser is not None:
                return parser, canonical, src
        return None

    @filter.platform_adapter_type(filter.PlatformAdapterType.AIOCQHTTP)
    @filter.event_message_type(filter.EventMessageType.ALL)
    async def on_aiocqhttp_message(self, event: AstrMessageEvent) -> None:
        """Auto-detect and parse the first supported link/card in an aiocqhttp message."""
        if event.get_platform_name() != "aiocqhttp":
            return

        msg_obj = getattr(event, "message_obj", None)
        sender_id = str(event.get_sender_id() or "")
        self_id = str(getattr(msg_obj, "self_id", "") or "")
        if self_id and sender_id == self_id:
            return

        group_id_raw = str(event.get_group_id() or "")
        is_group = bool(group_id_raw and group_id_raw != "None")
        if not self.cfg.is_session_allowed(
            is_group=is_group,
            group_id=group_id_raw if is_group else "",
            user_id=sender_id,
        ):
            return

        sources = extract_candidate_sources(event)
        if not sources:
            self._dlog(
                "No candidate URL found: is_group=%s session=%s msg_len=%d",
                is_group,
                group_id_raw if is_group else sender_id,
                len(str(getattr(event, "message_str", "") or "")),
            )
            return

        self._dlog(
            "Extracted %d candidate(s): first_type=%s first_url=%s",
            len(sources),
            sources[0].source_type,
            sources[0].raw_url[:160],
        )

        matched = await self._match_first_supported(sources)
        if matched is None:
            self._dlog(
                "No supported parser matched candidate(s): %s",
                [s.normalized_url[:120] for s in sources[:3]],
            )
            return
        parser, canonical_url, source = matched

        session_key = f"g:{group_id_raw}" if is_group else f"u:{sender_id}"
        if not self.cooldown.check_and_mark(
            session_key, canonical_url, self.cfg.cooldown_seconds
        ):
            self._dlog(
                "Skipped %s due to cooldown in session %s", canonical_url, session_key
            )
            return

        temp_image_paths: list[str] = []
        temp_video_paths: list[str] = []
        started = time.monotonic()
        try:
            content = self.cache.get(canonical_url)
            cache_hit = content is not None
            if content is None:
                parse_ctx = ParseContext(
                    http=self.http_client,
                    cookies=self.cookie_manager,
                    config=self.cfg.for_platform(parser.platform_id),  # type: ignore[attr-defined]
                )
                content = await parser.parse(canonical_url, source, parse_ctx)  # type: ignore[attr-defined]
                self.cache.set(canonical_url, content, self.cfg.cache_ttl_seconds)

            self._dlog(
                "Parsed ok: platform=%s cache_hit=%s elapsed=%.2fs title=%r media=%d comments=%d stats=%d",
                content.platform,
                cache_hit,
                time.monotonic() - started,
                (content.title or content.body)[:60],
                len(content.media),
                len(content.comments),
                len(content.stats),
            )

            await maybe_generate_summary(
                context=self.context,
                config=self.cfg,
                content=content,
                logger=self.logger,
            )

            bundle = await self.renderer.render_and_prepare(
                content, umo=event.unified_msg_origin
            )
            if bundle.full_content_image_path:
                temp_image_paths.append(bundle.full_content_image_path)
            for att in bundle.attachments:
                if att.kind == "video":
                    temp_video_paths.append(att.path)
                else:
                    temp_image_paths.append(att.path)

            await send_bundle(
                event=event,
                bundle=bundle,
                config=self.cfg,
                logger=self.logger,
            )
            self._dlog(
                "Finished pipeline: platform=%s total_elapsed=%.2fs fallback=%s attachments=%d",
                content.platform,
                time.monotonic() - started,
                bundle.used_fallback,
                len(bundle.attachments),
            )
        except Exception as exc:
            self.cooldown.clear_key(session_key, canonical_url)
            self.logger.warning("Failed to parse %s: %s", canonical_url, exc)
            if self.cfg.debug_log:
                self.logger.exception(
                    "[InfoParser DEBUG] Traceback for %s", canonical_url
                )
            if self.cfg.debug_reply_error:
                await send_debug_error(event, str(exc), self.logger)
        finally:
            if self.cfg.cleanup_after_send:
                # Base64-encoded images are already serialized into the request payload.
                self.temp_manager.remove_files(temp_image_paths)
                # Delay video removal briefly in case the local OneBot client reads asynchronously.
                self._schedule_delayed_delete(temp_video_paths, delay_seconds=120.0)

    # WebUI Cookie Manager APIs
    def _build_cookie_settings_payload(self) -> dict[str, Any]:
        return {
            "auto_guest_cookie": self.cfg.auto_guest_cookie,
            "enable_browser_import": self.cfg.enable_browser_import,
            "browser_name": self.cfg.browser_name,
        }

    def _build_extra_auth_rows(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for field_key, platform_label in (
            ("twitter", "twitter"),
            ("github_token", "github_token"),
        ):
            val = (
                self.cfg.github_token
                if field_key == "github_token"
                else self.cfg.manual_cookie("twitter")
            )
            masked = ""
            if val:
                masked = (
                    "已配置 Token"
                    if field_key == "github_token"
                    else f"已配置字段（长度 {len(val)}）"
                )
            rows.append(
                {
                    "platform": platform_label,
                    "source": "manual" if val else "none",
                    "configured": bool(val),
                    "masked": masked,
                    "manual_configured": bool(val),
                    "updated_at": None,
                    "supports_guest": False,
                    "supports_qr": False,
                    "supports_browser": field_key == "twitter",
                }
            )
        return rows

    async def _build_cookie_status_response(self) -> dict[str, Any]:
        rows = await self.cookie_manager.get_status_summary()
        for row in rows:
            manual_val = self.cfg.manual_cookie(row["platform"])
            row["manual_configured"] = bool(manual_val)
            row["supports_browser"] = True
        rows.extend(self._build_extra_auth_rows())
        return {
            "ok": True,
            "platforms": rows,
            "settings": self._build_cookie_settings_payload(),
        }

    async def _api_cookie_status(self):
        return jsonify(await self._build_cookie_status_response())

    async def _api_save_cookie_config(self):
        body = await request.get_json(silent=True) or {}
        schema = _load_conf_schema()
        cookie_items = (schema.get("cookies") or {}).get("items") or {}
        target = self.raw_config.get("cookies")
        if not isinstance(target, dict):
            target = {}
            self.raw_config["cookies"] = target

        updated: list[str] = []
        if "platform" in body and "value" in body:
            plat = str(body.get("platform") or "").strip()
            if plat not in cookie_items or plat in {
                "auto_guest_cookie",
                "enable_browser_import",
                "browser_name",
            }:
                return jsonify({"ok": False, "message": "不支持的鉴权字段"}), 400
            target[plat] = _coerce_config_value(cookie_items[plat], body.get("value"))
            updated.append(plat)
            action = "已保存" if str(target[plat]).strip() else "已清空"
            msg = f"{plat} 手动凭证{action}并立即生效"
        elif isinstance(body.get("settings"), dict):
            for key in ("auto_guest_cookie", "enable_browser_import", "browser_name"):
                if key in body["settings"] and key in cookie_items:
                    target[key] = _coerce_config_value(
                        cookie_items[key], body["settings"][key]
                    )
                    updated.append(key)
            msg = "Cookie 全局策略已保存并生效"
        else:
            return jsonify({"ok": False, "message": "缺少有效参数"}), 400

        if updated:
            save_fn = getattr(self.raw_config, "save_config", None)
            if callable(save_fn):
                save_fn()
        payload = await self._build_cookie_status_response()
        payload["message"] = msg
        return jsonify(payload)

    async def _api_refresh_guest(self):
        body = await request.get_json(silent=True) or {}
        platform = str(body.get("platform") or "").strip().lower()
        if platform not in GUEST_COOKIE_PLATFORMS:
            return jsonify(
                {"ok": False, "message": "该平台不支持访客 Cookie 自动获取"}
            ), 400
        cookie = await self.cookie_manager.refresh_guest_cookie(platform)
        if cookie:
            return jsonify({"ok": True, "message": f"{platform} 访客凭证已刷新"})
        return jsonify(
            {"ok": False, "message": f"{platform} 访客凭证获取失败，请检查网络"}
        )

    async def _api_import_browser(self):
        body = await request.get_json(silent=True) or {}
        platform = str(body.get("platform") or "").strip().lower()
        if platform == "twitter":
            cookie, reason = self.cookie_manager.import_browser_cookie_detailed(
                "twitter"
            )
            if not cookie:
                return jsonify(
                    {
                        "ok": False,
                        "message": reason or "导入失败：未找到 Twitter/X Cookie",
                    }
                )
            target = self.raw_config.get("cookies")
            if not isinstance(target, dict):
                target = {}
                self.raw_config["cookies"] = target
            target["twitter"] = cookie
            save_fn = getattr(self.raw_config, "save_config", None)
            if callable(save_fn):
                save_fn()
            return jsonify({"ok": True, "message": "twitter 浏览器 Cookie 导入成功"})
        if platform not in DOMESTIC_COOKIE_PLATFORMS:
            return jsonify({"ok": False, "message": "不支持的平台"}), 400
        cookie, reason = self.cookie_manager.import_browser_cookie_detailed(platform)
        if not cookie:
            return jsonify(
                {
                    "ok": False,
                    "message": reason
                    or "导入失败：可能未安装 rookiepy/browser-cookie3 或浏览器加密限制，请改用手动粘贴或扫码登录",
                }
            )
        await self.cookie_manager.set_stored_cookie(platform, cookie, "browser")
        return jsonify({"ok": True, "message": f"{platform} 浏览器 Cookie 导入成功"})

    async def _api_clear_cookie(self):
        body = await request.get_json(silent=True) or {}
        platform = str(body.get("platform") or "").strip().lower()
        if platform in {"twitter", "github_token"}:
            target = self.raw_config.get("cookies")
            if isinstance(target, dict) and target.get(platform):
                target[platform] = ""
                save_fn = getattr(self.raw_config, "save_config", None)
                if callable(save_fn):
                    save_fn()
            return jsonify({"ok": True, "message": f"已清除 {platform} 手动凭证"})
        if platform not in DOMESTIC_COOKIE_PLATFORMS:
            return jsonify({"ok": False, "message": "不支持的平台"}), 400
        await self.cookie_manager.clear_stored_cookie(platform)
        return jsonify(
            {"ok": True, "message": f"已清除 {platform} 保存的自动/扫码 Cookie"}
        )

    async def _api_bili_qr_start(self):
        try:
            session = await self.qr_login.start_session()
            return jsonify({"ok": True, **session})
        except Exception as exc:
            self.logger.warning("Bilibili QR start failed: %s", exc)
            return jsonify({"ok": False, "message": f"二维码生成失败: {exc}"})

    async def _api_bili_qr_poll(self):
        qrcode_key = str(request.args.get("qrcode_key") or "").strip()
        result = await self.qr_login.poll_session(qrcode_key)
        return jsonify(result)

    # WebUI Config Editor APIs
    def _build_config_snapshot(self, schema: dict[str, Any]) -> dict[str, Any]:
        values: dict[str, dict[str, Any]] = {}
        for section_key, section_meta in schema.items():
            items = section_meta.get("items") or {}
            cur_section = self.raw_config.get(section_key)
            if not isinstance(cur_section, dict):
                cur_section = {}
            values[section_key] = {
                field_key: cur_section.get(field_key, field_meta.get("default"))
                for field_key, field_meta in items.items()
            }
        return values

    def _list_provider_ids(self) -> list[str]:
        getter = getattr(self.context, "get_all_providers", None)
        if not callable(getter):
            return []
        try:
            providers = getter() or []
            ids: list[str] = []
            for p in providers:
                meta_fn = getattr(p, "meta", None)
                pid = ""
                if callable(meta_fn):
                    meta = meta_fn()
                    pid = str(getattr(meta, "id", "") or "")
                elif isinstance(p, dict):
                    pid = str(p.get("id") or "")
                if pid and pid not in ids:
                    ids.append(pid)
            return ids
        except Exception:
            return []

    def _build_platform_cards_payload(self) -> list[dict[str, Any]]:
        overrides = self.cfg.platform_overrides()
        cards: list[dict[str, Any]] = []
        for pid in ALL_PLATFORM_IDS:
            cards.append(
                {
                    "id": pid,
                    "name": PLATFORM_DISPLAY_NAMES.get(pid, pid),
                    "brand_color": PLATFORM_BRAND_COLORS.get(pid, "#334155"),
                    "enabled": self.cfg.is_platform_enabled(pid),
                    "supports_comments": pid in COMMENT_SUPPORTED_PLATFORMS,
                    "overrides": overrides.get(pid, {}),
                    "effective": self.cfg.effective_display(pid),
                }
            )
        return cards

    async def _api_config_get(self):
        schema = _load_conf_schema()
        return jsonify(
            {
                "ok": True,
                "schema": schema,
                "values": self._build_config_snapshot(schema),
                "platform_overrides": self.cfg.platform_overrides(),
                "yamibo_board_modes": self.cfg.yamibo_board_config(),
                "platform_cards": self._build_platform_cards_payload(),
                "providers": self._list_provider_ids(),
            }
        )

    async def _api_config_save(self):
        body = await request.get_json(silent=True) or {}
        incoming = body.get("values")
        if not isinstance(incoming, dict):
            return jsonify({"ok": False, "message": "无效的配置数据格式"}), 400
        schema = _load_conf_schema()
        updated_fields = 0
        for section_key, section_meta in schema.items():
            if section_key in {"platform_display", "yamibo_board_modes"}:
                continue
            sec_in = incoming.get(section_key)
            if not isinstance(sec_in, dict):
                continue
            items = section_meta.get("items") or {}
            target_sec = self.raw_config.get(section_key)
            if not isinstance(target_sec, dict):
                target_sec = {}
                self.raw_config[section_key] = target_sec
            for field_key, field_meta in items.items():
                if field_key in sec_in:
                    target_sec[field_key] = _coerce_config_value(
                        field_meta, sec_in[field_key]
                    )
                    updated_fields += 1

        if isinstance(body.get("platform_overrides"), dict):
            cleaned_overrides: dict[str, dict[str, Any]] = {}
            for pid, entry in body["platform_overrides"].items():
                if pid not in ALL_PLATFORM_IDS or not isinstance(entry, dict):
                    continue
                cleaned_entry: dict[str, Any] = {}
                for k in DISPLAY_BOOL_FIELDS:
                    if k in entry:
                        cleaned_entry[k] = bool(entry[k])
                for k in DISPLAY_INT_FIELDS:
                    if k in entry:
                        try:
                            cleaned_entry[k] = max(0, int(entry[k]))
                        except (TypeError, ValueError):
                            continue
                if cleaned_entry:
                    cleaned_overrides[pid] = cleaned_entry
            self.raw_config["platform_display"] = json.dumps(
                cleaned_overrides, ensure_ascii=False
            )
            updated_fields += 1

        if isinstance(body.get("yamibo_board_modes"), dict):
            ym_in = body["yamibo_board_modes"]
            default_mode = str(ym_in.get("default") or "auto").strip()
            if default_mode not in YAMIBO_RENDER_MODES:
                default_mode = "auto"
            boards_clean: dict[str, str] = {}
            if isinstance(ym_in.get("boards"), dict):
                for key, mode in ym_in["boards"].items():
                    k = str(key).strip()
                    m = str(mode).strip()
                    if k.isdigit() and m in YAMIBO_RENDER_MODES:
                        boards_clean[k] = m
            self.raw_config["yamibo_board_modes"] = json.dumps(
                {"default": default_mode, "boards": boards_clean}, ensure_ascii=False
            )
            updated_fields += 1

        save_fn = getattr(self.raw_config, "save_config", None)
        if callable(save_fn):
            save_fn()
        return jsonify(
            {
                "ok": True,
                "message": f"配置已保存并立即生效（更新 {updated_fields} 项）",
                "values": self._build_config_snapshot(schema),
                "platform_overrides": self.cfg.platform_overrides(),
                "yamibo_board_modes": self.cfg.yamibo_board_config(),
                "platform_cards": self._build_platform_cards_payload(),
            }
        )

    async def _api_platform_preview_html(self):
        pid = str(request.args.get("platform") or "").strip().lower()
        if pid not in ALL_PLATFORM_IDS:
            return jsonify({"ok": False, "message": "不支持的平台"}), 400

        def _qbool(name: str, default: bool) -> bool:
            raw = request.args.get(name)
            if raw is None:
                return default
            return raw.strip().lower() in {"1", "true", "yes", "on"}

        def _qint(name: str, default: int) -> int:
            raw = request.args.get(name)
            try:
                return max(0, int(raw)) if raw is not None else default
            except ValueError:
                return default

        eff = self.cfg.effective_display(pid)
        html = render_preview_html(
            pid,
            show_basic_info=_qbool("show_basic_info", eff["show_basic_info"]),
            show_body_preview=_qbool("show_body_preview", eff["show_body_preview"]),
            show_hot_comments=_qbool("show_hot_comments", eff["show_hot_comments"]),
            show_specs=_qbool("show_specs", eff["show_specs"]),
            max_body_chars=_qint("max_body_chars", eff["max_body_chars"]),
            max_comments=_qint("max_comments", eff["max_comments"]),
        )
        return jsonify({"ok": True, "platform": pid, "html": html})
