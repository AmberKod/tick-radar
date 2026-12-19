"""系统设置密文存储：AES-GCM 加解密与密钥文件管理。

密钥文件由 API 与 Worker 通过共享卷访问；每个设置项使用独立 AAD，防止密文被搬移到其他设置项。
"""

from __future__ import annotations

import os
import secrets
import tempfile
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from cross_market.shared.exceptions import AppError

KEY_BYTES = 32


def _key(path_value: str) -> bytes:
    path = Path(path_value)
    try:
        # 快路径：密钥文件已存在时直接只读加载，避免每次加解密做临时文件 + fsync + os.link。
        if path.is_file():
            raw = path.read_bytes()
        else:
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            os.chmod(path.parent, 0o700)
            # 用同目录临时文件 + 排他硬链接发布，API 与 Worker 并发首次启动也不会读到半个密钥。
            descriptor, temp_name = tempfile.mkstemp(prefix=".settings-key-", dir=path.parent)
            temp = Path(temp_name)
            try:
                os.chmod(temp, 0o600)
                with os.fdopen(descriptor, "wb") as stream:
                    stream.write(secrets.token_bytes(KEY_BYTES))
                    stream.flush()
                    os.fsync(stream.fileno())
                try:
                    os.link(temp, path)
                except FileExistsError:
                    pass
            finally:
                temp.unlink(missing_ok=True)
            raw = path.read_bytes()
    except OSError as error:
        raise AppError(503, "SYSTEM_SETTINGS_KEY_UNAVAILABLE", "系统配置加密密钥不可用") from error
    if len(raw) != KEY_BYTES:
        raise AppError(503, "SYSTEM_SETTINGS_KEY_INVALID", "系统配置加密密钥无效")
    return raw


def encrypt_secret(key_file: str, plaintext: str, aad: bytes) -> str:
    nonce = secrets.token_bytes(12)
    return AESGCM(_key(key_file)).encrypt(nonce, plaintext.encode(), aad).hex() + "." + nonce.hex()


def decrypt_secret(key_file: str, value: str, aad: bytes) -> str:
    try:
        ciphertext, nonce = value.split(".", 1)
        plaintext = AESGCM(_key(key_file)).decrypt(
            bytes.fromhex(nonce), bytes.fromhex(ciphertext), aad
        )
        return plaintext.decode()
    except Exception as error:
        raise AppError(
            503, "SYSTEM_SETTINGS_DECRYPT_FAILED", "系统配置无法解密，请重新保存配置"
        ) from error
