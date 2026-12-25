"""Optional LLM content/subtitle summarization using a fixed provider_id."""

from __future__ import annotations

from typing import Any

from astrbot.api import logger as astrbot_logger

from .config import PluginConfig
from .models import ParsedContent


async def maybe_generate_summary(
    *,
    context: Any,
    config: PluginConfig,
    content: ParsedContent,
    logger: Any = None,
) -> None:
    """Populate ``content.summary_text`` when LLM summarization is enabled."""
    active_logger = logger or astrbot_logger
    if not config.enable_llm_summary:
        return
    provider_id = config.llm_provider_id
    if not provider_id:
        active_logger.warning(
            "LLM summary is enabled, but llm.provider_id is empty; skipping."
        )
        return

    source_parts = [
        p for p in (content.title, content.body, content.transcript_text) if p
    ]
    if not source_parts:
        return
    source_text = "\n\n".join(source_parts)[:4000]
    prompt = (
        f"请用中文简明总结以下来自「{content.platform_name}」的内容，"
        f"控制在 {config.max_summary_chars} 字以内，不要使用 Markdown 标题：\n\n{source_text}"
    )
    try:
        resp = await context.llm_generate(
            chat_provider_id=provider_id,
            prompt=prompt,
            system_prompt="你是一个克制、准确的资讯摘要助手，只依据提供的正文或字幕总结核心信息。",
        )
        text = str(getattr(resp, "completion_text", "") or "").strip()
        if text:
            content.summary_text = text[: config.max_summary_chars + 40]
    except Exception as exc:
        active_logger.warning(
            "LLM summary generation failed (provider=%s): %s", provider_id, exc
        )
