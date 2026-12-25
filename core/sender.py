"""OneBot v11 / aiocqhttp sender supporting direct card images and merged forward nodes."""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

from astrbot.api import logger as astrbot_logger

from .config import PluginConfig
from .models import ParseResultBundle
from .renderer import format_fallback_text


def _image_segment_from_path(path: str) -> dict[str, Any]:
    raw = Path(path).read_bytes()
    encoded = base64.b64encode(raw).decode("ascii")
    return {"type": "image", "data": {"file": f"base64://{encoded}"}}


def _video_segment_from_path(path: str) -> dict[str, Any]:
    return {"type": "video", "data": {"file": Path(path).resolve().as_uri()}}


def _make_node(
    *, uin: str, nickname: str, segments: list[dict[str, Any]]
) -> dict[str, Any]:
    return {
        "type": "node",
        "data": {
            "user_id": uin,
            "nickname": nickname,
            "content": segments,
        },
    }


def _resolve_routing(event: Any) -> tuple[bool, int | None, str, dict[str, Any]]:
    raw_msg = getattr(getattr(event, "message_obj", None), "raw_message", None)
    self_id = ""
    if isinstance(raw_msg, dict) and raw_msg.get("self_id"):
        self_id = str(raw_msg["self_id"])
    elif getattr(event, "message_obj", None) is not None:
        self_id = str(getattr(event.message_obj, "self_id", "") or "")

    group_id = ""
    if hasattr(event, "get_group_id"):
        group_id = str(event.get_group_id() or "")
    is_group = bool(group_id and group_id != "None")
    session_str = group_id if is_group else str(event.get_sender_id() or "")
    target_id = int(session_str) if session_str.isdigit() else None
    routing = {"self_id": int(self_id)} if self_id.isdigit() else {}
    return is_group, target_id, (self_id or "0"), routing


async def send_bundle(
    *,
    event: Any,
    bundle: ParseResultBundle,
    config: PluginConfig,
    logger: Any = None,
) -> None:
    """Send a rendered card bundle without replying/quoting the original message.

    Uses a direct image message when only a single rendered card exists and no
    extra media/summary/fallback nodes are needed; otherwise sends a merged
    forward message whose node nickname is ``"{platform_name} + 解析助手"``.
    """
    active_logger = logger or astrbot_logger
    bot = getattr(event, "bot", None)
    if bot is None:
        active_logger.warning(
            "Cannot send result: aiocqhttp bot client is missing on event."
        )
        return

    is_group, target_id, uin, routing = _resolve_routing(event)
    if target_id is None:
        active_logger.warning("Cannot send result: target session id is not numeric.")
        return

    content = bundle.content
    nickname = content.node_nickname
    has_card = bool(bundle.card_image_path or bundle.card_image_url)
    has_full_img = bool(bundle.full_content_image_path or bundle.full_content_image_url)
    has_extra_cards = bool(bundle.extra_card_paths or bundle.extra_card_urls)
    has_attachments = bool(bundle.attachments)
    has_summary = bool(content.summary_text)

    # Standalone full-content card image (same html_render pipeline as GitHub README).
    if bundle.send_mode == "full_image" and has_full_img:
        if config.debug_log:
            active_logger.info(
                "[InfoParser DEBUG] Sending standalone full-content card image: platform=%s is_group=%s target=%s",
                content.platform,
                is_group,
                target_id,
            )
        full_seg = (
            _image_segment_from_path(bundle.full_content_image_path)
            if bundle.full_content_image_path
            else {"type": "image", "data": {"file": bundle.full_content_image_url}}
        )
        if is_group:
            await bot.send_group_msg(group_id=target_id, message=[full_seg], **routing)
        else:
            await bot.send_private_msg(user_id=target_id, message=[full_seg], **routing)
        return

    # Single card image without extra cards, attachments, fallback, or summary -> direct send.
    if (
        has_card
        and not has_full_img
        and not has_extra_cards
        and not bundle.used_fallback
        and not has_attachments
        and not has_summary
    ):
        if config.debug_log:
            active_logger.info(
                "[InfoParser DEBUG] Sending direct card image: platform=%s is_group=%s target=%s",
                content.platform,
                is_group,
                target_id,
            )
        if bundle.card_image_path:
            image_seg = _image_segment_from_path(bundle.card_image_path)
        else:
            image_seg = {"type": "image", "data": {"file": bundle.card_image_url}}
        if is_group:
            await bot.send_group_msg(group_id=target_id, message=[image_seg], **routing)
        else:
            await bot.send_private_msg(
                user_id=target_id, message=[image_seg], **routing
            )
        return

    # Merged forward message payload.
    nodes: list[dict[str, Any]] = []
    if has_card:
        card_seg = (
            _image_segment_from_path(bundle.card_image_path)
            if bundle.card_image_path
            else {"type": "image", "data": {"file": bundle.card_image_url}}
        )
        nodes.append(_make_node(uin=uin, nickname=nickname, segments=[card_seg]))

    if has_full_img:
        if bundle.full_content_image_path:
            try:
                nodes.append(
                    _make_node(
                        uin=uin,
                        nickname=nickname,
                        segments=[
                            _image_segment_from_path(bundle.full_content_image_path)
                        ],
                    )
                )
            except OSError as exc:
                active_logger.debug(
                    "Skipping unreadable full-content image %s: %s",
                    bundle.full_content_image_path,
                    exc,
                )
        elif bundle.full_content_image_url:
            nodes.append(
                _make_node(
                    uin=uin,
                    nickname=nickname,
                    segments=[
                        {
                            "type": "image",
                            "data": {"file": bundle.full_content_image_url},
                        }
                    ],
                )
            )

    for extra_path in bundle.extra_card_paths:
        try:
            nodes.append(
                _make_node(
                    uin=uin,
                    nickname=nickname,
                    segments=[_image_segment_from_path(extra_path)],
                )
            )
        except OSError as exc:
            active_logger.debug(
                "Skipping unreadable extra card %s: %s", extra_path, exc
            )
    for extra_url in bundle.extra_card_urls:
        nodes.append(
            _make_node(
                uin=uin,
                nickname=nickname,
                segments=[{"type": "image", "data": {"file": extra_url}}],
            )
        )

    if bundle.used_fallback:
        fallback_text = format_fallback_text(content, config)
        nodes.append(
            _make_node(
                uin=uin,
                nickname=nickname,
                segments=[{"type": "text", "data": {"text": fallback_text}}],
            )
        )
    elif has_summary:
        nodes.append(
            _make_node(
                uin=uin,
                nickname=nickname,
                segments=[
                    {
                        "type": "text",
                        "data": {"text": f"AI 摘要：\n{content.summary_text}"},
                    }
                ],
            )
        )

    for att in bundle.attachments:
        if att.kind == "image":
            try:
                nodes.append(
                    _make_node(
                        uin=uin,
                        nickname=nickname,
                        segments=[_image_segment_from_path(att.path)],
                    )
                )
            except OSError as exc:
                active_logger.debug("Skipping unreadable image %s: %s", att.path, exc)
        elif att.kind == "video":
            nodes.append(
                _make_node(
                    uin=uin,
                    nickname=nickname,
                    segments=[_video_segment_from_path(att.path)],
                )
            )

    pcfg = config.for_platform(content.platform)
    if not bundle.used_fallback and pcfg.include_normalized_url and content.url:
        nodes.append(
            _make_node(
                uin=uin,
                nickname=nickname,
                segments=[{"type": "text", "data": {"text": f"原链接：{content.url}"}}],
            )
        )

    if not nodes:
        return

    action = "send_group_forward_msg" if is_group else "send_private_forward_msg"
    id_key = "group_id" if is_group else "user_id"
    if config.debug_log:
        active_logger.info(
            "[InfoParser DEBUG] Sending forward message: platform=%s action=%s target=%s nodes=%d fallback=%s attachments=%d",
            content.platform,
            action,
            target_id,
            len(nodes),
            bundle.used_fallback,
            len(bundle.attachments),
        )
    await bot.call_action(action, **{id_key: target_id, "messages": nodes, **routing})


async def send_debug_error(event: Any, message: str, logger: Any = None) -> None:
    """Send a brief plain-text debug notice without quoting the original message."""
    active_logger = logger or astrbot_logger
    bot = getattr(event, "bot", None)
    if bot is None:
        return
    is_group, target_id, _, routing = _resolve_routing(event)
    if target_id is None:
        return
    try:
        segs = [{"type": "text", "data": {"text": f"[解析失败] {message[:180]}"}}]
        if is_group:
            await bot.send_group_msg(group_id=target_id, message=segs, **routing)
        else:
            await bot.send_private_msg(user_id=target_id, message=segs, **routing)
    except Exception as exc:
        active_logger.debug("Failed to send debug error notice: %s", exc)
