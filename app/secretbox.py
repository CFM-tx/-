"""配置里的敏感字段落盘加密（AES-256-GCM）。

密钥单独放在 /data/.config_key（600），config.json 只保存密文。
这样只拷走 config.json 或只看到备份内容，拿不到授权串与邮箱 Cookie。
注意：能同时读到 .config_key 的 root 仍可解密，这是自托管场景的能力边界。
"""

from __future__ import annotations

import base64
import os
import secrets
import sys
from pathlib import Path

from Crypto.Cipher import AES

PREFIX = "enc:v1:"


def _key(path: Path) -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        raw = path.read_bytes()
        if len(raw) == 32:
            return raw
        raise ValueError("密钥文件长度不对")
    key = secrets.token_bytes(32)
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(key)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    return key


def encrypt(value: str, key_path: Path) -> str:
    value = str(value or "")
    if not value or value.startswith(PREFIX):
        return value
    key = _key(key_path)
    nonce = secrets.token_bytes(12)
    cipher = AES.new(key, AES.MODE_GCM, nonce=nonce)
    ct, tag = cipher.encrypt_and_digest(value.encode("utf-8"))
    blob = base64.urlsafe_b64encode(nonce + tag + ct).decode("ascii")
    return PREFIX + blob


def decrypt(value: str, key_path: Path) -> str:
    value = str(value or "")
    if not value.startswith(PREFIX):
        return value
    try:
        raw = base64.urlsafe_b64decode(value[len(PREFIX):])
        key = _key(key_path)
        cipher = AES.new(key, AES.MODE_GCM, nonce=raw[:12])
        # 落盘布局是 nonce | tag | ciphertext，decrypt_and_verify 参数顺序是 (密文, tag)
        return cipher.decrypt_and_verify(raw[28:], raw[12:28]).decode("utf-8")
    except Exception as e:  # noqa: BLE001
        print(f"[启动] 配置字段解密失败（密钥是否丢失？）：{e}", file=sys.stderr, flush=True)
        return ""
