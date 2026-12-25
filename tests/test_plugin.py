"""Focused unit tests for astrbot_plugin_info_parser core and parsers."""

from __future__ import annotations

import json
import re
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, parse_qsl, urlencode, urlparse, urlunparse

import jinja2
import pytest
import yaml

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
PLUGINS_PARENT = PLUGIN_ROOT.parent
if str(PLUGINS_PARENT) not in sys.path:
    sys.path.insert(0, str(PLUGINS_PARENT))

# Ensure AstrBot temp path helper is importable without booting the app.
if "astrbot" not in sys.modules:
    repo_root = PLUGIN_ROOT.parent.parent.parent
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))

from astrbot_plugin_info_parser.core.cache import CooldownTracker, TTLCache
from astrbot_plugin_info_parser.core.config import PluginConfig
from astrbot_plugin_info_parser.core.cookie_manager import (
    CookieManager,
    mask_cookie,
    merge_cookie_strings,
)
from astrbot_plugin_info_parser.core.extractor import (
    extract_candidate_sources,
    normalize_url,
)
from astrbot_plugin_info_parser.core.http_client import is_safe_http_url
from astrbot_plugin_info_parser.core.html_sanitize import sanitize_rich_html
from astrbot_plugin_info_parser.core.models import (
    CommentItem,
    DownloadedMedia,
    ExtractedSource,
    ParsedContent,
    ParseResultBundle,
    SpecItem,
    StatItem,
)
from astrbot_plugin_info_parser.core.renderer import (
    CardRenderer,
    contains_emoji_or_flag,
)
from astrbot_plugin_info_parser.core.sender import send_bundle
from astrbot_plugin_info_parser.parsers import ParseContext, build_default_registry

TESTURL_YAML = Path(__file__).resolve().parent / "testurl.yaml"
SENSITIVE_QUERY_KEYS: frozenset[str] = frozenset(
    {
        "xsec_token",
        "xsec_source",
        "fromuid",
        "uid",
        "token",
        "auth",
        "sig",
        "key",
        "secret",
        "cookie",
        "session",
        "ticket",
    }
)


def _desensitize_url(raw_url: str) -> str:
    """Normalize and redact tracking/sensitive params and user identifiers from a test URL."""
    cleaned = normalize_url(raw_url)
    parsed = urlparse(cleaned)
    host = (parsed.hostname or "").lower()
    path = parsed.path

    # Redact user-specific handles / UIDs / opaque sec_uids while preserving valid URL shapes.
    if host in {"x.com", "www.x.com", "twitter.com", "www.twitter.com"}:
        path = re.sub(r"^/[^/]+(/status/\d+)", r"/demo_user\1", path)
    elif host.endswith("douyin.com"):
        path = re.sub(r"^/user/[^/]+", "/user/demo_sec_uid", path)
    elif host in {"weibo.com", "www.weibo.com"}:
        path = re.sub(r"^/\d+(/[A-Za-z0-9]+)", r"/1000000000\1", path)

    filtered_query = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if k.lower() not in SENSITIVE_QUERY_KEYS
    ]
    return urlunparse(
        (parsed.scheme, parsed.netloc, path, "", urlencode(filtered_query), "")
    )


def _load_test_urls() -> dict[str, str]:
    """Load and desensitize all platform test URLs from ``tests/testurl.yaml``."""
    raw = yaml.safe_load(TESTURL_YAML.read_text(encoding="utf-8")) or {}
    out: dict[str, str] = {}

    def _walk(obj: object, prefix: str = "") -> None:
        if isinstance(obj, dict):
            for k, v in obj.items():
                key = f"{prefix}.{k}" if prefix else str(k)
                _walk(v, key)
        elif isinstance(obj, list):
            for idx, item in enumerate(obj, start=1):
                if isinstance(item, str) and item.strip():
                    sanitized = _desensitize_url(item)
                    if prefix and prefix not in out:
                        out[prefix] = sanitized
                    out[f"{prefix}.{idx}"] = sanitized
        elif isinstance(obj, str) and obj.strip():
            out[prefix] = _desensitize_url(obj)

    _walk(raw)
    return out


TEST_URLS: dict[str, str] = _load_test_urls()


def _url(key: str) -> str:
    return TEST_URLS[key]


class _FakePlugin:
    def __init__(self, kv: dict | None = None) -> None:
        self._kv = dict(kv or {})
        self.html_render = AsyncMock(side_effect=RuntimeError("t2i unavailable"))

    async def get_kv_data(self, key: str, default=None):
        return self._kv.get(key, default)

    async def put_kv_data(self, key: str, value) -> None:
        self._kv[key] = value


class _FakeResp:
    def __init__(self, payload: dict | None = None, text: str = "", status_code: int = 200):
        self._payload = payload
        self.text = text
        self.status_code = status_code
        self.url = "https://example.com"
        self.cookies = {}
        self.headers = {}

    def json(self):
        return self._payload

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


def test_extract_xml_and_json_from_raw_message() -> None:
    """XML segments dropped by AstrBot must still be extracted from raw_message."""
    bili_video = _url("bilibili.video")
    bili_dynamic = _url("bilibili.dynamic")
    xml_data = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<msg serviceID="1" url="{bili_video}?spm_id_from=333">'
        '<item><title>测试视频</title><summary>简介</summary>'
        '<picture cover="https://cdn.example.com/cover.jpg"/></item></msg>'
    )
    event = SimpleNamespace(
        message_str="",
        message_obj=SimpleNamespace(
            message=[],
            raw_message={"message": [{"type": "xml", "data": {"data": xml_data}}]},
        ),
    )
    sources = extract_candidate_sources(event)
    assert len(sources) == 1
    assert sources[0].source_type == "xml"
    assert sources[0].normalized_url == bili_video
    assert sources[0].hint_title == "测试视频"

    miniapp = json.dumps(
        {
            "meta": {
                "detail_1": {
                    "title": "B站小程序",
                    "desc": "分享动态",
                    "qqdocurl": f"{bili_dynamic}?share_source=copy_web",
                    "preview": "//cdn.example.com/a.jpg",
                }
            }
        }
    )
    event_json = SimpleNamespace(
        message_str="",
        message_obj=SimpleNamespace(
            message=[],
            raw_message={"message": [{"type": "json", "data": {"data": miniapp}}]},
        ),
    )
    js_sources = extract_candidate_sources(event_json)
    assert len(js_sources) == 1
    assert js_sources[0].source_type == "json"
    assert js_sources[0].normalized_url == bili_dynamic
    assert js_sources[0].hint_cover == "https://cdn.example.com/a.jpg"


def test_normalize_url_preserves_platform_identity_and_strips_trackers() -> None:
    """Tracking params are stripped while WeChat identity params and YouTube t stay."""
    bili_video = _url("bilibili.video")
    x_image = _url("X.image")
    wechat_host = urlparse(_url("wechat")).netloc
    yt_url = _url("youtube")

    assert (
        normalize_url(f"{bili_video}?p=2&spm_id_from=333&vd_source=xyz")
        == f"{bili_video}?p=2"
    )
    assert normalize_url(f"{x_image}?s=20&t=abcdef&utm_source=web") == x_image
    assert (
        normalize_url(
            f"https://{wechat_host}/s?__biz=MzA=&mid=123&idx=1&sn=abc&chksm=drop&scene=21"
        )
        == f"https://{wechat_host}/s?__biz=MzA%3D&mid=123&idx=1&sn=abc"
    )
    assert normalize_url(f"{yt_url}&si=track&t=42s") == f"{yt_url}&t=42s"

    # Desensitizer strips sensitive query params and redacts user-specific path tokens.
    assert "fromuid" not in _desensitize_url(f"{_url('yamibo.page')}&fromuid=999999")
    assert "xsec_token" not in _desensitize_url(
        f"{_url('xiaohongshu.image')}?xsec_token=SECRET_TOKEN&token=abc"
    )
    assert "/user/demo_sec_uid" in _url("douyin")
    assert "/demo_user/status/" in _url("X.image")
    assert "/1000000000/" in _url("weibo.image")


def test_is_safe_http_url_blocks_local_and_non_http() -> None:
    """Guard redirect expansion and downloads against loopback/private targets."""
    assert is_safe_http_url(_url("bilibili.video"))
    assert not is_safe_http_url("file:///etc/passwd")
    assert not is_safe_http_url("http://127.0.0.1:6185/api")
    assert not is_safe_http_url("http://localhost:8080")
    assert not is_safe_http_url("http://192.168.1.10/secret")
    assert not is_safe_http_url("http://169.254.169.254/latest/meta-data/")


def test_registry_and_templates_cover_all_13_platforms() -> None:
    """Every enabled platform matches its testurl.yaml URL and has a valid Jinja2 template."""
    registry = build_default_registry()
    cfg = PluginConfig({})
    samples = {
        "bilibili": _url("bilibili.video"),
        "douyin": _url("douyin"),
        "xiaohongshu": _url("xiaohongshu.image"),
        "zhihu": _url("zhihu.answer"),
        "weibo": _url("weibo.image"),
        "twitter": _url("X.image"),
        "youtube": _url("youtube"),
        "github": _url("github"),
        "wechat": _url("wechat"),
        "xiaoheihe": _url("xiaoheihe"),
        "tieba": _url("tieba"),
        "nga": _url("nga"),
        "yamibo": _url("yamibo.image"),
    }
    templates_dir = PLUGIN_ROOT / "templates"
    env = jinja2.Environment()
    base_css = (templates_dir / "_base.css").read_text(encoding="utf-8")

    for pid, sample_url in samples.items():
        parser = registry.match(sample_url, cfg)
        assert parser is not None and parser.platform_id == pid
        tmpl_path = templates_dir / f"{pid}.html"
        assert tmpl_path.exists()
        rendered = env.from_string(tmpl_path.read_text(encoding="utf-8")).render(
            base_css=base_css,
            platform=pid,
            platform_name=parser.display_name,
            content_type="测试",
            url=sample_url,
            show_basic_info=True,
            show_body_preview=True,
            show_hot_comments=True,
            show_specs=True,
            title="标题示例",
            author_name="作者",
            author_handle="@author",
            author_badge="认证",
            author_avatar="",
            publish_time="2026-01-01",
            cover_image="",
            stats=[{"label": "点赞", "value": "100"}],
            specs=[{"label": "时长", "value": "01:23"}],
            tags=["标签"],
            body="正文内容",
            summary_text="摘要内容",
            comments=[{"author": "路人", "text": "赞", "likes": "10", "avatar": ""}],
            extra={"duration": "01:23", "forum_name": "测试版块"},
        )
        assert "标题示例" in rendered or "正文内容" in rendered

    for key, u in TEST_URLS.items():
        assert registry.match(u, cfg) is not None, f"testurl.yaml entry unmatched: {key}"

    assert registry.match("https://example.org/not-supported", cfg) is None
    zh_art = registry.match(_url("zhihu.page"), cfg)
    assert zh_art is not None and zh_art.platform_id == "zhihu"
    zh_question_only = re.sub(r"/answer/\d+$", "", _url("zhihu.answer"))
    assert registry.match(zh_question_only, cfg) is None


def test_cooldown_and_ttl_cache() -> None:
    """Cooldown blocks repeat hits in the same session, and TTL cache returns copies."""
    sample_url = _url("bilibili.video")
    tracker = CooldownTracker()
    assert tracker.check_and_mark("g:1", sample_url, 60)
    assert not tracker.check_and_mark("g:1", sample_url, 60)
    assert tracker.check_and_mark("g:2", sample_url, 60)
    tracker.clear_key("g:1", sample_url)
    assert tracker.check_and_mark("g:1", sample_url, 60)

    cache: TTLCache[dict] = TTLCache()
    cache.set("k", {"v": 1}, 60)
    got = cache.get("k")
    assert got == {"v": 1}
    got["v"] = 99
    assert cache.get("k") == {"v": 1}


@pytest.mark.asyncio
async def test_cookie_priority_manual_overrides_stored() -> None:
    """Manually configured cookies must take priority over KV/guest cookies."""
    plugin = _FakePlugin(
        kv={
            "stored_cookies_v1": {
                "bilibili": {
                    "cookie": "SESSDATA=from_qr",
                    "source": "qr_login",
                    "updated_at": 9_999_999_999,
                }
            }
        }
    )
    cfg_manual = PluginConfig({"cookies": {"bilibili": "SESSDATA=from_manual"}})
    mgr_manual = CookieManager(
        plugin=plugin, config=cfg_manual, http_client=AsyncMock(), logger=types.SimpleNamespace(warning=lambda *_: None, debug=lambda *_: None, info=lambda *_: None)  # type: ignore[arg-type]
    )
    assert await mgr_manual.get_cookie("bilibili") == "SESSDATA=from_manual"

    cfg_auto = PluginConfig({"cookies": {"bilibili": ""}})
    mgr_auto = CookieManager(
        plugin=plugin, config=cfg_auto, http_client=AsyncMock(), logger=types.SimpleNamespace(warning=lambda *_: None, debug=lambda *_: None, info=lambda *_: None)  # type: ignore[arg-type]
    )
    assert await mgr_auto.get_cookie("bilibili") == "SESSDATA=from_qr"
    assert mask_cookie("SESSDATA=secret; bili_jct=abc") == "已配置字段: SESSDATA, bili_jct"
    assert merge_cookie_strings("a=1; b=2", "b=3; c=4") == "a=1; b=3; c=4"


@pytest.mark.asyncio
async def test_twitter_fxtwitter_and_github_repo_parsers() -> None:
    """Verify representative overseas parsers parse API JSON without real network."""
    tweet_url = _url("X.image")
    handle = urlparse(tweet_url).path.strip("/").split("/")[0]
    http = AsyncMock()
    http.get = AsyncMock(
        return_value=_FakeResp(
            payload={
                "tweet": {
                    "url": tweet_url,
                    "text": "Hello from FxTwitter",
                    "created_at": "Tue Dec 24 00:00:00 +0000 2026",
                    "replies": 2,
                    "retweets": 5,
                    "likes": 12000,
                    "views": 50000,
                    "author": {
                        "name": "Demo",
                        "screen_name": handle,
                        "avatar_url": "https://cdn.example.com/a.jpg",
                    },
                    "media": {
                        "photos": [{"url": "https://cdn.example.com/p1.jpg"}],
                        "videos": [],
                    },
                }
            }
        )
    )
    cfg = PluginConfig({"network": {"enable_overseas_public_api": True}})
    plugin = _FakePlugin()
    cookies = CookieManager(
        plugin=plugin,
        config=cfg,
        http_client=http,
        logger=types.SimpleNamespace(warning=lambda *_: None, debug=lambda *_: None, info=lambda *_: None),  # type: ignore[arg-type]
    )
    ctx = ParseContext(http=http, cookies=cookies, config=cfg)
    registry = build_default_registry()
    tw = registry.match(tweet_url, cfg)
    assert tw is not None
    result = await tw.parse(
        tweet_url,
        ExtractedSource(tweet_url, tweet_url, "text"),
        ctx,
    )
    assert result.author_handle == f"@{handle}"
    assert result.stats[2].value == "1.2万"
    assert len(result.media) == 1


@pytest.mark.asyncio
async def test_sender_direct_vs_forward_without_reply(tmp_path: Path) -> None:
    """Single card sends direct image without Reply; attachments/fallback send forward nodes."""
    card_file = tmp_path / "card.png"
    card_file.write_bytes(b"PNGDATA")
    video_file = tmp_path / "clip.mp4"
    video_file.write_bytes(b"MP4DATA")

    bot = SimpleNamespace(
        send_group_msg=AsyncMock(),
        send_private_msg=AsyncMock(),
        call_action=AsyncMock(),
    )
    event = SimpleNamespace(
        bot=bot,
        message_obj=SimpleNamespace(self_id="10001", raw_message={"self_id": 10001}),
        get_group_id=lambda: "20002",
        get_sender_id=lambda: "30003",
    )
    content = ParsedContent(
        platform="bilibili",
        platform_name="B站",
        content_type="视频",
        url=_url("bilibili.video"),
        title="测试标题",
        stats=[StatItem("播放", "100")],
        specs=[SpecItem("时长", "01:00")],
    )
    cfg = PluginConfig({})
    logger = types.SimpleNamespace(warning=lambda *_: None, debug=lambda *_: None)

    # Direct single card -> send_group_msg with no reply segment.
    await send_bundle(
        event=event,
        bundle=ParseResultBundle(content=content, card_image_path=str(card_file)),
        config=cfg,
        logger=logger,  # type: ignore[arg-type]
    )
    bot.send_group_msg.assert_awaited_once()
    sent_segs = bot.send_group_msg.await_args.kwargs["message"]
    assert all(seg["type"] != "reply" for seg in sent_segs)
    assert sent_segs[0]["type"] == "image"

    # Card + video attachment -> merged forward message with proper video file:// URI.
    await send_bundle(
        event=event,
        bundle=ParseResultBundle(
            content=content,
            card_image_path=str(card_file),
            attachments=[
                DownloadedMedia(kind="video", path=str(video_file), source_url="u", size_bytes=7)
            ],
        ),
        config=cfg,
        logger=logger,  # type: ignore[arg-type]
    )
    bot.call_action.assert_awaited_once()
    args, kwargs = bot.call_action.await_args
    assert args[0] == "send_group_forward_msg"
    assert kwargs["group_id"] == 20002
    nodes = kwargs["messages"]
    assert all(n["data"]["nickname"] == "B站 + 解析助手" for n in nodes)
    assert any(
        seg["type"] == "video" and seg["data"]["file"].startswith("file:///")
        for n in nodes
        for seg in n["data"]["content"]
    )


@pytest.mark.asyncio
async def test_renderer_falls_back_on_html_render_error(tmp_path: Path) -> None:
    """When html_render fails, CardRenderer marks used_fallback=True cleanly."""
    plugin = _FakePlugin()
    cfg = PluginConfig({"display": {"prefer_html_render": True}})
    http = AsyncMock()
    temp = SimpleNamespace(allocate_path=lambda s: tmp_path / f"f{s}")
    renderer = CardRenderer(
        plugin=plugin,
        config=cfg,
        http_client=http,
        temp_manager=temp,  # type: ignore[arg-type]
        logger=types.SimpleNamespace(warning=lambda *_: None, debug=lambda *_: None, info=lambda *_: None),  # type: ignore[arg-type]
    )
    gh_url = _url("github")
    content = ParsedContent(
        platform="github",
        platform_name="GitHub",
        content_type="Repository",
        url=gh_url,
        title=urlparse(gh_url).path.strip("/"),
    )
    bundle = await renderer.render_and_prepare(content)
    assert bundle.used_fallback is True
    assert "t2i unavailable" in bundle.fallback_error


@pytest.mark.asyncio
async def test_false_positive_guards_reject_verify_and_login_pages() -> None:
    """Tieba verification, XHS login redirects, XHH shell, and NGA error JSON must raise."""
    cfg = PluginConfig({})
    registry = build_default_registry()
    plugin = _FakePlugin()
    logger = types.SimpleNamespace(
        warning=lambda *_: None, debug=lambda *_: None, info=lambda *_: None
    )

    # Tieba verification page
    tieba_url = _url("tieba")
    http_tb = AsyncMock()
    http_tb.get = AsyncMock(
        return_value=_FakeResp(text="<html><title>百度安全验证</title></html>")
    )
    cookies_tb = CookieManager(plugin=plugin, config=cfg, http_client=http_tb, logger=logger)  # type: ignore[arg-type]
    tb = registry.match(tieba_url, cfg)
    assert tb is not None
    with pytest.raises(RuntimeError, match="安全验证"):
        await tb.parse(
            tieba_url,
            ExtractedSource(tieba_url, tieba_url, "text"),
            ParseContext(http=http_tb, cookies=cookies_tb, config=cfg),
        )

    # XiaoHongShu login redirect
    xhs_url = _url("xiaohongshu.image")
    xhs_resp = _FakeResp(text="<html><title>小红书 - 你的生活兴趣社区</title></html>")
    xhs_resp.url = f"https://{urlparse(xhs_url).netloc}/login?redirectPath=x"
    http_xhs = AsyncMock()
    http_xhs.get = AsyncMock(return_value=xhs_resp)
    cookies_xhs = CookieManager(plugin=plugin, config=cfg, http_client=http_xhs, logger=logger)  # type: ignore[arg-type]
    xhs = registry.match(xhs_url, cfg)
    assert xhs is not None
    with pytest.raises(RuntimeError, match="登录"):
        await xhs.parse(
            xhs_url,
            ExtractedSource(xhs_url, xhs_url, "text"),
            ParseContext(http=http_xhs, cookies=cookies_xhs, config=cfg),
        )

    # XiaoHeiHe SPA shell
    xhh_url = _url("xiaoheihe")
    http_xhh = AsyncMock()
    http_xhh.get = AsyncMock(
        side_effect=[
            _FakeResp(payload={"status": "failed", "result": {}}),
            _FakeResp(text="<html><title>小黑盒 - 八千万游戏玩家社区</title></html>"),
        ]
    )
    cookies_xhh = CookieManager(plugin=plugin, config=cfg, http_client=http_xhh, logger=logger)  # type: ignore[arg-type]
    xhh = registry.match(xhh_url, cfg)
    assert xhh is not None
    with pytest.raises(RuntimeError, match="小黑盒"):
        await xhh.parse(
            xhh_url,
            ExtractedSource(xhh_url, xhh_url, "text"),
            ParseContext(http=http_xhh, cookies=cookies_xhh, config=cfg),
        )

    # NGA visitor error JSON (both anonymous app_api.php POST and Cookie read.php GET fail)
    nga_url = _url("nga")
    http_nga = AsyncMock()
    http_nga.post = AsyncMock(
        return_value=_FakeResp(payload={"code": 1, "msg": "visitor blocked"})
    )
    http_nga.get = AsyncMock(
        return_value=_FakeResp(payload={"error": ["15:访客不能直接访问"]}, status_code=403)
    )
    cfg_nga = PluginConfig({"cookies": {"nga": "ngaPassportUid=1; ngaPassportCid=bad"}})
    cookies_nga = CookieManager(plugin=plugin, config=cfg_nga, http_client=http_nga, logger=logger)  # type: ignore[arg-type]
    nga = registry.match(nga_url, cfg_nga)
    assert nga is not None
    with pytest.raises(RuntimeError, match="访客不能直接访问"):
        await nga.parse(
            nga_url,
            ExtractedSource(nga_url, nga_url, "text"),
            ParseContext(http=http_nga, cookies=cookies_nga, config=cfg_nga),
        )


def test_sanitize_rich_html_unwraps_zhihu_links_and_drops_scripts() -> None:
    """Unsafe tags and images are removed while structural tags and target links stay."""
    raw = (
        '<script>alert(1)</script><p onclick="bad()">Hi '
        '<a class="anchor" href="#x">#</a>'
        '<a href="https://link.zhihu.com/?target=https%3A//example.com/a">site</a>'
        '<img src="https://evil.example/x.png"/></p>'
        "<ol><li><strong>Item</strong></li></ol>"
    )
    cleaned = sanitize_rich_html(raw)
    assert "<script" not in cleaned
    assert "onclick" not in cleaned
    assert "<img" not in cleaned
    assert 'href="https://example.com/a"' in cleaned
    assert "<ol><li><strong>Item</strong></li></ol>" in cleaned


@pytest.mark.asyncio
async def test_sender_forwards_multiple_cards_with_extra_card_paths(
    tmp_path: Path,
) -> None:
    """GitHub-style primary + README cards must be sent as merged forward nodes."""
    card1 = tmp_path / "repo.png"
    card2 = tmp_path / "readme.png"
    card1.write_bytes(b"PNG1")
    card2.write_bytes(b"PNG2")
    bot = SimpleNamespace(
        send_group_msg=AsyncMock(),
        send_private_msg=AsyncMock(),
        call_action=AsyncMock(),
    )
    event = SimpleNamespace(
        bot=bot,
        message_obj=SimpleNamespace(self_id="10001", raw_message={"self_id": 10001}),
        get_group_id=lambda: "20002",
        get_sender_id=lambda: "30003",
    )
    gh_url = _url("github")
    content = ParsedContent(
        platform="github",
        platform_name="GitHub",
        content_type="Repository",
        url=gh_url,
        title=urlparse(gh_url).path.strip("/"),
    )
    await send_bundle(
        event=event,
        bundle=ParseResultBundle(
            content=content,
            card_image_path=str(card1),
            extra_card_paths=[str(card2)],
        ),
        config=PluginConfig({}),
        logger=types.SimpleNamespace(warning=lambda *_: None, debug=lambda *_: None),  # type: ignore[arg-type]
    )
    bot.send_group_msg.assert_not_awaited()
    bot.call_action.assert_awaited_once()
    args, kwargs = bot.call_action.await_args
    assert args[0] == "send_group_forward_msg"
    image_nodes = [
        n
        for n in kwargs["messages"]
        if any(seg["type"] == "image" for seg in n["data"]["content"])
    ]
    assert len(image_nodes) == 2


def test_contains_emoji_or_flag() -> None:
    """Regional indicator flags and emoji trigger bundled Twemoji font injection."""
    assert contains_emoji_or_flag("y.a.e🇦🇺")
    assert contains_emoji_or_flag("冬天就是爽😋")
    assert not contains_emoji_or_flag("纯中文和 ASCII 123")


def test_xiaoheihe_rich_text_dedup_identity_and_comments() -> None:
    """Borrowed XHH helpers parse JSON blocks, dedup CDN paths, check IDs, and take floor[0]."""
    from astrbot_plugin_info_parser.parsers.xiaoheihe import (
        _extract_bbs_text_and_media,
        _extract_hot_comments,
        _validate_link_identity,
    )

    m_xhh = re.search(r"/link/([A-Za-z0-9]+)", _url("xiaoheihe"))
    assert m_xhh is not None
    xhh_id = m_xhh.group(1)
    link_obj = {
        "linkid": int(xhh_id) if xhh_id.isdigit() else xhh_id,
        "share_url": "https://api.xiaoheihe.cn/v3/bbs/app/api/web/share?link_id=abc123",
        "text": json.dumps(
            [
                {"type": "text", "text": "第一段文字"},
                {
                    "type": "img",
                    "url": "https://imgheybox1.max-c.com/bbs/2026/a.jpg?imageMogr2/thumbnail/850x1450%3E",
                },
                {
                    "type": "img",
                    "url": "https://imgheybox2.max-c.com/bbs/2026/a.jpg?imageMogr2/thumbnail/500x500%3E",
                },
                {
                    "type": "img",
                    "url": "https://imgheybox1.max-c.com/bbs/2026/b.jpg?imageMogr2/thumbnail/850x1450%3E",
                },
            ]
        ),
    }
    body, media, full_html = _extract_bbs_text_and_media(
        link_obj, image_quality="original"
    )
    assert body == "第一段文字"
    assert len(media) == 2
    assert "?" not in media[0].url  # original strips imageMogr2
    assert "<p>第一段文字</p>" in full_html and "<img " in full_html

    _validate_link_identity(link_obj, xhh_id)
    _validate_link_identity(link_obj, "abc123")
    with pytest.raises(RuntimeError, match="ID 校验不一致"):
        _validate_link_identity(link_obj, "999999999")

    raw_comments = [
        {
            "comment": [
                {
                    "commentid": 1,
                    "text": "主评[cube_流口水]",
                    "up": 12,
                    "user": {"username": "甲"},
                },
                {"commentid": 2, "text": "楼中楼回复", "up": 99, "user": {"username": "乙"}},
            ]
        }
    ]
    extracted = _extract_hot_comments(raw_comments, 3)
    assert len(extracted) == 1
    assert extracted[0].text == "主评[流口水]"
    assert extracted[0].author == "甲"


@pytest.mark.asyncio
async def test_zhihu_answer_anonymous_first_and_cookie_isolation() -> None:
    """Zhihu answers hit anonymous api.zhihu.com without Cookie; renderer strips Cookie headers."""
    from astrbot_plugin_info_parser.core.renderer import _strip_sensitive_headers

    assert _strip_sensitive_headers(
        {"User-Agent": "UA", "Cookie": "secret=1", "Authorization": "Bearer x", "Referer": "r"}
    ) == {"User-Agent": "UA", "Referer": "r"}

    zh_url = _url("zhihu.answer")
    m_zh = re.search(r"/question/(\d+)/answer/(\d+)", zh_url)
    assert m_zh is not None
    q_id, a_id = m_zh.group(1), m_zh.group(2)

    http = AsyncMock()
    http.get = AsyncMock(
        return_value=_FakeResp(
            payload={
                "id": a_id,
                "content": "<p>匿名回答正文</p>",
                "voteup_count": 28,
                "comment_count": 4,
                "created_time": 1700000000,
                "author": {"name": "答主"},
                "question": {"id": q_id, "title": "问题标题"},
            }
        )
    )
    cfg = PluginConfig({"cookies": {"zhihu": "z_c0=should_not_be_sent"}})
    plugin = _FakePlugin()
    cookies = CookieManager(
        plugin=plugin,
        config=cfg,
        http_client=http,
        logger=types.SimpleNamespace(warning=lambda *_: None, debug=lambda *_: None, info=lambda *_: None),  # type: ignore[arg-type]
    )
    zh = build_default_registry().match(zh_url, cfg)
    assert zh is not None
    res = await zh.parse(
        zh_url,
        ExtractedSource(zh_url, zh_url, "text"),
        ParseContext(http=http, cookies=cookies, config=cfg),
    )
    assert res.title == "问题标题"
    call_url = http.get.await_args.args[0]
    call_headers = http.get.await_args.kwargs["headers"]
    assert call_url.startswith("https://api.zhihu.com/v4/answers/")
    assert "Cookie" not in call_headers


def test_config_coercion() -> None:
    """Coerce incoming WebUI config values safely against schema types."""
    from astrbot_plugin_info_parser.main import _coerce_config_value

    assert _coerce_config_value({"type": "bool", "default": False}, "true") is True
    assert _coerce_config_value({"type": "int", "default": 60}, "-5") == 0
    assert (
        _coerce_config_value(
            {"type": "string", "options": ["high", "low"], "default": "high"}, "invalid"
        )
        == "high"
    )
    assert _coerce_config_value({"type": "list", "default": []}, "123\n456, 789") == [
        "123",
        "456",
        "789",
    ]


def test_import_browser_cookie_detailed_reports_missing_deps(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Missing optional libs return an actionable diagnostic reason instead of vague text."""
    import builtins

    real_import = builtins.__import__

    def _blocked_import(name, *args, **kwargs):
        if name in {"rookiepy", "browser_cookie3"}:
            raise ImportError(f"mock missing {name}")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _blocked_import)
    mgr = CookieManager(
        plugin=_FakePlugin(),
        config=PluginConfig({}),
        http_client=AsyncMock(),
        logger=types.SimpleNamespace(
            warning=lambda *_: None, debug=lambda *_: None, info=lambda *_: None
        ),  # type: ignore[arg-type]
    )
    cookie, reason = mgr.import_browser_cookie_detailed("xiaoheihe")
    assert cookie == ""
    assert "未安装 rookiepy 或 browser-cookie3" in reason


@pytest.mark.asyncio
async def test_unified_cookie_status_includes_extra_auth_and_settings() -> None:
    """Unified cookie-manager status exposes domestic rows, twitter/github_token, and settings."""
    from astrbot_plugin_info_parser.main import InfoParserPlugin

    raw_cfg = {
        "cookies": {
            "auto_guest_cookie": True,
            "enable_browser_import": False,
            "browser_name": "edge",
            "github_token": "ghp_test_token",
            "twitter": "",
        }
    }
    plugin = InfoParserPlugin.__new__(InfoParserPlugin)
    plugin.raw_config = raw_cfg  # type: ignore[assignment]
    plugin.cfg = PluginConfig(raw_cfg)
    plugin.cookie_manager = CookieManager(
        plugin=_FakePlugin(),
        config=plugin.cfg,
        http_client=AsyncMock(),
        logger=types.SimpleNamespace(
            warning=lambda *_: None, debug=lambda *_: None, info=lambda *_: None
        ),  # type: ignore[arg-type]
    )
    payload = await plugin._build_cookie_status_response()
    assert payload["settings"] == {
        "auto_guest_cookie": True,
        "enable_browser_import": False,
        "browser_name": "edge",
    }
    names = [row["platform"] for row in payload["platforms"]]
    assert "xiaoheihe" in names
    assert "twitter" in names
    assert "github_token" in names
    gh_row = next(r for r in payload["platforms"] if r["platform"] == "github_token")
    assert gh_row["configured"] is True
    assert gh_row["masked"] == "已配置 Token"
    assert all("manual_value" not in r for r in payload["platforms"])


def test_per_platform_display_overrides_and_preview_html() -> None:
    """Per-platform display overrides layer cleanly on global defaults and drive previews."""
    from astrbot_plugin_info_parser.core.models import ALL_PLATFORM_IDS
    from astrbot_plugin_info_parser.core.preview_samples import render_preview_html
    from astrbot_plugin_info_parser.core.renderer import format_fallback_text

    cfg = PluginConfig(
        {
            "display": {
                "show_basic_info": True,
                "show_body_preview": True,
                "show_hot_comments": True,
                "max_comments": 3,
                "include_normalized_url": True,
            },
            "platform_display": json.dumps(
                {
                    "bilibili": {
                        "show_hot_comments": False,
                        "include_normalized_url": False,
                        "max_body_chars": 10,
                    }
                }
            ),
        }
    )
    bili_cfg = cfg.for_platform("bilibili")
    assert bili_cfg.show_hot_comments is False
    assert bili_cfg.include_normalized_url is False
    assert bili_cfg.max_body_chars == 10
    assert bili_cfg.show_basic_info is True

    zh_cfg = cfg.for_platform("zhihu")
    assert zh_cfg.show_hot_comments is True
    assert zh_cfg.include_normalized_url is True

    content = ParsedContent(
        platform="bilibili",
        platform_name="B站",
        content_type="视频",
        url=_url("bilibili.video"),
        title="示例",
        body="一二三四五六七八九十十一十二",
    )
    fallback = format_fallback_text(content, cfg)
    assert "原链接：" not in fallback
    assert "…" in fallback

    html_on = render_preview_html("bilibili", show_hot_comments=True)
    html_off = render_preview_html("bilibili", show_hot_comments=False)
    assert "热门评论" in html_on
    assert "热门评论" not in html_off
    previews_dir = PLUGIN_ROOT / "pages" / "config-editor" / "previews"
    for pid in ALL_PLATFORM_IDS:
        assert (previews_dir / f"{pid}.webp").is_file()


@pytest.mark.asyncio
async def test_long_mixed_detection_html_images_and_yamibo_modes(
    tmp_path: Path,
) -> None:
    """Verify rich HTML image retention, long/mixed detection, Yamibo fid/name routing, and sender modes."""
    from astrbot_plugin_info_parser.core.full_content import is_long_or_mixed_content

    yamibo_img_url = _url("yamibo.image")
    yamibo_page_url = _url("yamibo.page")
    yamibo_origin = f"https://{urlparse(yamibo_img_url).netloc}"
    cleaned = sanitize_rich_html(
        '<p>正文段落<img zoomfile="data/attachment/forum/a.jpg" src="static/image/common/none.gif"/>'
        '<img src="static/image/smiley/default/smile.gif"/></p>',
        allow_images=True,
        base_url=yamibo_img_url,
    )
    assert f'src="{yamibo_origin}/data/attachment/forum/a.jpg"' in cleaned
    assert "smiley" not in cleaned
    assert "none.gif" not in cleaned

    short_post = ParsedContent(
        platform="yamibo",
        platform_name="百合会",
        content_type="主题帖",
        url=yamibo_img_url,
        body="简短内容",
    )
    assert not is_long_or_mixed_content(short_post, 280)

    long_post = ParsedContent(
        platform="yamibo",
        platform_name="百合会",
        content_type="主题帖",
        url=yamibo_page_url,
        body="长" * 600,
    )
    assert is_long_or_mixed_content(long_post, 280)

    mixed_post = ParsedContent(
        platform="yamibo",
        platform_name="百合会",
        content_type="主题帖",
        url=yamibo_img_url,
        body="这是一段图文混排的正文内容，包含足够的文字用于验证触发完整图文渲染模式，确保移动端完整图片渲染逻辑准确无误。",
        full_content_html=cleaned,
    )
    assert is_long_or_mixed_content(mixed_post, 280)

    cfg = PluginConfig(
        {
            "yamibo_board_modes": json.dumps(
                {
                    "default": "brief",
                    "boards": {"5": "full_image", "動漫區": "forward_brief_and_image"},
                }
            )
        }
    )
    assert cfg.yamibo_render_mode(fid="5", forum_name="動漫區") == "full_image"
    assert cfg.yamibo_render_mode(fid="99", forum_name="動漫區") == "brief"
    assert cfg.yamibo_render_mode(fid="99", forum_name="其他") == "brief"
    assert "動漫區" not in cfg.yamibo_board_config()["boards"]

    brief_png = tmp_path / "brief.png"
    full_png = tmp_path / "full.png"
    brief_png.write_bytes(b"BRIEF")
    full_png.write_bytes(b"FULL")
    bot = SimpleNamespace(
        send_group_msg=AsyncMock(),
        send_private_msg=AsyncMock(),
        call_action=AsyncMock(),
    )
    event = SimpleNamespace(
        bot=bot,
        message_obj=SimpleNamespace(self_id="10001", raw_message={"self_id": 10001}),
        get_group_id=lambda: "20002",
        get_sender_id=lambda: "30003",
    )
    logger = types.SimpleNamespace(warning=lambda *_: None, debug=lambda *_: None)

    # Standalone full_image mode -> direct send_group_msg with 1 image, no reply.
    await send_bundle(
        event=event,
        bundle=ParseResultBundle(
            content=mixed_post,
            full_content_image_path=str(full_png),
            send_mode="full_image",
        ),
        config=cfg,
        logger=logger,  # type: ignore[arg-type]
    )
    bot.send_group_msg.assert_awaited_once()
    bot.call_action.assert_not_awaited()

    # forward_brief_and_image mode -> merged forward with 2 image nodes.
    bot.send_group_msg.reset_mock()
    await send_bundle(
        event=event,
        bundle=ParseResultBundle(
            content=mixed_post,
            card_image_path=str(brief_png),
            full_content_image_path=str(full_png),
            send_mode="forward_brief_and_image",
        ),
        config=cfg,
        logger=logger,  # type: ignore[arg-type]
    )
    bot.send_group_msg.assert_not_awaited()
    bot.call_action.assert_awaited_once()
    args, kwargs = bot.call_action.await_args
    assert args[0] == "send_group_forward_msg"
    img_nodes = [
        n
        for n in kwargs["messages"]
        if any(seg["type"] == "image" for seg in n["data"]["content"])
    ]
    assert len(img_nodes) == 2


@pytest.mark.asyncio
async def test_yamibo_url_formats_and_discuz_reply_quote() -> None:
    """Both Yamibo URL formats extract/match cleanly and Discuz reply quotes split properly."""
    from bs4 import BeautifulSoup

    from astrbot_plugin_info_parser.core.renderer import format_fallback_text
    from astrbot_plugin_info_parser.parsers.yamibo import _split_discuz_reply

    url_forum_clean = _url("yamibo.page")
    url_forum = f"{url_forum_clean}&fromuid=123456"
    page_tid = parse_qs(urlparse(url_forum_clean).query)["tid"][0]
    url_thread = f"https://{urlparse(url_forum_clean).netloc}/thread-{page_tid}-1-1.html"
    url_image = _url("yamibo.image")

    # Both URL shapes in message text must be extracted and normalized (dropping fromuid).
    ev = SimpleNamespace(
        message_str="",
        message_obj=SimpleNamespace(
            message=[],
            raw_message={
                "message": [
                    {
                        "type": "text",
                        "data": {"text": f"{url_forum} {url_thread} {url_image}"},
                    }
                ]
            },
        ),
    )
    sources = extract_candidate_sources(ev)
    assert [s.normalized_url for s in sources] == [
        url_forum_clean,
        url_thread,
        url_image,
    ]

    cfg = PluginConfig({})
    registry = build_default_registry()
    for src in sources:
        parser = registry.match(src.normalized_url, cfg)
        assert parser is not None and parser.platform_id == "yamibo"

    # Discuz reply quote extraction (Simplified + Traditional + multi-line plain reply).
    quote_html = (
        '<td class="t_f">'
        '<div class="quote"><blockquote>'
        '<font color="#999999">坛友甲 发表于 2026-12-13 20:56</font><br/>'
        '<font color="#999999">游老师画的眼睛太美丽<br/>第二行引用</font>'
        "</blockquote></div><br/>"
        "是的是的！这个译名实在是太美丽了！</td>"
    )
    q_author, q_text, reply = _split_discuz_reply(
        BeautifulSoup(quote_html, "lxml").select_one(".t_f")
    )
    assert q_author == "回复 坛友甲 · 2026-12-13 20:56"
    assert q_text == "游老师画的眼睛太美丽 第二行引用"
    assert reply == "是的是的！这个译名实在是太美丽了！"

    trad_html = (
        '<td class="t_f"><blockquote>甲 發表於 2026-12-14 09:00<br/>原话</blockquote>好的</td>'
    )
    ta, tt, tr = _split_discuz_reply(
        BeautifulSoup(trad_html, "lxml").select_one(".t_f")
    )
    assert ta == "回复 甲 · 2026-12-14 09:00"
    assert tt == "原话"
    assert tr == "好的"

    inline_html = (
        '<td class="t_f">第一行<br/>第二行<strike>（删除线）</strike>尾巴</td>'
    )
    _, _, inline_reply = _split_discuz_reply(
        BeautifulSoup(inline_html, "lxml").select_one(".t_f")
    )
    assert inline_reply == "第一行\n第二行（删除线）尾巴"

    # Parse both request formats to canonical thread URLs with quoted reply metadata.
    fake_html = (
        '<html><body><div id="pt"><div class="z">'
        '<a href="forum.php">首頁</a><a href="forum-5-1.html">動漫區</a><a>主题</a>'
        '</div></div><span id="thread_subject">测试帖</span>'
        '<div id="postlist"><div class="hm">查看: 10 回复: 1</div>'
        '<div id="post_1"><div class="authi"><a class="xw1">楼主</a><em>发表于 2026-12-13 10:00</em></div>'
        '<div class="t_f">正文内容</div></div>'
        f'<div id="post_2"><div class="authi"><a class="xw1">回复者</a><em>发表于 2026-12-13 21:00</em></div>'
        f"{quote_html}</div></div></body></html>"
    )
    http = AsyncMock()
    http.get = AsyncMock(return_value=_FakeResp(text=fake_html))
    cookies = CookieManager(
        plugin=_FakePlugin(),
        config=cfg,
        http_client=http,
        logger=types.SimpleNamespace(
            warning=lambda *_: None, debug=lambda *_: None, info=lambda *_: None
        ),  # type: ignore[arg-type]
    )
    ctx = ParseContext(http=http, cookies=cookies, config=cfg)
    for raw_url, expected_canonical in (
        (url_forum, url_thread),
        (url_thread, url_thread),
        (url_image, url_image),
    ):
        parser = registry.match(raw_url, cfg)
        assert parser is not None
        parsed = await parser.parse(
            normalize_url(raw_url),
            ExtractedSource(raw_url, normalize_url(raw_url), "text"),
            ctx,
        )
        assert parsed.url == expected_canonical
        assert len(parsed.comments) == 1
        c = parsed.comments[0]
        assert c.quote_author == "回复 坛友甲 · 2026-12-13 20:56"
        assert c.quote_text == "游老师画的眼睛太美丽 第二行引用"
        assert c.text == "是的是的！这个译名实在是太美丽了！"

        fallback = format_fallback_text(parsed, cfg)
        assert "> 回复 坛友甲 · 2026-12-13 20:56：游老师画的眼睛太美丽 第二行引用" in fallback
        assert "是的是的！这个译名实在是太美丽了！" in fallback

    # Verify yamibo.html renders quote box cleanly.
    tmpl_dir = PLUGIN_ROOT / "templates"
    env = jinja2.Environment()
    rendered_html = env.from_string(
        (tmpl_dir / "yamibo.html").read_text(encoding="utf-8")
    ).render(
        base_css=(tmpl_dir / "_base.css").read_text(encoding="utf-8"),
        platform="yamibo",
        platform_name="百合会",
        content_type="主题帖",
        url=url_thread,
        show_basic_info=True,
        show_body_preview=True,
        show_hot_comments=True,
        show_specs=True,
        title="测试帖",
        author_name="楼主",
        author_avatar="",
        publish_time="2026-12-13 10:00",
        cover_image="",
        stats=[],
        specs=[],
        body="正文内容",
        summary_text="",
        comments=[
            {
                "author": "回复者",
                "likes": "2楼",
                "avatar": "",
                "quote_author": "回复 坛友甲 · 2026-12-13 20:56",
                "quote_text": "游老师画的眼睛太美丽 第二行引用",
                "text": "是的是的！这个译名实在是太美丽了！",
            }
        ],
        extra={"forum_name": "動漫區"},
    )
    assert "comment-quote" in rendered_html
    assert "回复 坛友甲 · 2026-12-13 20:56" in rendered_html


@pytest.mark.asyncio
async def test_audit_fixes_async_dns_clear_cookie_zhihu_fallback_and_clean_html(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify async DNS check, clean_html_text inline tags, zhihu fallback, and twitter clear."""
    import asyncio

    from astrbot_plugin_info_parser.core.http_client import _resolves_to_non_public_ip
    from astrbot_plugin_info_parser.parsers.base import clean_html_text
    from astrbot_plugin_info_parser.parsers.zhihu import ZhihuParser

    # 1. Async DNS check uses event loop getaddrinfo and detects loopback/private IPs.
    called_async = False

    async def _fake_getaddrinfo(host, port, **kwargs):
        nonlocal called_async
        called_async = True
        ip = "127.0.0.1" if host == "rebind.example" else "93.184.216.34"
        return [(2, 1, 6, "", (ip, 0))]

    loop = asyncio.get_running_loop()
    monkeypatch.setattr(loop, "getaddrinfo", _fake_getaddrinfo)
    assert await _resolves_to_non_public_ip("rebind.example") is True
    assert await _resolves_to_non_public_ip("public.example") is False
    assert called_async is True

    # 2. clean_html_text preserves <br> and block breaks without splitting inline tags.
    assert (
        clean_html_text(
            "<p>第一行<br/>第二行<strike>（删除线）</strike><a>链接</a></p><div>第三行</div>"
        )
        == "第一行\n第二行（删除线）链接\n第三行"
    )

    # 3. Zhihu HTML fallback distinguishes zhuanlan vs answer and rejects verification walls.
    zh_art_url = _url("zhihu.page")
    zh_ans_url = _url("zhihu.answer")
    cfg = PluginConfig({})
    zh = ZhihuParser()
    art_resp = _FakeResp(
        text='<html><head><meta property="og:title" content="专栏标题 - 知乎"/>'
        '<meta property="og:description" content="专栏简介"/></head></html>'
    )
    art_resp.url = zh_art_url
    http_art = AsyncMock()
    http_art.get = AsyncMock(return_value=art_resp)
    cookies = CookieManager(
        plugin=_FakePlugin(),
        config=cfg,
        http_client=http_art,
        logger=types.SimpleNamespace(
            warning=lambda *_: None, debug=lambda *_: None, info=lambda *_: None
        ),
    )
    ctx_art = ParseContext(http=http_art, cookies=cookies, config=cfg)
    art_res = await zh._parse_html_fallback(zh_art_url, {}, ctx_art)
    assert art_res.content_type == "专栏文章"
    assert art_res.title == "专栏标题"

    wall_resp = _FakeResp(text="<html><title>安全验证 - 知乎</title></html>")
    wall_resp.url = f"https://{urlparse(zh_ans_url).netloc}/account/unhuman"
    http_wall = AsyncMock()
    http_wall.get = AsyncMock(return_value=wall_resp)
    ctx_wall = ParseContext(http=http_wall, cookies=cookies, config=cfg)
    with pytest.raises(RuntimeError, match="安全验证"):
        await zh._parse_html_fallback(zh_ans_url, {}, ctx_wall)

    # 4. _api_clear_cookie clears twitter/github_token instead of invoking browser import.
    from quart import Quart

    from astrbot_plugin_info_parser.main import InfoParserPlugin

    app = Quart(__name__)
    raw_cfg: dict = {
        "cookies": {"twitter": "auth_token=secret", "github_token": "ghp_secret"}
    }
    plugin = InfoParserPlugin.__new__(InfoParserPlugin)
    plugin.raw_config = raw_cfg  # type: ignore[assignment]
    plugin.cfg = PluginConfig(raw_cfg)
    plugin.cookie_manager = AsyncMock()

    async with app.test_request_context("/clear", method="POST", json={"platform": "twitter"}):
        resp = await plugin._api_clear_cookie()
        data = await resp.get_json()
        assert data["ok"] is True
        assert raw_cfg["cookies"]["twitter"] == ""
        plugin.cookie_manager.import_browser_cookie_detailed.assert_not_called()

    async with app.test_request_context("/clear", method="POST", json={"platform": "github_token"}):
        resp = await plugin._api_clear_cookie()
        data = await resp.get_json()
        assert data["ok"] is True
        assert raw_cfg["cookies"]["github_token"] == ""


@pytest.mark.asyncio
async def test_bundled_source_han_sans_font_css_and_order(tmp_path: Path) -> None:
    """Bundled Source Han Sans subsets cleanly, precedes sans-serif, and keeps Twemoji last."""
    import base64
    import io

    from fontTools.ttLib import TTFont

    from astrbot_plugin_info_parser.core.renderer import (
        CJK_FONT_FAMILY,
        CJK_FONT_PATH,
        build_bundled_cjk_font_css,
    )

    assert CJK_FONT_PATH.is_file(), f"Missing bundled font: {CJK_FONT_PATH}"

    base_css = (PLUGIN_ROOT / "templates" / "_base.css").read_text(encoding="utf-8")
    m_ff = re.search(r"font-family:\s*([^;]+);", base_css)
    assert m_ff is not None
    families = [f.strip().strip('"') for f in m_ff.group(1).split(",")]
    assert families[0] == CJK_FONT_FAMILY
    assert families.index("sans-serif") < families.index("TwemojiBundled")

    css = build_bundled_cjk_font_css("白蛇相簿2 #雷蛇 BV1tuSgzDEoX ジェドディス 00:53")
    assert f'font-family: "{CJK_FONT_FAMILY}"' in css
    assert "font-weight: 100 900;" in css
    m_uri = re.search(r"data:font/(woff2|ttf);base64,([A-Za-z0-9+/=]+)", css)
    assert m_uri is not None
    raw_subset = base64.b64decode(m_uri.group(2))
    assert len(raw_subset) < 250_000  # compact per-card subset, never full 17 MB font

    subset_font = TTFont(io.BytesIO(raw_subset))
    try:
        cmap = subset_font.getBestCmap()
        for ch in ("0", "9", "#", "*", "白", "蛇", "簿", "ジ", "ェ", "×"):
            assert ord(ch) in cmap, f"Missing glyph in subset: {ch!r}"
        assert "fvar" in subset_font
    finally:
        subset_font.close()

    # Verify CardRenderer injects SourceHanSansBundled always and TwemojiBundled only with emoji.
    cfg = PluginConfig({})
    renderer = CardRenderer(
        plugin=_FakePlugin(),
        config=cfg,
        http_client=AsyncMock(),
        temp_manager=SimpleNamespace(allocate_path=lambda s: tmp_path / f"f{s}"),  # type: ignore[arg-type]
        logger=types.SimpleNamespace(
            warning=lambda *_: None, debug=lambda *_: None, info=lambda *_: None
        ),  # type: ignore[arg-type]
    )
    plain_content = ParsedContent(
        platform="bilibili",
        platform_name="B站",
        content_type="视频",
        url="https://www.bilibili.com/video/BV1tuSgzDEoX",
        title="白色相簿2",
        author_name="Razer雷蛇",
        tags=["雷蛇", "白色相簿2"],
    )
    plain_data = await renderer._build_template_data(plain_content)
    assert f'font-family: "{CJK_FONT_FAMILY}"' in plain_data["base_css"]
    assert 'font-family: "TwemojiBundled"' not in plain_data["base_css"]

    emoji_content = ParsedContent(
        platform="bilibili",
        platform_name="B站",
        content_type="视频",
        url="https://www.bilibili.com/video/BV1tuSgzDEoX",
        title="❄️白蛇相簿🎄",
        author_name="Razer雷蛇",
        comments=[
            CommentItem(
                author="ジェドディス",
                text="https://b23.tv/BV1LCUhBNE2Q",
                likes="👍 2",
            )
        ],
    )
    emoji_data = await renderer._build_template_data(emoji_content)
    assert f'font-family: "{CJK_FONT_FAMILY}"' in emoji_data["base_css"]
    assert 'font-family: "TwemojiBundled"' in emoji_data["base_css"]


