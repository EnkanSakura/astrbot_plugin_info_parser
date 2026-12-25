"""Unified async HTTP client with proxy routing, safe URL checks, and streaming downloads."""

from __future__ import annotations

import asyncio
import ipaddress
import mimetypes
import socket
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse
from urllib.request import getproxies

import httpx

from .cache import TempMediaManager
from .config import PluginConfig

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/132.0.0.0 Safari/537.36"
)
MOBILE_USER_AGENT = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1"
)


def is_safe_http_url(url: str) -> bool:
    """Return True if ``url`` is an http(s) URL not pointing to local/private IP literals."""
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    if parsed.scheme.lower() not in {"http", "https"}:
        return False
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host or host == "localhost" or host.endswith(".local"):
        return False
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return True
    return not (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    )


async def _resolves_to_non_public_ip(host: str) -> bool:
    """Best-effort async check whether a hostname resolves to any non-public IP."""
    try:
        loop = asyncio.get_running_loop()
        infos = await loop.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError:
        return False
    for info in infos:
        sockaddr = info[4]
        if not sockaddr:
            continue
        raw_ip = sockaddr[0]
        try:
            addr = ipaddress.ip_address(raw_ip)
        except ValueError:
            continue
        if (
            addr.is_private
            or addr.is_loopback
            or addr.is_link_local
            or addr.is_multicast
            or addr.is_reserved
            or addr.is_unspecified
        ):
            return True
    return False


def _guess_extension(url: str, content_type: str, fallback: str) -> str:
    clean_ct = content_type.split(";")[0].strip().lower()
    mapping = {
        "image/jpeg": ".jpg",
        "image/jpg": ".jpg",
        "image/png": ".png",
        "image/webp": ".webp",
        "image/gif": ".gif",
        "video/mp4": ".mp4",
        "video/webm": ".webm",
        "video/quicktime": ".mov",
    }
    if clean_ct in mapping:
        return mapping[clean_ct]
    if clean_ct:
        guessed = mimetypes.guess_extension(clean_ct)
        if guessed:
            return guessed
    suffix = Path(urlparse(url).path).suffix.lower()
    if suffix in {".jpg", ".jpeg", ".png", ".webp", ".gif", ".mp4", ".webm", ".mov"}:
        return suffix
    return fallback


def get_system_proxy() -> str:
    """Detect OS or environment HTTP(S) proxy URL (e.g. Windows Internet Settings)."""
    proxies = getproxies() or {}
    raw = str(proxies.get("https") or proxies.get("http") or "").strip()
    if not raw:
        return ""
    if "://" not in raw:
        raw = f"http://{raw}"
    return raw


def _build_client_proxy(config_proxy: str, *, use_proxy: bool) -> str | None:
    if not use_proxy:
        return None
    if config_proxy:
        return config_proxy
    sys_proxy = get_system_proxy()
    return sys_proxy or None


class HttpClient:
    """Manages reusable direct and proxied ``httpx.AsyncClient`` instances."""

    def __init__(self, config: PluginConfig, temp_manager: TempMediaManager) -> None:
        self._config = config
        self._temp_manager = temp_manager
        self._direct_client: httpx.AsyncClient | None = None
        self._proxy_client: httpx.AsyncClient | None = None
        self._active_proxy: str = ""
        self._active_timeout: int = 0

    def _build_client(self, *, use_proxy: bool) -> httpx.AsyncClient:
        timeout = httpx.Timeout(float(self._config.timeout_seconds), connect=8.0)
        proxy = _build_client_proxy(self._config.proxy, use_proxy=use_proxy)
        headers = {
            "User-Agent": DEFAULT_USER_AGENT,
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        }

        async def _guard_redirect(response: httpx.Response) -> None:
            if response.status_code in {301, 302, 303, 307, 308}:
                location = response.headers.get("location")
                if location:
                    next_url = urljoin(str(response.url), location)
                    if not is_safe_http_url(next_url):
                        raise ValueError(f"Unsafe redirect target blocked: {next_url}")

        return httpx.AsyncClient(
            timeout=timeout,
            proxy=proxy,
            headers=headers,
            follow_redirects=True,
            max_redirects=6,
            trust_env=False,
            event_hooks={"response": [_guard_redirect]},
        )

    async def _ensure_client(self, *, use_proxy: bool = False) -> httpx.AsyncClient:
        """Return a pooled async HTTP client, closing stale clients on config change."""
        timeout = self._config.timeout_seconds
        resolved_proxy = (
            (_build_client_proxy(self._config.proxy, use_proxy=True) or "")
            if use_proxy
            else ""
        )
        if self._active_timeout != timeout or (
            use_proxy and self._active_proxy != resolved_proxy
        ):
            stale = (self._direct_client, self._proxy_client)
            self._direct_client = None
            self._proxy_client = None
            self._active_timeout = timeout
            self._active_proxy = resolved_proxy
            for old in stale:
                if old is not None and not old.is_closed:
                    await old.aclose()
        if use_proxy and resolved_proxy:
            if self._proxy_client is None or self._proxy_client.is_closed:
                self._proxy_client = self._build_client(use_proxy=True)
            return self._proxy_client
        if self._direct_client is None or self._direct_client.is_closed:
            self._direct_client = self._build_client(use_proxy=False)
        return self._direct_client

    def get_client(self, *, use_proxy: bool = False) -> httpx.AsyncClient:
        """Return a pooled async HTTP client synchronously (prefer ``_ensure_client``)."""
        timeout = self._config.timeout_seconds
        resolved_proxy = (
            (_build_client_proxy(self._config.proxy, use_proxy=True) or "")
            if use_proxy
            else ""
        )
        if self._active_timeout != timeout or (
            use_proxy and self._active_proxy != resolved_proxy
        ):
            stale = (self._direct_client, self._proxy_client)
            self._direct_client = None
            self._proxy_client = None
            self._active_timeout = timeout
            self._active_proxy = resolved_proxy
            try:
                loop = asyncio.get_running_loop()
                for old in stale:
                    if old is not None and not old.is_closed:
                        loop.create_task(old.aclose())
            except RuntimeError:
                pass
        if use_proxy and resolved_proxy:
            if self._proxy_client is None or self._proxy_client.is_closed:
                self._proxy_client = self._build_client(use_proxy=True)
            return self._proxy_client
        if self._direct_client is None or self._direct_client.is_closed:
            self._direct_client = self._build_client(use_proxy=False)
        return self._direct_client

    async def close(self) -> None:
        """Close all underlying HTTP clients."""
        for client in (self._direct_client, self._proxy_client):
            if client is not None and not client.is_closed:
                await client.aclose()
        self._direct_client = None
        self._proxy_client = None

    async def get(
        self,
        url: str,
        *,
        use_proxy: bool = False,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        cookies: dict[str, str] | None = None,
        follow_redirects: bool = True,
    ) -> httpx.Response:
        """Issue an HTTP GET request with safety checks."""
        if not is_safe_http_url(url):
            raise ValueError(f"Unsafe URL blocked: {url}")
        client = await self._ensure_client(use_proxy=use_proxy)
        return await client.get(
            url,
            headers=headers,
            params=params,
            cookies=cookies,
            follow_redirects=follow_redirects,
        )

    async def post(
        self,
        url: str,
        *,
        use_proxy: bool = False,
        headers: dict[str, str] | None = None,
        json_data: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> httpx.Response:
        """Issue an HTTP POST request with safety checks."""
        if not is_safe_http_url(url):
            raise ValueError(f"Unsafe URL blocked: {url}")
        client = await self._ensure_client(use_proxy=use_proxy)
        return await client.post(
            url,
            headers=headers,
            json=json_data,
            data=data,
            params=params,
        )

    async def resolve_redirects(
        self,
        url: str,
        *,
        max_hops: int = 5,
        use_proxy: bool = False,
    ) -> str:
        """Expand a short URL while validating every redirect target."""
        current = url
        client = await self._ensure_client(use_proxy=use_proxy)
        for _ in range(max_hops):
            if not is_safe_http_url(current):
                break
            parsed = urlparse(current)
            if (
                not use_proxy
                and parsed.hostname
                and await _resolves_to_non_public_ip(parsed.hostname)
            ):
                break
            try:
                async with client.stream(
                    "GET",
                    current,
                    follow_redirects=False,
                    headers={"User-Agent": MOBILE_USER_AGENT},
                ) as resp:
                    if resp.status_code not in {301, 302, 303, 307, 308}:
                        return str(resp.url)
                    location = resp.headers.get("location")
                    if not location:
                        return current
                    next_url = urljoin(current, location)
                    if not is_safe_http_url(next_url):
                        return current
                    current = next_url
            except httpx.HTTPError:
                return current
        return current

    async def download_bytes(
        self,
        url: str,
        *,
        max_bytes: int,
        use_proxy: bool = False,
        headers: dict[str, str] | None = None,
    ) -> tuple[bytes, str]:
        """Stream-download remote bytes up to ``max_bytes``."""
        if not is_safe_http_url(url):
            raise ValueError(f"Unsafe URL blocked: {url}")
        client = await self._ensure_client(use_proxy=use_proxy)
        async with client.stream("GET", url, headers=headers) as resp:
            resp.raise_for_status()
            content_length = resp.headers.get("content-length")
            if (
                content_length
                and content_length.isdigit()
                and int(content_length) > max_bytes
            ):
                raise ValueError(
                    f"Remote content exceeds size limit ({max_bytes} bytes)"
                )
            content_type = resp.headers.get("content-type", "")
            chunks: list[bytes] = []
            total = 0
            async for chunk in resp.aiter_bytes(65536):
                total += len(chunk)
                if total > max_bytes:
                    raise ValueError(
                        f"Remote content exceeded size limit ({max_bytes} bytes)"
                    )
                chunks.append(chunk)
            return b"".join(chunks), content_type

    async def download_to_temp(
        self,
        url: str,
        *,
        max_bytes: int,
        default_suffix: str,
        use_proxy: bool = False,
        headers: dict[str, str] | None = None,
    ) -> tuple[Path, int]:
        """Stream-download a remote media file into the plugin's temp directory."""
        if not is_safe_http_url(url):
            raise ValueError(f"Unsafe URL blocked: {url}")
        client = await self._ensure_client(use_proxy=use_proxy)
        target_path: Path | None = None
        total = 0
        try:
            async with client.stream("GET", url, headers=headers) as resp:
                resp.raise_for_status()
                content_length = resp.headers.get("content-length")
                if (
                    content_length
                    and content_length.isdigit()
                    and int(content_length) > max_bytes
                ):
                    raise ValueError(
                        f"Remote media exceeds size limit ({max_bytes} bytes)"
                    )
                content_type = resp.headers.get("content-type", "")
                suffix = _guess_extension(str(resp.url), content_type, default_suffix)
                target_path = self._temp_manager.allocate_path(suffix)
                with target_path.open("wb") as fh:
                    async for chunk in resp.aiter_bytes(65536):
                        total += len(chunk)
                        if total > max_bytes:
                            raise ValueError(
                                f"Remote media exceeded size limit ({max_bytes} bytes)"
                            )
                        fh.write(chunk)
            return target_path, total
        except Exception:
            if target_path is not None:
                target_path.unlink(missing_ok=True)
            raise
