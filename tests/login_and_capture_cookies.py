"""Open a visible Playwright Chromium window so the user can sign in and save cookies.

Uses an isolated scratch browser profile (never touches personal browser profiles
or OS cookie databases). Only prints masked cookie field names, never raw values.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import yaml
from playwright.async_api import async_playwright

TEST_DIR = Path(__file__).resolve().parent
TESTURL_YAML = TEST_DIR / "testurl.yaml"
PROFILE_DIR = TEST_DIR / "login_browser_profile"
OUT_COOKIES = TEST_DIR / "captured_cookies.json"

TARGET_SPECS: list[tuple[str, str, tuple[str, ...]]] = [
    ("tieba", "tieba", ("tieba.baidu.com", "baidu.com")),
    ("zhihu", "zhihu.page", ("zhihu.com",)),
    ("xiaoheihe", "xiaoheihe", ("xiaoheihe.cn", "heybox.cn")),
    ("xiaohongshu", "xiaohongshu.video", ("xiaohongshu.com",)),
    ("nga", "nga", ("nga.cn", "nga.178.com", "ngabbs.com")),
    ("yamibo", "yamibo.page", ("bbs.yamibo.com", "yamibo.com")),
]


def _lookup_test_url(data: dict[str, Any], dotted_key: str) -> str:
    cur: Any = data
    for part in dotted_key.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return ""
        cur = cur[part]
    if isinstance(cur, list):
        return str(cur[0]).strip() if cur else ""
    return str(cur).strip() if isinstance(cur, str) else ""


def _load_targets() -> list[tuple[str, str, tuple[str, ...]]]:
    raw = yaml.safe_load(TESTURL_YAML.read_text(encoding="utf-8")) or {}
    targets: list[tuple[str, str, tuple[str, ...]]] = []
    for platform, yaml_key, domains in TARGET_SPECS:
        url = _lookup_test_url(raw, yaml_key)
        if url:
            targets.append((platform, url, domains))
    return targets


TARGETS: list[tuple[str, str, tuple[str, ...]]] = _load_targets()


def _save_snapshot(cookies_list: list[dict]) -> dict[str, list[str]]:
    result: dict[str, str] = {}
    masked: dict[str, list[str]] = {}
    for platform, _, domains in TARGETS:
        jar: dict[str, str] = {}
        for c in cookies_list:
            dom = str(c.get("domain") or "").lstrip(".").lower()
            if any(dom == d or dom.endswith(f".{d}") for d in domains):
                name = str(c.get("name") or "").strip()
                val = str(c.get("value") or "").strip()
                if name and val:
                    jar[name] = val
        if jar:
            result[platform] = "; ".join(f"{k}={v}" for k, v in jar.items())
            masked[platform] = list(jar.keys())
    if result:
        OUT_COOKIES.write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    return masked


async def main() -> None:
    if not TARGETS:
        raise RuntimeError(f"No matching target URLs loaded from {TESTURL_YAML}")
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    async with async_playwright() as p:
        context = await p.chromium.launch_persistent_context(
            user_data_dir=str(PROFILE_DIR),
            headless=False,
            viewport={"width": 1280, "height": 860},
        )
        first_page = context.pages[0] if context.pages else await context.new_page()
        await first_page.goto(TARGETS[0][1], wait_until="domcontentloaded")
        for _, url, _ in TARGETS[1:]:
            page = await context.new_page()
            try:
                await page.goto(url, wait_until="domcontentloaded")
            except Exception:
                pass

        print(
            f"BROWSER_READY: Please complete login/verification in the {len(TARGETS)} opened tabs."
        )
        print(
            "Cookies are auto-saved every 5 seconds. Close the browser window when done."
        )

        try:
            while context.pages:
                cookies = await context.cookies()
                _save_snapshot(cookies)
                await asyncio.sleep(5)
        except Exception:
            pass
        finally:
            try:
                cookies = await context.cookies()
                masked = _save_snapshot(cookies)
            except Exception:
                masked = {}
            print("SAVED_COOKIES_FIELDS:", json.dumps(masked, ensure_ascii=False))
            try:
                await context.close()
            except Exception:
                pass


if __name__ == "__main__":
    asyncio.run(main())
