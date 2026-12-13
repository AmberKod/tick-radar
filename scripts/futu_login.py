"""富途 OpenAPI OAuth 2.1 + PKCE 一键授权；换取并保存 AccessToken。

用法：

    python scripts/futu_login.py
    python scripts/futu_login.py --no-browser          # 无图形界面时只打印授权 URL
    python scripts/futu_login.py --scope "quote:read"  # 默认就是只读行情

流程：注册公共客户端（匿名）→ 生成 PKCE → 浏览器授权 → 本地回调收 code → 换 Token。

三条注意：

1. **只申请只读 scope**。`quote:read` 足够跑行情探针；`trade:write` 会让这份凭据
   具备下单能力，TickRadar 当前是观察版，不需要也不该有。
2. Token 写入 `.local-secrets/futu_token.json`。富途文档明确要求「不要存储在环境变量
   中」，因为环境变量会被子进程、日志和崩溃转储带走。
3. `access_token` 只有 2 小时，`refresh_token` 默认 14 天。14 天后必须重新走一次浏览器
   授权——这正是长期运行的服务端更该用 AppKey 签名的原因，见脚本末尾的提示。
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import secrets
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

REGISTER_URL = "https://webapi.futunn.com/oauth2/register"
AUTHORIZE_URL = "https://webapi.futunn.com/oauth2/authorize/confirm"
TOKEN_URL = "https://webapi.futunn.com/oauth2/token"
DEFAULT_PORT = 60355
DEFAULT_OUT = Path(".local-secrets/futu_token.json")


def pkce_pair() -> tuple[str, str]:
    """返回 (code_verifier, code_challenge)。challenge = BASE64URL(SHA256(verifier))。"""
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def register_client(redirect_uri: str) -> str:
    payload = {
        "redirect_uris": [redirect_uri],
        "token_endpoint_auth_method": "none",
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "client_name": "TickRadar OpenAPI Probe",
    }
    response = httpx.post(REGISTER_URL, json=payload, timeout=20)
    if response.status_code >= 400:
        raise SystemExit(
            f"注册 OAuth 客户端失败：HTTP {response.status_code} {response.text[:200]}"
        )
    client_id = response.json().get("client_id")
    if not client_id:
        raise SystemExit("注册响应缺少 client_id")
    print(f"已注册公共客户端：{client_id}")
    return client_id


class _CallbackHandler(BaseHTTPRequestHandler):
    """只处理一次 GET /callback，把 code/state 交回主线程。"""

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler 约定
        parsed = urlparse(self.path)
        if parsed.path != "/callback":
            self.send_error(404)
            return
        params = parse_qs(parsed.query)
        self.server.result = {  # type: ignore[attr-defined]
            "code": (params.get("code") or [""])[0],
            "state": (params.get("state") or [""])[0],
            "error": (params.get("error") or [""])[0],
        }
        body = "<h2>授权完成，可以关闭此页面并回到终端</h2>".encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        self.server.done.set()  # type: ignore[attr-defined]

    def log_message(self, *args) -> None:
        """静默访问日志，避免把 code 打进终端历史。"""


def wait_for_code(port: int, timeout: int) -> dict:
    server = ThreadingHTTPServer(("127.0.0.1", port), _CallbackHandler)
    server.result = None  # type: ignore[attr-defined]
    server.done = threading.Event()  # type: ignore[attr-defined]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        if not server.done.wait(timeout):  # type: ignore[attr-defined]
            raise SystemExit(f"等待授权超时（{timeout} 秒），请重试")
        return server.result or {}  # type: ignore[attr-defined]
    finally:
        server.shutdown()
        server.server_close()


def exchange_code(client_id: str, code: str, verifier: str, redirect_uri: str) -> dict:
    response = httpx.post(
        TOKEN_URL,
        data={
            "grant_type": "authorization_code",
            "code": code,
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "code_verifier": verifier,
        },
        timeout=20,
    )
    if response.status_code >= 400:
        raise SystemExit(f"换取 Token 失败：HTTP {response.status_code} {response.text[:200]}")
    payload = response.json()
    if not payload.get("access_token"):
        raise SystemExit(f"换取 Token 响应异常：{str(payload)[:200]}")
    return payload


def save(path: Path, client_id: str, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "client_id": client_id,
        "access_token": payload["access_token"],
        "refresh_token": payload.get("refresh_token"),
        "scope": payload.get("scope"),
        "expires_at": int(time.time()) + int(payload.get("expires_in") or 0),
        "obtained_at": int(time.time()),
    }
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        # Windows 上 chmod 语义有限，失败不影响使用，但要如实说明而非静默。
        print("提示：当前文件系统不支持收紧权限，请确认该目录不被他人读取")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--scope", default="quote:read", help="授权页只勾选该范围")
    parser.add_argument("--client-id", default="", help="复用已注册的 client_id")
    parser.add_argument("--no-browser", action="store_true", help="只打印授权 URL")
    parser.add_argument("--timeout", type=int, default=180)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()

    redirect_uri = f"http://localhost:{args.port}/callback"
    client_id = args.client_id.strip() or register_client(redirect_uri)
    verifier, challenge = pkce_pair()
    state = secrets.token_urlsafe(16)
    url = (
        AUTHORIZE_URL
        + "?"
        + urlencode(
            {
                "client_id": client_id,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "redirect_uri": redirect_uri,
                "response_type": "code",
                "state": state,
            }
        )
    )

    print("\n在浏览器中打开以下地址，登录牛牛号并授权：")
    print(f"  {url}\n")
    print(f"授权页只需勾选：{args.scope}（不要勾选交易写权限）")
    if not args.no_browser and not webbrowser.open(url):
        print("（无法自动打开浏览器，请手动复制上面的地址）")

    result = wait_for_code(args.port, args.timeout)
    if result.get("error"):
        raise SystemExit(f"授权被拒绝：{result['error']}")
    if not result.get("code"):
        raise SystemExit("回调里没有 code，授权可能未完成")
    if result.get("state") != state:
        raise SystemExit("state 校验失败，已中止（可能是 CSRF 或回调串了会话）")

    payload = exchange_code(client_id, result["code"], verifier, redirect_uri)
    save(args.out, client_id, payload)
    token = payload["access_token"]
    print(f"\n已保存到 {args.out}")
    print(f"access_token：{token[:8]}…（{len(token)} 位，{payload.get('expires_in')} 秒后过期）")
    print(f"scope：{payload.get('scope')}")
    print("\n下一步验证权限与时效：")
    print(f"  python scripts/probe_futu.py --token-file {args.out}")
    print(
        "\n长期运行提示：access_token 2 小时、refresh_token 默认 14 天。"
        "若要把 TickRadar 接成常驻服务，改用 AppKey 签名（open.futunn.com/dashboard → "
        "AppKey 管理）比反复刷新 Token 更稳。"
    )


if __name__ == "__main__":
    main()
