"""配置读写：集中在 /data/config.json，容器重启后保留。"""

import json
import os
import threading
from pathlib import Path

from . import secretbox

DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))
CONFIG_PATH = DATA_DIR / "config.json"
KEY_PATH = DATA_DIR / ".config_key"

SECRET_KEYS = ("authorization", "mail_cookies")

DEFAULTS = {
    # 139 授权串：Basic 后面那段 base64（不含 Basic）
    "authorization": "",
    # 邮箱 Cookie（mail.10086.cn），用于快速登录换取授权串
    "mail_cookies": "",
    # 手机号，配合邮箱 Cookie / 后续密码登录
    "username": "",
    # 下载落盘目录
    "download_root": "/downloads",
    # 同时下载任务数
    "max_tasks": 2,
    # 单个任务的分段线程数
    "threads": 8,
    # 新建任务后是否自动开始
    "auto_start": True,
    # 同名文件：rename 自动改名 / overwrite 覆盖 / skip 跳过并停住
    "name_conflict": "rename",
    # 下载完成/失败时发浏览器通知（需前端授权）
    "notify_browser": False,
    # 磁盘至少保留多少 GB
    "reserve_gb": 1,
    # 所有任务共享的总限速，MB/s，0 表示不限
    "speed_limit_mbps": 0.0,
    # 网络错误后的重试次数与间隔（秒）
    "retry_count": 3,
    "retry_interval": 30,
    # 已完成/失败等终结任务最多保留多少条，0 表示不限制
    "max_history": 200,
    # 新建同步任务时的默认值
    "sync_interval_min": 60,
    "sync_max_per_run": 50,
    "sync_local_dir": "139同步",
}

_lock = threading.RLock()


def load() -> dict:
    with _lock:
        cfg = dict(DEFAULTS)
        plain = False
        broken = False
        if CONFIG_PATH.exists():
            try:
                stored = json.loads(CONFIG_PATH.read_text("utf-8"))
                if isinstance(stored, dict):
                    cfg.update({k: v for k, v in stored.items() if k in DEFAULTS or k == "recent_shares"})
                    for key in SECRET_KEYS:
                        if cfg.get(key):
                            if not str(cfg[key]).startswith(secretbox.PREFIX):
                                plain = True
                            cfg[key] = secretbox.decrypt(cfg[key], KEY_PATH)
                            if not cfg[key]:
                                broken = True
            except (json.JSONDecodeError, OSError):
                pass
        if plain and not broken:
            # v2.0.x 的 config.json 是明文，升级后首次加载就地加密
            save(cfg)
        for key, env in (("authorization", "YUN139_AUTHORIZATION"),
                         ("mail_cookies", "YUN139_MAIL_COOKIES"),
                         ("username", "YUN139_USERNAME"),
                         ("download_root", "DOWNLOAD_ROOT")):
            if os.environ.get(env):
                cfg[key] = os.environ[env]
        for key, env in (("max_tasks", "MAX_TASKS"), ("threads", "THREADS")):
            if os.environ.get(env):
                try:
                    cfg[key] = max(1, int(os.environ[env]))
                except ValueError:
                    pass
        cfg.setdefault("recent_shares", [])
        return cfg


def save(cfg: dict) -> None:
    with _lock:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        clean = {k: cfg.get(k, DEFAULTS[k]) for k in DEFAULTS}
        clean["recent_shares"] = cfg.get("recent_shares") or []
        for key in SECRET_KEYS:
            clean[key] = secretbox.encrypt(clean[key], KEY_PATH)
        tmp = CONFIG_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(clean, ensure_ascii=False, indent=2), "utf-8")
        # 里面有授权串和邮箱 Cookie，权限收到 600
        os.chmod(tmp, 0o600)
        os.replace(tmp, CONFIG_PATH)
