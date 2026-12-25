"""Run all tests/testurl.yaml links through parsers and render cards via local T2I service."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import httpx
import yaml

TEST_DIR = Path(__file__).resolve().parent
PLUGIN_ROOT = TEST_DIR.parent
REPO_ROOT = PLUGIN_ROOT.parent.parent.parent
OUT_DIR = TEST_DIR / "rendered_cards"
COOKIES_FILE = TEST_DIR / "captured_cookies.json"
T2I_ENDPOINT = "http://127.0.0.1:8999/text2img/generate"

sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(PLUGIN_ROOT.parent))

from astrbot.api import logger  # noqa: E402

from astrbot_plugin_info_parser.core.cache import TempMediaManager  # noqa: E402
from astrbot_plugin_info_parser.core.config import PluginConfig  # noqa: E402
from astrbot_plugin_info_parser.core.cookie_manager import CookieManager  # noqa: E402
from astrbot_plugin_info_parser.core.extractor import normalize_url  # noqa: E402
from astrbot_plugin_info_parser.core.http_client import HttpClient  # noqa: E402
from astrbot_plugin_info_parser.core.models import ExtractedSource  # noqa: E402
from astrbot_plugin_info_parser.core.renderer import CardRenderer  # noqa: E402
from astrbot_plugin_info_parser.parsers import (  # noqa: E402
    ParseContext,
    build_default_registry,
)


class _LocalT2IPlugin:
    def __init__(self) -> None:
        self.kv: dict[str, Any] = {}
        self.current_label: str = "card"

    async def get_kv_data(self, key: str, default: Any = None) -> Any:
        return self.kv.get(key, default)

    async def put_kv_data(self, key: str, value: Any) -> None:
        self.kv[key] = value

    async def html_render(
        self,
        tmpl: str,
        data: dict[str, Any],
        return_url: bool = False,
        options: dict[str, Any] | None = None,
        umo: str | None = None,
    ) -> str:
        payload = {
            "tmpl": tmpl,
            "tmpldata": data,
            "json": False,
            "options": options or {},
        }
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(T2I_ENDPOINT, json=payload)
            if resp.status_code != 200:
                raise RuntimeError(f"T2I HTTP {resp.status_code}: {resp.text[:300]}")
            base_name = str(
                data.get("_render_label")
                or self.current_label
                or data.get("platform")
                or "card"
            )
            if "完整图文" in tmpl:
                filename = f"{base_name}.full.png"
            elif data.get("_extra_index"):
                filename = f"{base_name}.readme.png"
            else:
                filename = f"{base_name}.png"
            out_path = OUT_DIR / filename
            out_path.write_bytes(resp.content)
            return str(out_path)


def _flatten(obj: Any, prefix: str = "") -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            key = f"{prefix}.{k}" if prefix else str(k)
            out.extend(_flatten(v, key))
    elif isinstance(obj, list):
        for idx, item in enumerate(obj, start=1):
            key = f"{prefix}.{idx}" if prefix else str(idx)
            out.extend(_flatten(item, key))
    elif isinstance(obj, str):
        out.append((prefix, obj.strip()))
    return out


async def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    cookies_cfg: dict[str, Any] = {"auto_guest_cookie": True}
    if COOKIES_FILE.exists():
        loaded = json.loads(COOKIES_FILE.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            for plat, val in loaded.items():
                if isinstance(val, str) and val.strip():
                    cookies_cfg[plat] = val.strip()
        logger.info(
            "Loaded captured cookies for platforms: %s",
            [k for k in cookies_cfg if k != "auto_guest_cookie"],
        )

    args = sys.argv[1:]
    allow_third_party = "--no-third-party" not in args
    only_labels = {a for a in args if not a.startswith("--")}

    # Restore third-party public API support for X/YouTube (pass --no-third-party to disable).
    raw_cfg = {
        "general": {"debug_log": True},
        "display": {"prefer_html_render": True},
        "media": {
            "download_images": False,
            "download_video": False,
            "image_quality": "high",
            "video_quality": "720p",
        },
        "network": {
            "proxy": "",
            "enable_overseas_public_api": allow_third_party,
            "enable_playwright_fallback": True,
            "timeout_seconds": 15,
        },
        "cookies": cookies_cfg,
    }
    cfg = PluginConfig(raw_cfg)
    temp = TempMediaManager("render_test_info_parser")
    http = HttpClient(cfg, temp)
    plugin = _LocalT2IPlugin()
    cookie_mgr = CookieManager(
        plugin=plugin, config=cfg, http_client=http, logger=logger
    )
    renderer = CardRenderer(
        plugin=plugin, config=cfg, http_client=http, temp_manager=temp, logger=logger
    )
    registry = build_default_registry()
    ctx = ParseContext(http=http, cookies=cookie_mgr, config=cfg)

    urls = _flatten(
        yaml.safe_load(
            (PLUGIN_ROOT / "tests" / "testurl.yaml").read_text(encoding="utf-8")
        )
    )
    summary: list[dict[str, Any]] = []

    try:
        for label, raw_url in urls:
            if only_labels and label not in only_labels:
                continue
            norm = normalize_url(raw_url)
            parser = registry.match(norm, cfg)
            if parser is None:
                summary.append({"label": label, "status": "UNMATCHED", "url": raw_url})
                continue
            try:
                src = ExtractedSource(
                    raw_url=raw_url, normalized_url=norm, source_type="text"
                )
                parsed = await parser.parse(norm, src, ctx)
                # Inject filename tag without mutating platform template schema.
                plugin.current_label = label
                orig_build = renderer._build_template_data

                async def _wrapped_build(c, _lbl=label, _orig=orig_build):
                    d = await _orig(c)
                    d["_render_label"] = _lbl
                    return d

                renderer._build_template_data = _wrapped_build  # type: ignore[method-assign]
                try:
                    bundle = await renderer.render_and_prepare(parsed)
                finally:
                    renderer._build_template_data = orig_build  # type: ignore[method-assign]

                rendered_file = bundle.card_image_path or bundle.full_content_image_path
                img_size = (
                    Path(rendered_file).stat().st_size if rendered_file else 0
                )
                summary.append(
                    {
                        "label": label,
                        "platform": parsed.platform,
                        "send_mode": bundle.send_mode,
                        "status": "FALLBACK" if bundle.used_fallback else "RENDERED",
                        "title": parsed.title[:60],
                        "author": parsed.author_name,
                        "body_len": len(parsed.body),
                        "has_cover": bool(parsed.cover_url),
                        "comments": len(parsed.comments),
                        "extra_cards": len(bundle.extra_card_paths),
                        "extra_card_paths": bundle.extra_card_paths,
                        "media_images": sum(
                            1 for m in parsed.media if m.kind == "image"
                        ),
                        "media_videos": sum(
                            1 for m in parsed.media if m.kind == "video"
                        ),
                        "card_path": bundle.card_image_path,
                        "full_content_path": bundle.full_content_image_path,
                        "card_bytes": img_size,
                        "fallback_error": bundle.fallback_error,
                    }
                )
            except Exception as exc:
                summary.append(
                    {
                        "label": label,
                        "platform": parser.platform_id,
                        "status": "ERROR",
                        "error": f"{type(exc).__name__}: {exc}",
                    }
                )
    finally:
        await http.close()

    report_path = TEST_DIR / "render_report.json"
    report_path.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    for row in summary:
        print(
            f"{row['label']:18s} {row['status']:9s} "
            f"bytes={row.get('card_bytes', 0):7d} "
            f"img={row.get('media_images', 0)} vid={row.get('media_videos', 0)} cmt={row.get('comments', 0)} "
            f"{row.get('title') or row.get('error') or row.get('fallback_error') or ''}"
        )


asyncio.run(main())
