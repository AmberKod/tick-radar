"""富途 AppKey 密钥对生成与签名演示。

AppKey 走**非对称密钥签名**，不是填一串字符串就完事：创建时要在控制台上传公钥，
本地保存私钥，之后每个请求用私钥签名。所以顺序是「先生成密钥对 → 再上传公钥 → 再创建
AppKey」，反过来做会卡在上传那一步。

用法：

    python scripts/futu_appkey.py --generate
    python scripts/futu_appkey.py --demo

`--generate` 输出公钥 PEM（直接复制到控制台），私钥只落在 `.local-secrets/` 并收紧权限，
**不打印私钥内容**——终端历史、截图和日志都是泄漏渠道。

签名原文由 5 段用换行符连接，即使 query 或 body 为空也要保留空位：

    {timestamp_ms}\\n{METHOD}\\n{path}\\n{query_string}\\n{body_part}

`body_part` 是请求体字节的 SHA256 小写十六进制，无请求体时为空字符串。少一个换行符
就验签失败，而错误信息只会说「鉴权失败」，很难反推到这里。
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import time
from pathlib import Path

DEFAULT_DIR = Path(".local-secrets")
PRIVATE_NAME = "futu_appkey_private.pem"
PUBLIC_NAME = "futu_appkey_public.pem"


def build_signature_text(
    *, timestamp_ms: int, method: str, path: str, query: str = "", body: bytes = b""
) -> bytes:
    """按富途口径拼签名原文；空 query/body 保留空位与换行。"""
    body_part = hashlib.sha256(body).hexdigest() if body else ""
    return f"{timestamp_ms}\n{method.upper()}\n{path}\n{query}\n{body_part}".encode()


def sign_ed25519(private_key, text: bytes) -> str:
    return base64.b64encode(private_key.sign(text)).decode("ascii")


def sign_rsa_sha256(private_key, text: bytes) -> str:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding

    signature = private_key.sign(text, padding.PKCS1v15(), hashes.SHA256())
    return base64.b64encode(signature).decode("ascii")


def generate(out_dir: Path) -> None:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ed25519

    key = ed25519.Ed25519PrivateKey.generate()
    private_pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    public_pem = key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    private_path = out_dir / PRIVATE_NAME
    public_path = out_dir / PUBLIC_NAME
    private_path.write_bytes(private_pem)
    public_path.write_bytes(public_pem)
    try:
        private_path.chmod(0o600)
    except OSError:
        print("提示：当前文件系统不支持收紧权限，请确认该目录不被他人读取")

    print("已在本地生成 Ed25519 密钥对：")
    print(f"  私钥（不要外传）：{private_path}")
    print(f"  公钥（上传用）：  {public_path}\n")
    print("把下面这段完整复制到控制台的「公钥」输入框（含首尾两行）：\n")
    print(public_pem.decode("ascii"))
    print("下一步：")
    print("  1. 打开 https://open.futunn.com/dashboard ，用牛牛号登录")
    print("  2. 控制台 → AppKey 管理 → 创建 AppKey")
    print("  3. 签名算法选 Ed25519，权限只勾行情只读，公钥粘贴上面那段")
    print("  4. 创建后把 AppKey ID 记下来（它相当于用户名，不是密钥）")
    print("\n私钥留在本地即可，任何情况下都不要上传或提交到仓库。")


def demo(out_dir: Path) -> None:
    from cryptography.hazmat.primitives import serialization

    private_path = out_dir / PRIVATE_NAME
    if not private_path.is_file():
        raise SystemExit(f"找不到私钥：{private_path}，请先运行 --generate")
    key = serialization.load_pem_private_key(private_path.read_bytes(), password=None)
    timestamp_ms = int(time.time() * 1000)
    text = build_signature_text(
        timestamp_ms=timestamp_ms,
        method="GET",
        path="/api/v1.0/quote/trading-days",
        query="market=HK&start=2026-12-01&end=2026-12-31",
    )
    signature = sign_ed25519(key, text)
    print("示例请求签名（仅用于确认私钥可用，不会真的发出请求）：\n")
    print("  签名原文：")
    for line in text.decode().split("\n"):
        print(f"    {line!r}")
    print(f"\n  X-Timestamp: {timestamp_ms}")
    print(f"  Authorization: {signature}")
    print("\n调用时四个头都要带：X-Api-Key / X-Timestamp / X-Nonce / Authorization")
    print("其中 Authorization 填签名本身，**不要加 Bearer 前缀**。")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--generate", action="store_true", help="生成 Ed25519 密钥对")
    parser.add_argument("--demo", action="store_true", help="用已有私钥演示签名")
    parser.add_argument("--out", type=Path, default=DEFAULT_DIR)
    args = parser.parse_args()
    if args.generate:
        generate(args.out)
    elif args.demo:
        demo(args.out)
    else:
        parser.error("请指定 --generate 或 --demo")


if __name__ == "__main__":
    main()
