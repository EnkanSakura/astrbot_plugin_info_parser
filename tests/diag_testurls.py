"""Diagnostic dry-run of astrbot_plugin_info_parser against tests/testurl.yaml."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import yaml

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
REPO_ROOT = PLUGIN_ROOT.parent.parent.parent
TEST_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(PLUGIN_ROOT.parent))

from astrbot.api import logger  # noqa: E402

from astrbot_plugin_info_parser.core.cache import TempMediaManager  # noqa: E402
from astrbot_plugin_info_parser.core.config import PluginConfig  # noqa: E402
from astrbot_plugin_info_parser.core.cookie_manager import CookieManager  # noqa: E402
from astrbot_plugin_info_parser.core.extractor import normalize_url  # noqa: E402
from astrbot_plugin_info_parser.core.http_client import HttpClient  # noqa: E402
from astrbot_plugin_info_parser.core.models import ExtractedSource  # noqa: E402
from astrbot_plugin_info_parser.parsers import (  # noqa: E402
    ParseContext,
    build_default_registry,
)


class _MemPlugin:
    def __init__(self) -> None:
        self.kv: dict[str, Any] = {}

    async def get_kv_data(self, key: str, default: Any = None) -> Any:
        return self.kv.get(key, default)

    async def put_kv_data(self, key: str, value: Any) -> None:
        self.kv[key] = value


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
    urls = _flatten(
        yaml.safe_load(
            (PLUGIN_ROOT / "tests" / "testurl.yaml").read_text(encoding="utf-8")
        )
    )
    cfg = PluginConfig(
        {
            "cookies": {"auto_guest_cookie": True},
            "network": {"enable_overseas_public_api": True, "timeout_seconds": 15},
        }
    )
    temp = TempMediaManager("diag_info_parser")
    http = HttpClient(cfg, temp)
    plugin = _MemPlugin()
    cookies = CookieManager(plugin=plugin, config=cfg, http_client=http, logger=logger)
    registry = build_default_registry()
    ctx = ParseContext(http=http, cookies=cookies, config=cfg)

    results = []
    try:
        for label, raw_url in urls:
            norm = normalize_url(raw_url)
            parser = registry.match(norm, cfg)
            if parser is None:
                results.append({"label": label, "url": raw_url, "status": "UNMATCHED"})
                continue
            try:
                src = ExtractedSource(
                    raw_url=raw_url, normalized_url=norm, source_type="text"
                )
                parsed = await parser.parse(norm, src, ctx)
                results.append(
                    {
                        "label": label,
                        "platform": parsed.platform,
                        "status": "OK",
                        "content_type": parsed.content_type,
                        "title": parsed.title[:80],
                        "author": parsed.author_name,
                        "body_len": len(parsed.body),
                        "body_preview": parsed.body[:80],
                        "has_cover": bool(parsed.cover_url),
                        "cover_url": parsed.cover_url[:100],
                        "stats": [(s.label, s.value) for s in parsed.stats],
                        "specs": [(s.label, s.value) for s in parsed.specs],
                        "comments": len(parsed.comments),
                        "media_images": sum(
                            1 for m in parsed.media if m.kind == "image"
                        ),
                        "media_videos": sum(
                            1 for m in parsed.media if m.kind == "video"
                        ),
                        "video_durations": [
                            m.duration_seconds
                            for m in parsed.media
                            if m.kind == "video"
                        ],
                    }
                )
            except Exception as exc:
                results.append(
                    {
                        "label": label,
                        "platform": parser.platform_id,
                        "url": raw_url,
                        "status": "ERROR",
                        "error": f"{type(exc).__name__}: {exc}",
                    }
                )
    finally:
        await http.close()

    out_path = TEST_DIR / "diag_results.json"
    out_path.write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    for r in results:
        print(
            r["label"],
            r["status"],
            r.get("title") or r.get("error") or "",
            f"img={r.get('media_images', 0)} vid={r.get('media_videos', 0)} cmt={r.get('comments', 0)} body={r.get('body_len', 0)}",
        )


asyncio.run(main())
