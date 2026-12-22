"""面板访问令牌：可启用/停用，配置落在 /data/access_token_settings.json。

优先级：
1. `/data/access_token_settings.json`（面板开关，enabled=false 时面板开放）
2. `/data/panel_auth.json`（v2.0.1 的旧密码文件，兼容）
3. `PANEL_PASSWORD_FILE` / `PANEL_PASSWORD`（部署初始值）

令牌只存 PBKDF2 派生值，不落明文；配置文件权限 600。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import sys
from pathlib import Path

from . import config as cfgmod

ITERATIONS = 200_000
ALGO = "pbkdf2_sha256"
MAX_LEN = 200

_state: dict = {"stored": None, "plain": "", "settings": None}
_loaded = False


def settings_path() -> Path:
    return cfgmod.DATA_DIR / "access_token_settings.json"


def legacy_path() -> Path:
    return cfgmod.DATA_DIR / "panel_auth.json"


def _load_plain() -> str:
    pw = os.environ.get("PANEL_PASSWORD", "").strip()
    if pw:
        return pw
    secret = os.environ.get("PANEL_PASSWORD_FILE", "").strip()
    if secret:
        try:
            return Path(secret).read_text("utf-8").strip()
        except OSError as e:
            print(f"[启动] 读取 PANEL_PASSWORD_FILE 失败：{e}", file=sys.stderr, flush=True)
    return ""


def _valid_hash(data: dict) -> bool:
    if data.get("algo") != ALGO:
        raise ValueError("未知算法")
    int(data["iter"])
    base64.b64decode(data["salt"])
    base64.b64decode(data["hash"])
    return True


def _read_hash(path: Path, label: str) -> dict | None:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text("utf-8"))
        _valid_hash(data)
        return data
    except (OSError, ValueError, KeyError, TypeError) as e:
        print(f"[启动] 读取{label}失败，忽略：{e}", file=sys.stderr, flush=True)
        return None


def _read_settings() -> dict | None:
    path = settings_path()
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text("utf-8"))
        if not isinstance(data.get("enabled"), bool):
            raise TypeError("enabled 必须是布尔值")
        if data.get("hash"):
            _valid_hash(data)
        return data
    except (OSError, ValueError, KeyError, TypeError) as e:
        print(f"[启动] 读取访问令牌设置失败，忽略：{e}", file=sys.stderr, flush=True)
        return None


def init() -> None:
    global _loaded
    if _loaded:
        return
    _state["plain"] = _load_plain()
    _state["stored"] = _read_hash(legacy_path(), "旧面板密码文件")
    _state["settings"] = _read_settings()
    _loaded = True


def enabled() -> bool:
    """访问令牌验证是否启用；设置文件里的 enabled 优先。"""
    init()
    settings = _state["settings"]
    if settings:
        return bool(settings["enabled"])
    return bool(_state["stored"] or _state["plain"])


def source() -> str:
    init()
    settings = _state["settings"]
    if settings:
        return "settings" if settings["enabled"] else "settings-disabled"
    if _state["stored"]:
        return "file"
    if _state["plain"]:
        return "env"
    return "none"


def active_hash() -> dict | None:
    init()
    settings = _state["settings"]
    if settings and settings.get("hash"):
        return settings
    return _state["stored"]


def _check(data: dict, provided: str) -> bool:
    salt = base64.b64decode(data["salt"])
    expected = base64.b64decode(data["hash"])
    calc = hashlib.pbkdf2_hmac("sha256", provided.encode("utf-8"), salt, int(data["iter"]))
    return hmac.compare_digest(calc, expected)


def verify(provided: str) -> bool:
    init()
    provided = str(provided or "")
    if len(provided) > MAX_LEN:
        return False
    if not enabled():
        return True
    data = active_hash()
    if data:
        return _check(data, provided)
    if _state["plain"]:
        return hmac.compare_digest(provided, _state["plain"])
    # 启用了验证却没有任何令牌，属于坏配置：宁可锁死，也不放行
    return False


def _hash_token(token: str) -> dict:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", token.encode("utf-8"), salt, ITERATIONS)
    return {
        "algo": ALGO,
        "iter": ITERATIONS,
        "salt": base64.b64encode(salt).decode("ascii"),
        "hash": base64.b64encode(dk).decode("ascii"),
    }


def _write_settings(enabled_flag: bool, token: str = "") -> None:
    global _loaded
    current = _state["settings"] or {}
    if token:
        if not (8 <= len(token) <= MAX_LEN):
            raise ValueError("访问令牌长度需要 8–200 位")
        data = {"enabled": enabled_flag, **_hash_token(token)}
    else:
        data = {"enabled": enabled_flag}
        if current.get("hash"):
            data.update({k: current[k] for k in ("algo", "iter", "salt", "hash")})
        elif _state["stored"]:
            data.update(_state["stored"])
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data), "utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    _state["settings"] = data
    _loaded = True


def set_enabled(enabled_flag: bool, token: str = "", current_token: str = "") -> None:
    """启用/停用访问令牌。

    - 启用：token 为新的访问令牌；留空则沿用旧密码/环境变量（若存在）。
    - 停用：当前处于启用状态时，必须提供正确的 current_token。
    """
    init()
    was_enabled = enabled()
    if was_enabled and not verify(current_token):
        raise PermissionError("当前访问令牌不正确")
    # 已停用时再次停用是幂等的，无需校验
    if enabled_flag and not token and not active_hash() and not _state["plain"]:
        raise ValueError("启用验证需要设置访问令牌（至少 8 位）")
    _write_settings(bool(enabled_flag), token)


def set_password(new_password: str) -> None:
    """兼容旧接口：等价于启用验证并写入新令牌。"""
    init()
    if not (8 <= len(new_password) <= MAX_LEN):
        raise ValueError("密码长度需要 8–200 位")
    _write_settings(True, new_password)
