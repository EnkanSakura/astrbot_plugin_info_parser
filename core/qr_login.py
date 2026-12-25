"""Official Bilibili Web passport QR login helper for the plugin WebUI page."""

from __future__ import annotations

import base64
import io
import time
from typing import Any

import qrcode

from astrbot.api import logger as astrbot_logger

from .cookie_manager import CookieManager, merge_cookie_strings
from .http_client import HttpClient

BILI_QR_GENERATE_URL = (
    "https://passport.bilibili.com/x/passport-login/web/qrcode/generate"
)
BILI_QR_POLL_URL = "https://passport.bilibili.com/x/passport-login/web/qrcode/poll"


def _render_qr_data_uri(content: str) -> str:
    img = qrcode.make(content, box_size=8, border=2)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    encoded = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/png;base64,{encoded}"


class BilibiliQrLoginService:
    """Manages ephemeral Bilibili QR login sessions and persists cookies on success."""

    def __init__(
        self,
        *,
        http_client: HttpClient,
        cookie_manager: CookieManager,
        logger: Any = None,
    ) -> None:
        self._http = http_client
        self._cookies = cookie_manager
        self._logger = logger or astrbot_logger
        self._sessions: dict[str, dict[str, Any]] = {}

    async def start_session(self) -> dict[str, Any]:
        """Generate a Bilibili QR login session and return a PNG Data URI."""
        resp = await self._http.get(
            BILI_QR_GENERATE_URL,
            headers={"Referer": "https://www.bilibili.com/"},
        )
        payload = resp.json()
        if payload.get("code") != 0:
            raise RuntimeError(f"Bilibili QR generate failed: {payload}")
        data = payload.get("data", {})
        qr_url = str(data.get("url") or "")
        qrcode_key = str(data.get("qrcode_key") or "")
        if not qr_url or not qrcode_key:
            raise RuntimeError("Bilibili QR response missing url or qrcode_key")
        self._prune_sessions()
        self._sessions[qrcode_key] = {"created_at": time.time()}
        return {
            "qrcode_key": qrcode_key,
            "qr_data_uri": _render_qr_data_uri(qr_url),
            "status": "pending",
        }

    async def poll_session(self, qrcode_key: str) -> dict[str, Any]:
        """Poll Bilibili login status and persist cookies once confirmed."""
        if not qrcode_key:
            return {"status": "error", "message": "缺少 qrcode_key"}
        resp = await self._http.get(
            BILI_QR_POLL_URL,
            params={"qrcode_key": qrcode_key},
            headers={"Referer": "https://www.bilibili.com/"},
        )
        payload = resp.json()
        data = payload.get("data", {})
        code = data.get("code")
        if code == 86101:
            return {"status": "waiting", "message": "等待扫码"}
        if code == 86090:
            return {"status": "scanned", "message": "已扫码，请在手机端确认登录"}
        if code == 86038:
            self._sessions.pop(qrcode_key, None)
            return {"status": "expired", "message": "二维码已过期，请重新生成"}
        if code == 0:
            cookie_parts = [f"{k}={v}" for k, v in resp.cookies.items() if v]
            for set_cookie in resp.headers.get_list("set-cookie"):
                first = set_cookie.split(";", 1)[0].strip()
                if "=" in first:
                    cookie_parts.append(first)
            existing = await self._cookies.get_cookie("bilibili")
            merged = merge_cookie_strings(existing, "; ".join(cookie_parts))
            if merged:
                await self._cookies.set_stored_cookie("bilibili", merged, "qr_login")
            self._sessions.pop(qrcode_key, None)
            self._logger.info("Bilibili QR login succeeded and cookies were persisted.")
            return {"status": "success", "message": "登录成功，Cookie 已保存"}
        return {
            "status": "error",
            "message": str(data.get("message") or f"未知状态码: {code}"),
        }

    def _prune_sessions(self) -> None:
        cutoff = time.time() - 600
        for key in [
            k for k, v in self._sessions.items() if v.get("created_at", 0) < cutoff
        ]:
            self._sessions.pop(key, None)
