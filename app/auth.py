"""面板访问密码：环境变量 / 文件作为初始值，面板里改过的密码落到 /data。

优先级：`/data/panel_auth.json`（面板修改） > PANEL_PASSWORD_FILE > PANEL_PASSWORD。
密码只存 PBKDF2 派生值，不落明文；文件权限 600。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
from pathlib import Path

from . import config as cfgmod

ITERATIONS = 200_000
ALGO = "pbkdf2_sha256"
MAX_LEN = 200

_state: dict = {"plain": "", "stored": None}
_loaded = False


def state_path() -> Path:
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
            print(f"[启动] 读取 PANEL_PASSWORD_FILE 失败：{e}", file=__import__("sys").stderr, flush=True)
    return ""


def _read_stored() -> dict | None:
    path = state_path()
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text("utf-8"))
        if data.get("algo") != ALGO:
            raise ValueError("未知算法")
        int(data["iter"])
        base64.b64decode(data["salt"])
        base64.b64decode(data["hash"])
        return data
    except (OSError, ValueError, KeyError, TypeError) as e:
        print(f"[启动] 读取面板密码文件失败，忽略：{e}", file=__import__("sys").stderr, flush=True)
        return None


def init() -> None:
    global _loaded
    if _loaded:
        return
    _state["plain"] = _load_plain()
    _state["stored"] = _read_stored()
    _loaded = True


def enabled() -> bool:
    init()
    return bool(_state["stored"] or _state["plain"])


def source() -> str:
    init()
    if _state["stored"]:
        return "file"
    if _state["plain"]:
        return "env"
    return "none"


def verify(provided: str) -> bool:
    init()
    provided = str(provided or "")
    if len(provided) > MAX_LEN:
        return False
    stored = _state["stored"]
    if stored:
        salt = base64.b64decode(stored["salt"])
        expected = base64.b64decode(stored["hash"])
        calc = hashlib.pbkdf2_hmac("sha256", provided.encode("utf-8"),
                                   salt, int(stored["iter"]))
        return hmac.compare_digest(calc, expected)
    if _state["plain"]:
        return hmac.compare_digest(provided, _state["plain"])
    return True  # 未设置密码时面板本来就是开放的


def set_password(new_password: str) -> None:
    global _loaded
    new_password = str(new_password or "")
    if not (8 <= len(new_password) <= MAX_LEN):
        raise ValueError("密码长度需要 8–200 位")
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", new_password.encode("utf-8"), salt, ITERATIONS)
    data = {
        "algo": ALGO,
        "iter": ITERATIONS,
        "salt": base64.b64encode(salt).decode("ascii"),
        "hash": base64.b64encode(dk).decode("ascii"),
    }
    path = state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data), "utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    _state["stored"] = data
    _state["plain"] = ""
    _loaded = True
