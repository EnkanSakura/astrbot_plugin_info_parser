"""Extract and normalize links from aiocqhttp / OneBot v11 messages."""

from __future__ import annotations

import html
import json
import re
import xml.etree.ElementTree as ET
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from .models import ExtractedSource

URL_PATTERN = re.compile(
    r"https?://[^\s<>\"'`\]\)}，。！？、；：（）【】《》“”‘’]+",
    re.IGNORECASE,
)

SHORT_LINK_HOSTS: frozenset[str] = frozenset(
    {
        "b23.tv",
        "bili2233.cn",
        "v.douyin.com",
        "iesdouyin.com",
        "xhslink.com",
        "t.cn",
        "t.co",
        "youtu.be",
        "dwz.cn",
        "url.cn",
        "z.cn",
        "163cn.tv",
    }
)

TRACKING_QUERY_KEYS: frozenset[str] = frozenset(
    {
        "spm_id_from",
        "vd_source",
        "from_source",
        "from_spmid",
        "seid",
        "share_source",
        "share_medium",
        "share_plat",
        "share_session_id",
        "share_tag",
        "share_times",
        "share_from",
        "share_id",
        "unique_k",
        "buvid",
        "is_story_h5",
        "mid",
        "bbid",
        "ts",
        "timestamp",
        "up_id",
        "xsec_source",
        "app_platform",
        "apptime",
        "appuid",
        "author_share",
        "xhsshare",
        "share_sign",
        "share_token",
        "source",
        "fbclid",
        "gclid",
        "si",
        "s",
        "t",
        "feature",
        "ref",
        "ref_src",
        "ref_url",
        "sub_id",
        "wx_header",
        "scene",
        "chksm",
        "mpshare",
        "srcid",
        "sharer_shareinfo",
        "sharer_shareinfo_first",
        "click_id",
        "u_code",
        "did",
        "iid",
        "with_sec_did",
        "region",
        "enter_from",
        "previous_page",
        "is_from_webapp",
        "sender_device",
        "web_id",
        "from",
        "fromuid",
        "msclkid",
    }
)


def strip_trailing_punctuation(url: str) -> str:
    """Trim common trailing punctuation accidentally captured with URLs."""
    return url.rstrip(".,;:!?)\"'}>")


def is_short_link(url: str) -> bool:
    """Return True if ``url`` belongs to a known short-link redirect domain."""
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return False
    return host in SHORT_LINK_HOSTS


def normalize_url(url: str) -> str:
    """Normalize a URL and remove common tracking/share query parameters."""
    cleaned = strip_trailing_punctuation(html.unescape(url.strip()))
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        return cleaned

    host = (parsed.hostname or "").lower()
    query_pairs = parse_qsl(parsed.query, keep_blank_values=False)

    # Preserve important identifiers per platform (e.g. YouTube ``t``? Drop tracking ``t`` on X,
    # keep WeChat article identity keys, keep Bilibili ``p`` page param, keep XHS ``xsec_token``).
    kept_pairs: list[tuple[str, str]] = []
    for k, v in query_pairs:
        kl = k.lower()
        if kl.startswith("utm_"):
            continue
        if kl in {"s", "t"} and ("twitter.com" in host or host == "x.com"):
            continue
        if kl == "t" and ("youtube.com" in host or host == "youtu.be"):
            # Keep YouTube timestamp param if desired, drop share token ``si``.
            kept_pairs.append((k, v))
            continue
        if kl in TRACKING_QUERY_KEYS:
            continue
        if host.endswith("mp.weixin.qq.com") and kl not in {
            "__biz",
            "mid",
            "idx",
            "sn",
        }:
            continue
        kept_pairs.append((k, v))

    # For WeChat ``mid`` was in TRACKING_QUERY_KEYS; re-add exact identity params if present.
    if host.endswith("mp.weixin.qq.com") and "/s/" not in parsed.path:
        kept_pairs = [
            (k, v) for k, v in query_pairs if k.lower() in {"__biz", "mid", "idx", "sn"}
        ]

    # Drop fragments except NGA / Zhihu anchors when meaningful.
    fragment = ""
    netloc = parsed.netloc.lower()
    scheme = "https" if parsed.scheme.lower() == "https" else parsed.scheme.lower()
    if host in {
        "www.bilibili.com",
        "bilibili.com",
        "m.bilibili.com",
        "www.zhihu.com",
        "zhuanlan.zhihu.com",
        "www.xiaohongshu.com",
        "xhslink.com",
        "www.douyin.com",
        "v.douyin.com",
        "weibo.com",
        "m.weibo.cn",
        "x.com",
        "twitter.com",
        "www.youtube.com",
        "github.com",
        "mp.weixin.qq.com",
        "tieba.baidu.com",
    }:
        scheme = "https"

    return urlunparse(
        (scheme, netloc, parsed.path, "", urlencode(kept_pairs), fragment)
    )


def _first_url_from_text(text: str) -> str | None:
    if not text:
        return None
    unescaped = html.unescape(text)
    match = URL_PATTERN.search(unescaped)
    if not match:
        return None
    return strip_trailing_punctuation(match.group(0))


def _extract_from_json_payload(raw_data: Any) -> list[ExtractedSource]:
    obj: Any = raw_data
    if isinstance(raw_data, str):
        try:
            obj = json.loads(raw_data)
        except json.JSONDecodeError:
            url = _first_url_from_text(raw_data)
            return [ExtractedSource(url, normalize_url(url), "json")] if url else []
    if not isinstance(obj, dict):
        return []

    hint_title = ""
    hint_desc = ""
    hint_cover = ""
    candidates: list[str] = []

    meta = obj.get("meta")
    if isinstance(meta, dict):
        for card in meta.values():
            if not isinstance(card, dict):
                continue
            hint_title = hint_title or str(card.get("title") or "")
            hint_desc = hint_desc or str(card.get("desc") or "")
            preview = card.get("preview") or card.get("cover") or ""
            if isinstance(preview, str) and preview:
                if preview.startswith("//"):
                    preview = f"https:{preview}"
                elif preview.startswith(("http://", "https://")):
                    pass
                else:
                    preview = ""
                hint_cover = hint_cover or preview
            for key in ("qqdocurl", "jumpUrl", "url", "newsUrl", "musicUrl", "tagUrl"):
                val = card.get(key)
                if isinstance(val, str) and val.startswith(("http://", "https://")):
                    candidates.append(val)

    for key in ("prompt", "desc"):
        val = obj.get(key)
        if isinstance(val, str) and not hint_desc:
            hint_desc = val
            found = _first_url_from_text(val)
            if found:
                candidates.append(found)

    # Deduplicate preserving order.
    results: list[ExtractedSource] = []
    seen: set[str] = set()
    for url in candidates:
        cleaned = strip_trailing_punctuation(html.unescape(url))
        if cleaned in seen:
            continue
        seen.add(cleaned)
        results.append(
            ExtractedSource(
                raw_url=cleaned,
                normalized_url=normalize_url(cleaned),
                source_type="json",
                hint_title=hint_title,
                hint_desc=hint_desc,
                hint_cover=hint_cover,
            )
        )
    return results


def _extract_from_xml_payload(raw_xml: str) -> list[ExtractedSource]:
    if not raw_xml:
        return []
    text = html.unescape(raw_xml.strip())
    candidates: list[str] = []
    hint_title = ""
    hint_desc = ""
    hint_cover = ""

    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        found = _first_url_from_text(text)
        return [ExtractedSource(found, normalize_url(found), "xml")] if found else []

    url_attr = root.attrib.get("url") or root.attrib.get("actionData") or ""
    if url_attr.startswith(("http://", "https://")):
        candidates.append(url_attr)

    brief = root.attrib.get("brief") or ""
    if brief:
        hint_title = brief

    for elem in root.iter():
        tag = elem.tag.lower()
        for attr_key, raw_val in elem.attrib.items():
            if attr_key.lower() in {"url", "href", "actiondata"}:
                val = raw_val or ""
                if val.startswith(("http://", "https://")):
                    candidates.append(val)
        if tag == "picture":
            cover = elem.attrib.get("cover") or ""
            if cover.startswith(("http://", "https://")) and not hint_cover:
                hint_cover = cover
        elif tag == "title" and elem.text and not hint_title:
            hint_title = elem.text.strip()
        elif tag == "summary" and elem.text and not hint_desc:
            hint_desc = elem.text.strip()

    # Fallback regex scan inside XML payload only when no structured URL attributes exist.
    if not candidates:
        for match in URL_PATTERN.findall(text):
            cleaned = strip_trailing_punctuation(match)
            if cleaned not in candidates:
                candidates.append(cleaned)

    results: list[ExtractedSource] = []
    seen: set[str] = set()
    for url in candidates:
        if url in seen:
            continue
        seen.add(url)
        results.append(
            ExtractedSource(
                raw_url=url,
                normalized_url=normalize_url(url),
                source_type="xml",
                hint_title=hint_title,
                hint_desc=hint_desc,
                hint_cover=hint_cover,
            )
        )
    return results


def extract_candidate_sources(event: Any) -> list[ExtractedSource]:
    """Extract candidate URLs from an AstrBot ``aiocqhttp`` event.

    Inspects ``event.message_obj.raw_message["message"]`` first so OneBot v11
    ``xml``, ``json``, ``share``, and ``music`` segments are preserved even when
    AstrBot drops unsupported segment types from ``event.message_obj.message``.
    """
    candidates: list[ExtractedSource] = []
    seen: set[str] = set()

    def _add(src: ExtractedSource) -> None:
        if src.raw_url and src.raw_url not in seen:
            seen.add(src.raw_url)
            candidates.append(src)

    message_obj = getattr(event, "message_obj", None)
    raw_message = getattr(message_obj, "raw_message", None)
    segments = (
        raw_message.get("message")
        if isinstance(raw_message, dict)
        and isinstance(raw_message.get("message"), list)
        else []
    )

    for seg in segments:
        if not isinstance(seg, dict):
            continue
        seg_type = str(seg.get("type") or "").lower()
        data = seg.get("data")
        if not isinstance(data, dict):
            continue
        if seg_type == "json":
            for item in _extract_from_json_payload(data.get("data", "")):
                _add(item)
        elif seg_type == "xml":
            for item in _extract_from_xml_payload(str(data.get("data") or "")):
                _add(item)
        elif seg_type in {"share", "music"}:
            url = str(data.get("url") or "").strip()
            if url.startswith(("http://", "https://")):
                _add(
                    ExtractedSource(
                        raw_url=strip_trailing_punctuation(url),
                        normalized_url=normalize_url(url),
                        source_type=seg_type,  # type: ignore[arg-type]
                        hint_title=str(data.get("title") or ""),
                        hint_desc=str(data.get("content") or ""),
                        hint_cover=str(data.get("image") or ""),
                    )
                )
        elif seg_type == "text":
            text = str(data.get("text") or "")
            for match in URL_PATTERN.findall(html.unescape(text)):
                cleaned = strip_trailing_punctuation(match)
                _add(
                    ExtractedSource(
                        raw_url=cleaned,
                        normalized_url=normalize_url(cleaned),
                        source_type="text",
                    )
                )

    # Fallback to AstrBot message components / message_str for synthetic tests.
    if not candidates and message_obj is not None:
        for comp in getattr(message_obj, "message", None) or []:
            comp_type = str(getattr(comp, "type", "")).split(".")[-1].lower()
            if comp_type == "json":
                for item in _extract_from_json_payload(getattr(comp, "data", {})):
                    _add(item)
            elif comp_type == "share":
                url = str(getattr(comp, "url", "") or "").strip()
                if url.startswith(("http://", "https://")):
                    _add(
                        ExtractedSource(
                            raw_url=strip_trailing_punctuation(url),
                            normalized_url=normalize_url(url),
                            source_type="share",
                            hint_title=str(getattr(comp, "title", "") or ""),
                            hint_desc=str(getattr(comp, "content", "") or ""),
                            hint_cover=str(getattr(comp, "image", "") or ""),
                        )
                    )
            elif comp_type == "plain":
                text = str(getattr(comp, "text", "") or "")
                for match in URL_PATTERN.findall(html.unescape(text)):
                    cleaned = strip_trailing_punctuation(match)
                    _add(
                        ExtractedSource(
                            raw_url=cleaned,
                            normalized_url=normalize_url(cleaned),
                            source_type="text",
                        )
                    )

    if not candidates:
        msg_str = str(getattr(event, "message_str", "") or "")
        for match in URL_PATTERN.findall(html.unescape(msg_str)):
            cleaned = strip_trailing_punctuation(match)
            _add(
                ExtractedSource(
                    raw_url=cleaned,
                    normalized_url=normalize_url(cleaned),
                    source_type="text",
                )
            )

    return candidates
