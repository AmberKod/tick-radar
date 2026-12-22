"""飞书交互机器人 IM OpenAPI 客户端：回复消息、更新卡片与获取 tenant token。

错误只暴露固定格式的代码，不包含地址、凭据或飞书返回的原文。
"""

from __future__ import annotations

import hashlib
import json
import time

import httpx

FEISHU_TOKEN_INVALID_CODES = frozenset({99991661, 99991663, 99991668})
TIMEOUT = httpx.Timeout(10, connect=4)


class FeishuApiError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code[:160]


def _code(value: object) -> str:
    if value is None:
        return "NONE"
    return str(value)[:32]


class FeishuBotApi:
    def __init__(
        self,
        *,
        domain: str,
        app_id: str,
        app_secret: str,
        client: httpx.AsyncClient,
        clock=time.time,
    ):
        self.domain = (domain or "https://open.feishu.cn").rstrip("/")
        self.app_id = app_id
        self._app_secret = app_secret
        self._client = client
        self._clock = clock
        self._token: tuple[str, float] | None = None

    def _secret_hash(self) -> str:
        return hashlib.sha256(self._app_secret.encode()).hexdigest()[:16]

    async def _tenant_token(self, *, force_refresh: bool = False) -> str:
        now = self._clock()
        if not force_refresh and self._token is not None and self._token[1] - now > 120:
            return self._token[0]
        url = f"{self.domain}/open-apis/auth/v3/tenant_access_token/internal"
        try:
            response = await self._client.post(
                url,
                json={"app_id": self.app_id, "app_secret": self._app_secret},
                timeout=TIMEOUT,
            )
            data = response.json()
        except (httpx.HTTPError, ValueError) as error:
            raise FeishuApiError("FEISHU_BOT_AUTH_FAILED") from error
        token = str(data.get("tenant_access_token") or "").strip() if isinstance(data, dict) else ""
        code = data.get("code") if isinstance(data, dict) else None
        if response.status_code != 200 or code != 0 or not token:
            raise FeishuApiError(f"FEISHU_BOT_AUTH_HTTP_{response.status_code}_CODE_{_code(code)}")
        ttl = data.get("expire")
        seconds = (
            int(ttl) if isinstance(ttl, int) and not isinstance(ttl, bool) and ttl > 60 else 7200
        )
        self._token = (token, now + seconds)
        return token

    async def _request(
        self,
        method: str,
        path: str,
        body: dict,
    ) -> dict:
        url = f"{self.domain}{path}"
        for attempt in range(2):
            token = await self._tenant_token(force_refresh=attempt > 0)
            try:
                response = await self._client.request(
                    method,
                    url,
                    headers={"Authorization": f"Bearer {token}"},
                    json=body,
                    timeout=TIMEOUT,
                )
                data = response.json()
            except (httpx.HTTPError, ValueError) as error:
                raise FeishuApiError("FEISHU_BOT_REQUEST_FAILED") from error
            code = data.get("code") if isinstance(data, dict) else None
            if response.status_code == 200 and code == 0:
                payload = data.get("data")
                return payload if isinstance(payload, dict) else {}
            if attempt == 0 and (response.status_code == 401 or code in FEISHU_TOKEN_INVALID_CODES):
                continue
            raise FeishuApiError(f"FEISHU_BOT_HTTP_{response.status_code}_CODE_{_code(code)}")
        raise FeishuApiError("FEISHU_BOT_REQUEST_FAILED")

    async def reply_card(self, message_id: str, card: dict) -> str:
        """回复一条交互卡片消息，返回机器人发出的新 message_id。"""
        data = await self._request(
            "POST",
            f"/open-apis/im/v1/messages/{message_id}/reply",
            {
                "msg_type": "interactive",
                "content": json.dumps(card, ensure_ascii=False),
            },
        )
        return str(data.get("message_id") or "")

    async def reply_text(self, message_id: str, text: str) -> str:
        data = await self._request(
            "POST",
            f"/open-apis/im/v1/messages/{message_id}/reply",
            {
                "msg_type": "text",
                "content": json.dumps({"text": text}, ensure_ascii=False),
            },
        )
        return str(data.get("message_id") or "")

    async def patch_card(self, message_id: str, card: dict) -> None:
        """更新机器人已发出的卡片消息（卡片 14 天内有效）。"""
        await self._request(
            "PATCH",
            f"/open-apis/im/v1/messages/{message_id}",
            {"content": json.dumps(card, ensure_ascii=False)},
        )

    async def upload_image(self, png: bytes, *, filename: str = "kline.png") -> str:
        """上传消息图片到飞书 IM，返回 image_key（供卡片 img 组件使用）。"""
        url = f"{self.domain}/open-apis/im/v1/images"
        for attempt in range(2):
            token = await self._tenant_token(force_refresh=attempt > 0)
            try:
                response = await self._client.post(
                    url,
                    headers={"Authorization": f"Bearer {token}"},
                    data={"image_type": "message"},
                    files={"image": (filename, png, "image/png")},
                    timeout=TIMEOUT,
                )
                data = response.json()
            except (httpx.HTTPError, ValueError) as error:
                raise FeishuApiError("FEISHU_BOT_IMAGE_FAILED") from error
            payload = data.get("data") if isinstance(data, dict) else None
            code = data.get("code") if isinstance(data, dict) else None
            image_key = str(payload.get("image_key") or "") if isinstance(payload, dict) else ""
            if response.status_code == 200 and code == 0 and image_key:
                return image_key
            if attempt == 0 and (response.status_code == 401 or code in FEISHU_TOKEN_INVALID_CODES):
                continue
            raise FeishuApiError(f"FEISHU_BOT_IMAGE_HTTP_{response.status_code}_CODE_{_code(code)}")
        raise FeishuApiError("FEISHU_BOT_IMAGE_FAILED")
