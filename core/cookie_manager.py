"""Cookie lifecycle management: manual config > QR/KV > browser import > guest auto-refresh."""

from __future__ import annotations

import re
import time
from typing import Any

from astrbot.api import logger as astrbot_logger

from .config import PluginConfig
from .http_client import DEFAULT_USER_AGENT, HttpClient
from .models import DOMESTIC_COOKIE_PLATFORMS, GUEST_COOKIE_PLATFORMS

PLATFORM_DOMAINS: dict[str, tuple[str, ...]] = {
    "bilibili": ("bilibili.com", ".bilibili.com"),
    "douyin": ("douyin.com", ".douyin.com"),
    "xiaohongshu": ("xiaohongshu.com", ".xiaohongshu.com"),
    "zhihu": ("zhihu.com", ".zhihu.com"),
    "weibo": ("weibo.com", ".weibo.com", "weibo.cn", ".weibo.cn"),
    "xiaoheihe": ("xiaoheihe.cn", ".xiaoheihe.cn", "max-c.com"),
    "tieba": ("tieba.baidu.com", "baidu.com", ".baidu.com"),
    "nga": ("nga.cn", ".nga.cn", "ngabbs.com", ".ngabbs.com"),
    "yamibo": ("bbs.yamibo.com", ".yamibo.com"),
    "twitter": ("x.com", ".x.com", "twitter.com", ".twitter.com"),
}

GUEST_TTL_SECONDS = 6 * 3600
KV_COOKIES_KEY = "stored_cookies_v1"
KV_WBI_KEY = "bilibili_wbi_keys_v1"


def mask_cookie(cookie: str) -> str:
    """Return a redacted summary safe for WebUI status display."""
    if not cookie:
        return ""
    names = []
    for part in cookie.split(";"):
        if "=" in part:
            names.append(part.split("=", 1)[0].strip())
    if not names:
        return "***"
    preview = ", ".join(names[:4])
    if len(names) > 4:
        preview += f" (+{len(names) - 4})"
    return f"已配置字段: {preview}"


def merge_cookie_strings(*cookies: str) -> str:
    """Merge semicolon-separated cookie strings with later entries winning."""
    jar: dict[str, str] = {}
    for raw in cookies:
        for part in raw.split(";"):
            part = part.strip()
            if "=" not in part:
                continue
            key, val = part.split("=", 1)
            key = key.strip()
            if key:
                jar[key] = val.strip()
    return "; ".join(f"{k}={v}" for k, v in jar.items())


def parse_cookie_header(cookie: str) -> dict[str, str]:
    """Parse a ``Cookie`` header string into a dict."""
    jar: dict[str, str] = {}
    for part in cookie.split(";"):
        part = part.strip()
        if "=" not in part:
            continue
        key, val = part.split("=", 1)
        if key.strip():
            jar[key.strip()] = val.strip()
    return jar


def _clean_error_line(exc: Exception) -> str:
    raw = str(exc).strip() or type(exc).__name__
    first_line = raw.splitlines()[0].strip() if raw else type(exc).__name__
    return first_line[:140]


class CookieManager:
    """Resolves, caches, refreshes, and persists cookies for supported platforms."""

    def __init__(
        self,
        *,
        plugin: Any,
        config: PluginConfig,
        http_client: HttpClient,
        logger: Any = None,
    ) -> None:
        self._plugin = plugin
        self._config = config
        self._http = http_client
        self._logger = logger or astrbot_logger
        self._store: dict[str, dict[str, Any]] = {}
        self._wbi_keys: dict[str, Any] = {}
        self._loaded = False

    async def load(self) -> None:
        """Load persisted cookies and WBI keys from AstrBot plugin KV storage."""
        if self._loaded:
            return
        try:
            saved = await self._plugin.get_kv_data(KV_COOKIES_KEY, {})
            if isinstance(saved, dict):
                self._store = saved
            wbi = await self._plugin.get_kv_data(KV_WBI_KEY, {})
            if isinstance(wbi, dict):
                self._wbi_keys = wbi
        except Exception as exc:
            self._logger.warning("Failed to load cookie KV store: %s", exc)
        self._loaded = True

    async def _persist(self) -> None:
        try:
            await self._plugin.put_kv_data(KV_COOKIES_KEY, self._store)
        except Exception as exc:
            self._logger.warning("Failed to save cookie KV store: %s", exc)

    async def set_stored_cookie(self, platform: str, cookie: str, source: str) -> None:
        """Save a QR-login, browser-imported, or guest cookie into KV storage."""
        await self.load()
        self._store[platform] = {
            "cookie": cookie.strip(),
            "source": source,
            "updated_at": int(time.time()),
        }
        await self._persist()

    async def clear_stored_cookie(self, platform: str) -> None:
        """Delete any auto-acquired or QR-login cookie for a platform."""
        await self.load()
        if platform in self._store:
            self._store.pop(platform, None)
            await self._persist()

    async def get_cookie(self, platform: str) -> str:
        """Return the highest-priority cookie string available for ``platform``."""
        await self.load()
        manual = self._config.manual_cookie(platform)
        if manual:
            if self._config.debug_log:
                self._logger.info(
                    "[InfoParser DEBUG] Cookie resolved: platform=%s source=manual",
                    platform,
                )
            return manual

        entry = self._store.get(platform)
        if isinstance(entry, dict) and entry.get("cookie"):
            source = str(entry.get("source") or "")
            updated_at = int(entry.get("updated_at") or 0)
            if source != "guest" or (time.time() - updated_at) < GUEST_TTL_SECONDS:
                if self._config.debug_log:
                    self._logger.info(
                        "[InfoParser DEBUG] Cookie resolved: platform=%s source=%s",
                        platform,
                        source or "stored",
                    )
                return str(entry["cookie"])

        if self._config.auto_guest_cookie and platform in GUEST_COOKIE_PLATFORMS:
            refreshed = await self.refresh_guest_cookie(platform)
            if refreshed:
                return refreshed

        if self._config.enable_browser_import and platform in PLATFORM_DOMAINS:
            imported = self.import_browser_cookie(platform)
            if imported:
                await self.set_stored_cookie(platform, imported, "browser")
                return imported

        return ""

    async def get_bilibili_wbi_keys(self) -> tuple[str, str]:
        """Fetch and cache Bilibili WBI ``img_key`` and ``sub_key``."""
        await self.load()
        now = time.time()
        if (
            self._wbi_keys.get("img_key")
            and self._wbi_keys.get("sub_key")
            and (now - float(self._wbi_keys.get("updated_at", 0))) < GUEST_TTL_SECONDS
        ):
            return str(self._wbi_keys["img_key"]), str(self._wbi_keys["sub_key"])

        cookie = await self.get_cookie("bilibili")
        headers = {
            "User-Agent": DEFAULT_USER_AGENT,
            "Referer": "https://www.bilibili.com/",
        }
        if cookie:
            headers["Cookie"] = cookie
        try:
            resp = await self._http.get(
                "https://api.bilibili.com/x/web-interface/nav",
                headers=headers,
            )
            payload = resp.json()
            wbi_img = payload.get("data", {}).get("wbi_img", {})
            img_url = str(wbi_img.get("img_url") or "")
            sub_url = str(wbi_img.get("sub_url") or "")
            img_key = img_url.rsplit("/", 1)[-1].split(".")[0] if img_url else ""
            sub_key = sub_url.rsplit("/", 1)[-1].split(".")[0] if sub_url else ""
            if img_key and sub_key:
                self._wbi_keys = {
                    "img_key": img_key,
                    "sub_key": sub_key,
                    "updated_at": int(now),
                }
                await self._plugin.put_kv_data(KV_WBI_KEY, self._wbi_keys)
                return img_key, sub_key
        except Exception as exc:
            self._logger.debug("Failed to refresh Bilibili WBI keys: %s", exc)
        return "", ""

    async def refresh_guest_cookie(self, platform: str) -> str:
        """Acquire or refresh anonymous visitor cookies for supported domestic sites."""
        cookie = ""
        try:
            if platform == "bilibili":
                cookie = await self._fetch_bilibili_guest_cookie()
            elif platform == "douyin":
                cookie = await self._fetch_douyin_guest_cookie()
            elif platform == "weibo":
                cookie = await self._fetch_weibo_guest_cookie()
        except Exception as exc:
            self._logger.debug("Guest cookie refresh failed for %s: %s", platform, exc)
            return ""
        if cookie:
            await self.set_stored_cookie(platform, cookie, "guest")
        return cookie

    async def _fetch_bilibili_guest_cookie(self) -> str:
        resp = await self._http.get(
            "https://api.bilibili.com/x/frontend/finger/spi",
            headers={"Referer": "https://www.bilibili.com/"},
        )
        data = resp.json().get("data", {})
        b3 = str(data.get("b_3") or "")
        b4 = str(data.get("b_4") or "")
        parts = []
        if b3:
            parts.append(f"buvid3={b3}")
        if b4:
            parts.append(f"buvid4={b4}")
        return "; ".join(parts)

    async def _fetch_douyin_guest_cookie(self) -> str:
        resp = await self._http.post(
            "https://ttwid.bytedance.com/ttwid/union/register/",
            json_data={
                "region": "cn",
                "aid": 1768,
                "needFid": False,
                "service": "www.ixigua.com",
                "migrate_info": {"ticket": "", "source": "node"},
                "cbUrlProtocol": "https",
                "union": True,
            },
            headers={"Content-Type": "application/json"},
        )
        ttwid = resp.cookies.get("ttwid", "")
        if not ttwid:
            match = re.search(r"ttwid=([^;]+)", resp.headers.get("set-cookie", ""))
            ttwid = match.group(1) if match else ""
        return f"ttwid={ttwid}" if ttwid else ""

    async def _fetch_weibo_guest_cookie(self) -> str:
        resp = await self._http.post(
            "https://visitor.passport.weibo.cn/visitor/genvisitor2",
            data={
                "cb": "visitor_gray_callback",
                "ver": "20250916",
                "request_id": "",
                "tid": "",
                "from": "weibo",
                "webdriver": "0",
                "rid": "",
                "return_url": "https://m.weibo.cn/",
            },
            headers={
                "Referer": "https://m.weibo.cn/",
                "Origin": "https://m.weibo.cn",
            },
        )
        sub = resp.cookies.get("SUB", "")
        subp = resp.cookies.get("SUBP", "")
        if not sub:
            m_sub = re.search(r'"sub"\s*:\s*"([^"]+)"', resp.text)
            m_subp = re.search(r'"subp"\s*:\s*"([^"]+)"', resp.text)
            sub = m_sub.group(1) if m_sub else ""
            subp = m_subp.group(1) if m_subp else ""
        parts = []
        if sub:
            parts.append(f"SUB={sub}")
        if subp:
            parts.append(f"SUBP={subp}")
        return "; ".join(parts)

    def import_browser_cookie_detailed(self, platform: str) -> tuple[str, str]:
        """Attempt opt-in local browser cookie import and return ``(cookie, reason)``.

        Requires ``rookiepy`` or ``browser-cookie3`` to be installed. Never logs or
        exposes raw cookie values; returns a concise diagnostic reason on failure.
        """
        domains = PLATFORM_DOMAINS.get(platform)
        if not domains:
            return "", f"不支持导入该平台：{platform}"
        bare_domains = list(dict.fromkeys(d.lstrip(".") for d in domains))
        domain_list = list(dict.fromkeys((*bare_domains, *domains)))
        browser = self._config.browser_name
        browser_order = (
            [browser]
            if browser in {"chrome", "edge", "firefox"}
            else ["chrome", "edge", "firefox"]
        )

        installed_libs: list[str] = []
        errors: list[str] = []
        read_any = False

        # Try rookiepy first if installed.
        try:
            import rookiepy  # type: ignore[import-not-found]

            installed_libs.append("rookiepy")
            for bname in browser_order:
                loader = getattr(rookiepy, bname, None)
                if not callable(loader):
                    continue
                try:
                    cookies = loader(bare_domains)
                    read_any = True
                    pairs = [
                        f"{c['name']}={c['value']}"
                        for c in cookies
                        if isinstance(c, dict) and c.get("name")
                    ]
                    if pairs:
                        return "; ".join(pairs), ""
                except Exception as exc:
                    err_txt = _clean_error_line(exc)
                    self._logger.warning(
                        "rookiepy(%s) cookie import failed for %s: %s",
                        bname,
                        platform,
                        err_txt,
                    )
                    errors.append(f"rookiepy({bname}): {err_txt}")
            if (
                browser == "auto"
                and not read_any
                and callable(getattr(rookiepy, "load", None))
            ):
                try:
                    cookies = rookiepy.load(domain_list)
                    pairs = [
                        f"{c['name']}={c['value']}"
                        for c in cookies
                        if isinstance(c, dict) and c.get("name")
                    ]
                    if pairs:
                        return "; ".join(pairs), ""
                except Exception as exc:
                    err_txt = _clean_error_line(exc)
                    errors.append(f"rookiepy(auto): {err_txt}")
        except ImportError:
            pass

        # Fallback to browser_cookie3 if installed.
        try:
            import browser_cookie3  # type: ignore[import-not-found]

            installed_libs.append("browser-cookie3")
            for bname in browser_order:
                loader = getattr(browser_cookie3, bname, None)
                if not callable(loader):
                    continue
                try:
                    jar = (
                        loader(domain_name=bare_domains[0])
                        if len(bare_domains) == 1
                        else loader()
                    )
                    read_any = True
                    pairs = [
                        f"{c.name}={c.value}"
                        for c in jar
                        if any(d in (c.domain or "") for d in bare_domains)
                    ]
                    if pairs:
                        return "; ".join(pairs), ""
                except Exception as exc:
                    err_txt = _clean_error_line(exc)
                    self._logger.warning(
                        "browser_cookie3(%s) import failed for %s: %s",
                        bname,
                        platform,
                        err_txt,
                    )
                    errors.append(f"browser_cookie3({bname}): {err_txt}")
        except ImportError:
            pass

        if not installed_libs:
            self._logger.info(
                "Browser cookie import requires optional package 'rookiepy' or 'browser-cookie3'."
            )
            return (
                "",
                "未安装 rookiepy 或 browser-cookie3（当前 Python 环境缺失），"
                "请手动安装后再试，或直接按上方指引复制 Cookie",
            )
        if errors and not read_any:
            joined = "；".join(errors[:3])
            hint = ""
            low = joined.lower()
            if any(
                k in low
                for k in (
                    "app-bound",
                    "appbound",
                    "encrypt",
                    "decrypt",
                    "dpapi",
                    "admin",
                    "key",
                    "lock",
                    "permission",
                    "busy",
                    "access",
                )
            ):
                hint = "（Windows Chromium v130+ 启用了 App-Bound 加密，建议直接使用 B站扫码登录或手动复制 Cookie 粘贴到 Cookie 管理页，不建议为导入 Cookie 以管理员运行 AstrBot）"
            return "", f"浏览器 Cookie 读取失败：{joined}{hint}"
        if errors:
            joined = "；".join(errors[:2])
            return (
                "",
                f"部分浏览器读取失败（{joined}），且其余浏览器未找到 {', '.join(bare_domains)} 的 Cookie；"
                "请确认已登录该站点，或改用手动粘贴/扫码登录",
            )
        return (
            "",
            f"已读取本机浏览器 Cookie（{', '.join(installed_libs)}），"
            f"但未找到 {', '.join(bare_domains)} 的登录字段；请确认对应浏览器已登录",
        )

    def import_browser_cookie(self, platform: str) -> str:
        """Attempt opt-in local browser cookie import via optional libraries."""
        cookie, _ = self.import_browser_cookie_detailed(platform)
        return cookie

    async def get_status_summary(self) -> list[dict[str, Any]]:
        """Return masked status records for the WebUI Cookie Manager page."""
        await self.load()
        rows: list[dict[str, Any]] = []
        for platform in DOMESTIC_COOKIE_PLATFORMS:
            manual = self._config.manual_cookie(platform)
            stored = self._store.get(platform)
            if manual:
                rows.append(
                    {
                        "platform": platform,
                        "source": "manual",
                        "configured": True,
                        "masked": mask_cookie(manual),
                        "updated_at": None,
                        "supports_guest": platform in GUEST_COOKIE_PLATFORMS,
                        "supports_qr": platform == "bilibili",
                    }
                )
            elif isinstance(stored, dict) and stored.get("cookie"):
                rows.append(
                    {
                        "platform": platform,
                        "source": str(stored.get("source") or "stored"),
                        "configured": True,
                        "masked": mask_cookie(str(stored["cookie"])),
                        "updated_at": stored.get("updated_at"),
                        "supports_guest": platform in GUEST_COOKIE_PLATFORMS,
                        "supports_qr": platform == "bilibili",
                    }
                )
            else:
                rows.append(
                    {
                        "platform": platform,
                        "source": "none",
                        "configured": False,
                        "masked": "",
                        "updated_at": None,
                        "supports_guest": platform in GUEST_COOKIE_PLATFORMS,
                        "supports_qr": platform == "bilibili",
                    }
                )
        return rows
