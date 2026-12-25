"""Synthetic card preview rendering using each platform's real Jinja2 template."""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

import jinja2

from .models import PLATFORM_BRAND_COLORS, PLATFORM_DISPLAY_NAMES

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"


def _svg_data_uri(svg: str) -> str:
    encoded = base64.b64encode(svg.encode("utf-8")).decode("ascii")
    return f"data:image/svg+xml;base64,{encoded}"


def _make_cover_uri(bg_start: str, bg_end: str, title: str, badge: str) -> str:
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="640" height="360" viewBox="0 0 640 360">'
        f'<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">'
        f'<stop offset="0%" stop-color="{bg_start}"/>'
        f'<stop offset="100%" stop-color="{bg_end}"/>'
        "</linearGradient></defs>"
        '<rect width="640" height="360" fill="url(#g)"/>'
        '<circle cx="540" cy="70" r="90" fill="rgba(255,255,255,0.12)"/>'
        '<circle cx="110" cy="290" r="120" fill="rgba(255,255,255,0.08)"/>'
        f'<rect x="34" y="34" rx="12" width="128" height="32" fill="rgba(0,0,0,0.32)"/>'
        f'<text x="98" y="55" font-size="15" font-family="sans-serif" font-weight="700" '
        f'fill="#ffffff" text-anchor="middle">{badge}</text>'
        f'<text x="36" y="290" font-size="30" font-family="sans-serif" font-weight="700" '
        f'fill="#ffffff">{title}</text>'
        '<text x="36" y="324" font-size="16" font-family="sans-serif" fill="rgba(255,255,255,0.82)">'
        "示例封面预览 · 切换开关查看实际排版</text>"
        "</svg>"
    )
    return _svg_data_uri(svg)


def _make_avatar_uri(color: str, letter: str) -> str:
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="96" height="96">'
        f'<rect width="96" height="96" rx="48" fill="{color}"/>'
        f'<text x="48" y="60" font-size="40" font-family="sans-serif" font-weight="700" '
        f'fill="#fff" text-anchor="middle">{letter}</text></svg>'
    )
    return _svg_data_uri(svg)


def _build_sample_context(platform: str) -> dict[str, Any]:
    brand = PLATFORM_BRAND_COLORS.get(platform, "#334155")
    pname = PLATFORM_DISPLAY_NAMES.get(platform, platform)
    samples: dict[str, dict[str, Any]] = {
        "bilibili": {
            "content_type": "视频",
            "title": "【示例】五分钟看懂链接解析卡片效果",
            "author_name": "示例UP主",
            "author_handle": "UID 123456",
            "author_badge": "科技区",
            "publish_time": "2026-12-25 10:30",
            "url": "https://www.bilibili.com/video/BV1xx411c7mD",
            "body": "这是正文简介预览示例，可通过「正文预览」与字数上限独立控制显示效果。",
            "stats": [
                {"label": "播放", "value": "12.4万"},
                {"label": "点赞", "value": "8920"},
                {"label": "评论", "value": "436"},
            ],
            "specs": [
                {"label": "分区", "value": "科技"},
                {"label": "时长", "value": "05:12"},
            ],
            "tags": ["教程", "解析", "示例"],
            "comments": [
                {
                    "author": "观众A",
                    "text": "排版很清晰，一眼看懂。",
                    "likes": "👍 320",
                },
                {
                    "author": "观众B",
                    "text": "支持分平台开关非常实用！",
                    "likes": "👍 156",
                },
            ],
            "extra": {"duration": "05:12"},
            "cover_pair": ("#fb7299", "#f97316", "B站视频示例"),
        },
        "douyin": {
            "content_type": "短视频",
            "title": "冬日热饮打卡日常分享",
            "author_name": "示例创作者",
            "author_handle": "@demo_dy",
            "publish_time": "2026-12-25 09:10",
            "url": "https://www.douyin.com/video/7123456789",
            "body": "一杯热饮配冬日阳光，记录美好生活片刻。",
            "stats": [
                {"label": "点赞", "value": "3.2万"},
                {"label": "评论", "value": "1280"},
                {"label": "收藏", "value": "4100"},
            ],
            "specs": [{"label": "时长", "value": "00:48"}],
            "tags": ["日常", "冬日"],
            "comments": [],
            "extra": {"duration": "00:48"},
            "cover_pair": ("#161823", "#ec4899", "抖音视频示例"),
        },
        "xiaohongshu": {
            "content_type": "图文笔记",
            "title": "高效桌面收纳指南 · 简洁又治愈",
            "author_name": "示例博主",
            "publish_time": "2026-12-24 20:15",
            "url": "https://www.xiaohongshu.com/explore/65a1b2c3d4e5",
            "body": "整理好工作台之后效率提升明显，附三张实拍与布置清单。",
            "stats": [
                {"label": "点赞", "value": "5420"},
                {"label": "收藏", "value": "3190"},
                {"label": "评论", "value": "214"},
            ],
            "specs": [
                {"label": "IP属地", "value": "上海"},
                {"label": "媒体", "value": "3 项"},
            ],
            "tags": ["桌面改造", "收纳"],
            "comments": [],
            "cover_pair": ("#ff2442", "#fb7185", "小红书笔记示例"),
        },
        "zhihu": {
            "content_type": "回答",
            "title": "有哪些值得长期使用的效率工具？",
            "author_name": "示例答主",
            "author_badge": "工具爱好者",
            "publish_time": "2026-12-22 18:32",
            "url": "https://www.zhihu.com/question/1000/answer/2000",
            "body": "1. 保持信息输入精简；2. 优先使用结构化卡片呈现要点；3. 按平台定制展示模块，减少干扰。",
            "stats": [
                {"label": "赞同", "value": "1240"},
                {"label": "评论", "value": "86"},
            ],
            "specs": [{"label": "回答ID", "value": "2000"}],
            "tags": [],
            "comments": [],
            "cover_pair": None,
        },
        "weibo": {
            "content_type": "微博",
            "title": "",
            "author_name": "示例微博号",
            "author_badge": "认证创作者",
            "publish_time": "2026-12-25 08:40",
            "url": "https://m.weibo.cn/detail/4900000001",
            "body": "今日份好消息分享，欢迎在评论区聊聊你的想法！#日常分享#",
            "stats": [
                {"label": "转发", "value": "218"},
                {"label": "评论", "value": "164"},
                {"label": "点赞", "value": "1920"},
            ],
            "specs": [{"label": "IP属地", "value": "北京"}],
            "tags": ["日常分享"],
            "comments": [
                {
                    "author": "热心网友",
                    "text": "这个卡片布局很舒服！",
                    "likes": "👍 88",
                },
            ],
            "cover_pair": ("#e6162d", "#f59e0b", "微博配图示例"),
        },
        "twitter": {
            "content_type": "推文",
            "title": "",
            "author_name": "Demo Account",
            "author_handle": "@demo_user",
            "publish_time": "2026-12-25 09:00",
            "url": "https://x.com/demo_user/status/1234567890",
            "body": "Dark-mode tweet card preview with media grid, stats, and optional link footer.",
            "stats": [
                {"label": "回复", "value": "24"},
                {"label": "转推", "value": "182"},
                {"label": "点赞", "value": "3420"},
                {"label": "浏览", "value": "6.8万"},
            ],
            "specs": [
                {"label": "语言", "value": "en"},
                {"label": "媒体", "value": "2 项"},
            ],
            "tags": [],
            "comments": [],
            "cover_pair": ("#1d4ed8", "#0f172a", "X / Twitter 示例"),
            "dark_grid": True,
        },
        "youtube": {
            "content_type": "Video",
            "title": "Sample Official Trailer Preview (HD)",
            "author_name": "Sample Channel",
            "publish_time": "2026-12-20",
            "url": "https://www.youtube.com/watch?v=example123",
            "body": "Video metadata card preview including thumbnail, channel name, and description.",
            "stats": [
                {"label": "观看", "value": "18.5万"},
                {"label": "时长", "value": "02:35"},
            ],
            "specs": [{"label": "时长", "value": "02:35"}],
            "tags": ["Trailer", "Demo"],
            "comments": [],
            "extra": {"duration": "02:35"},
            "cover_pair": ("#dc2626", "#7f1d1d", "YouTube 视频示例"),
        },
        "github": {
            "content_type": "Repository",
            "title": "example/awesome-parser",
            "author_name": "example",
            "publish_time": "2026-12-24",
            "url": "https://github.com/example/awesome-parser",
            "body": "Lightweight social link parser plugin with platform-native dark cards and README preview.",
            "stats": [
                {"label": "Stars", "value": "1.2k"},
                {"label": "Forks", "value": "148"},
                {"label": "Issues", "value": "9"},
            ],
            "specs": [
                {"label": "语言", "value": "Python"},
                {"label": "协议", "value": "MIT"},
            ],
            "tags": ["astrbot", "plugin"],
            "comments": [],
            "cover_pair": None,
        },
        "wechat": {
            "content_type": "文章",
            "title": "公众号长文排版卡片预览示例",
            "author_name": "示例公众号",
            "publish_time": "2026-12-23",
            "url": "https://mp.weixin.qq.com/s/example",
            "body": "这是微信公众号文章的正文摘要预览，保留清晰段落与封面图，方便快速阅读重点。",
            "stats": [],
            "specs": [{"label": "来源", "value": "微信公众号"}],
            "tags": [],
            "comments": [],
            "cover_pair": ("#07c160", "#059669", "公众号文章示例"),
        },
        "xiaoheihe": {
            "content_type": "帖子",
            "title": "劝大家层数不要叠太高（示例）",
            "author_name": "示例玩家",
            "author_badge": "Lv.19",
            "publish_time": "2026-12-08 20:50 · 山东",
            "url": "https://www.xiaoheihe.cn/app/bbs/link/198880446",
            "body": "正文在上方，多图网格居中展示，热门评论仅保留主楼回复。",
            "stats": [
                {"label": "获赞", "value": "11"},
                {"label": "收藏", "value": "3"},
                {"label": "评论", "value": "34"},
            ],
            "specs": [
                {"label": "帖子ID", "value": "198880446"},
                {"label": "图片", "value": "2 张"},
            ],
            "tags": ["刀塔2", "dota2"],
            "comments": [
                {
                    "author": "盒友A",
                    "text": "0.2秒的领域展开[流口水]",
                    "likes": "👍 15",
                    "time_text": "2026-12-08 23:00 · 河北",
                },
            ],
            "cover_pair": ("#1f2937", "#374151", "小黑盒帖子示例"),
        },
        "tieba": {
            "content_type": "帖子",
            "title": "【示例】贴吧主题帖预览效果",
            "author_name": "示例吧友",
            "publish_time": "2026-12-24 14:20",
            "url": "https://tieba.baidu.com/p/123456789",
            "body": "通过免登录移动端接口提取主帖正文、配图与热门楼层回复。",
            "stats": [{"label": "回复", "value": "42"}],
            "specs": [{"label": "贴吧", "value": "示例吧"}],
            "tags": [],
            "comments": [
                {"author": "二楼吧友", "text": "前排支持！", "likes": "2楼"},
            ],
            "cover_pair": ("#3385ff", "#1d4ed8", "贴吧帖子示例"),
        },
        "nga": {
            "content_type": "主题帖",
            "title": "[示例] NGA 论坛免登录主题预览",
            "author_name": "示例水友",
            "author_handle": "UID 100001",
            "publish_time": "2026-12-24 15:02",
            "url": "https://bbs.nga.cn/read.php?tid=123456",
            "body": "通过免登录客户端接口读取主楼内容、附件图片与热门楼层回复。",
            "stats": [
                {"label": "回复", "value": "16"},
                {"label": "赞同", "value": "13"},
            ],
            "specs": [
                {"label": "版块", "value": "DOTA2"},
                {"label": "TID", "value": "123456"},
            ],
            "tags": [],
            "comments": [
                {
                    "author": "UID:200002",
                    "text": "回复 示例水友：非常实用的经验分享！",
                    "likes": "1楼",
                },
            ],
            "extra": {"forum_name": "DOTA2"},
            "cover_pair": None,
        },
        "yamibo": {
            "content_type": "主题帖",
            "title": "【示例】百合会论坛帖子卡片预览",
            "author_name": "示例会员",
            "publish_time": "2026-12-23 21:00",
            "url": "https://bbs.yamibo.com/thread-100001-1-1.html",
            "body": "公开版块无需登录，自动提取标题、楼层正文、配图与热评。",
            "stats": [
                {"label": "回复", "value": "28"},
                {"label": "查看", "value": "940"},
            ],
            "specs": [{"label": "TID", "value": "100001"}],
            "tags": [],
            "comments": [
                {"author": "坛友A", "text": "期待后续更新~", "likes": "2楼"},
            ],
            "cover_pair": ("#d96b8a", "#9d174d", "百合会帖子示例"),
        },
    }
    data = dict(samples.get(platform) or samples["bilibili"])
    cover_pair = data.pop("cover_pair", None)
    dark_grid = data.pop("dark_grid", False)
    cover_uri = (
        _make_cover_uri(cover_pair[0], cover_pair[1], cover_pair[2], pname)
        if cover_pair
        else ""
    )
    media_grid = (
        [
            {"src": cover_uri, "is_video": False},
            {
                "src": _make_cover_uri("#0f172a", "#334155", "配图 2", "Media"),
                "is_video": True,
            },
        ]
        if dark_grid and cover_uri
        else []
    )
    avatar_uri = _make_avatar_uri(brand, pname[:1])
    return {
        "brand_color": brand,
        "platform": platform,
        "platform_name": pname,
        "author_avatar": avatar_uri,
        "cover_image": cover_uri,
        "media_grid": media_grid,
        "body_html": "",
        "summary_text": "",
        "extra": {},
        **data,
    }


def render_preview_html(
    platform: str,
    *,
    show_basic_info: bool = True,
    show_body_preview: bool = True,
    show_hot_comments: bool = True,
    show_specs: bool = True,
    max_body_chars: int = 280,
    max_comments: int = 3,
) -> str:
    """Render a self-contained HTML preview using the platform's real template."""
    tmpl_path = TEMPLATES_DIR / f"{platform}.html"
    if not tmpl_path.is_file():
        tmpl_path = TEMPLATES_DIR / "bilibili.html"
    base_css_path = TEMPLATES_DIR / "_base.css"
    base_css = (
        base_css_path.read_text(encoding="utf-8") if base_css_path.is_file() else ""
    )
    ctx = _build_sample_context(platform)

    body = str(ctx.get("body") or "")
    if max_body_chars >= 0 and len(body) > max_body_chars:
        body = body[:max_body_chars].rstrip() + ("…" if max_body_chars > 0 else "")
    comments = list(ctx.get("comments") or [])
    if max_comments >= 0:
        comments = comments[:max_comments]

    ctx.update(
        {
            "base_css": base_css,
            "show_basic_info": bool(show_basic_info),
            "show_body_preview": bool(show_body_preview),
            "show_hot_comments": bool(show_hot_comments),
            "show_specs": bool(show_specs),
            "body": body if show_body_preview else "",
            "tags": list(ctx.get("tags") or []) if show_specs else [],
            "comments": comments if show_hot_comments else [],
        }
    )
    env = jinja2.Environment(autoescape=True)
    # _base.css is trusted internal stylesheet; escape dynamic content via autoescape.
    tmpl_text = tmpl_path.read_text(encoding="utf-8").replace(
        "{{ base_css }}", "{{ base_css | safe }}"
    )
    return env.from_string(tmpl_text).render(**ctx)
