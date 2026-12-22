"""启动自检：把部署时最常见的权限、目录、依赖问题变成可读诊断。

真实部署里踩过的坑，全部在这里转成中文提示：
- 以非 root 运行，但 /data 或 /downloads 的属主不是当前 UID，写入直接 PermissionError；
- 源码目录权限被收成 700，容器内非 root 读不到 app/*.py，Python 抛 ImportError；
- 下载目录不存在，且父目录不可创建。

自检不改变任何业务状态，只在 <dir> 下写一个探针文件后立即删除。
"""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

# 这些目录必须可写，否则应用无法正常工作（配置丢失、文件落不了盘）
FATAL = "fatal"
WARN = "warn"


def _whoami() -> str:
    try:
        uid, gid = os.getuid(), os.getgid()
    except AttributeError:  # pragma: no cover - Windows 上不适用
        return "unknown"
    return f"uid={uid} gid={gid}"


def _perm(path: Path) -> str:
    """返回 `user:group (uid:gid, 0755)` 形式，拿不到用户名就退回数字。"""
    try:
        st = path.stat()
    except OSError as e:
        return f"无法 stat：{e.strerror or e}"
    try:
        import pwd

        user = pwd.getpwuid(st.st_uid).pw_name
    except (ImportError, KeyError):
        user = str(st.st_uid)
    gid = st.st_gid
    try:
        import grp

        group = grp.getgrgid(gid).gr_name
    except (ImportError, KeyError):
        group = str(gid)
    return f"{user}:{group} ({st.st_uid}:{gid}, {oct(st.st_mode & 0o777)})"


def probe_writable(path: Path, label: str, level: str = FATAL) -> dict:
    """建目录 + 写探针文件 + 删除，验证真实的写权限（不只看 mode 位）。"""
    item = {"name": label, "path": str(path), "level": level, "ok": False,
            "detail": "", "owner": ""}
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        item["detail"] = f"目录无法创建或不可进入：{e.strerror or e}"
        item["owner"] = _perm(path.parent) if path.parent.exists() else ""
        return item
    item["owner"] = _perm(path)
    try:
        fd, tmp = tempfile.mkstemp(prefix=".preflight-", dir=str(path))
        os.close(fd)
        os.unlink(tmp)
    except OSError as e:
        item["detail"] = f"目录不可写：{e.strerror or e}"
        return item
    item["ok"] = True
    item["detail"] = "可读写"
    return item


def probe_readable(path: Path, label: str) -> dict:
    """检查 Python 源码是否可读——非 root 运行 + 源码目录 700 时的经典故障。"""
    item = {"name": label, "path": str(path), "level": FATAL, "ok": False,
            "detail": "", "owner": ""}
    target = path / "app" / "main.py"
    if not target.exists():
        item["detail"] = f"缺少 {target}，镜像可能不完整"
        return item
    item["owner"] = _perm(target)
    try:
        with target.open("rb") as fh:
            fh.read(1)
    except OSError as e:
        item["detail"] = f"源码不可读：{e.strerror or e}"
        return item
    item["ok"] = True
    item["detail"] = "可读"
    return item


def probe_space(path: Path, label: str) -> dict:
    item = {"name": label, "path": str(path), "level": WARN, "ok": False,
            "detail": "", "owner": ""}
    try:
        du = shutil.disk_usage(str(path))
    except OSError as e:
        item["detail"] = f"无法读取磁盘信息：{e.strerror or e}"
        return item
    free_mb = du.free / 1048576
    item["ok"] = free_mb >= 512
    item["detail"] = f"可用 {free_mb:.0f}MB / 共 {du.total / 1073741824:.1f}GB"
    item["free"] = du.free
    item["total"] = du.total
    return item


def run(data_dir: Path, download_root: Path, app_root: Path) -> dict:
    checks = [
        probe_writable(data_dir, "数据目录（配置与任务队列）"),
        # 下载目录允许运行中在面板里改，所以只告警不阻断启动
        probe_writable(download_root, "下载目录", WARN),
        probe_readable(app_root, "程序源码"),
    ]
    try:
        checks.append(probe_space(download_root, "下载目录磁盘空间"))
    except OSError:
        pass
    # 数据目录不可写是最致命的：配置存不下，重启后凭据全丢
    fatal_ok = all(c["ok"] for c in checks if c["level"] == FATAL)
    return {"ok": fatal_ok, "checks": checks, "uid": _whoami()}


def _suggest(item: dict) -> str:
    uid = os.getuid() if hasattr(os, "getuid") else 1000
    gid = os.getgid() if hasattr(os, "getgid") else 1001
    lines = [f"  - {item['name']}：{item['detail']}"]
    if item.get("owner"):
        lines.append(f"    当前属主/权限：{item['owner']}")
    cmd = f"chown -R {uid}:{gid} {item['path']} && chmod 775 {item['path']}"
    lines.append(f"    宿主机上执行：{cmd}")
    lines.append("    或改为以目录属主运行：docker compose 里设置 user: \"<你的 UID>:<GID>\"")
    return "\n".join(lines)


def format_report(report: dict) -> str:
    bad = [c for c in report["checks"] if not c["ok"]]
    if not bad:
        return ""
    head = (f"启动自检未通过（当前进程 {report['uid']}）：\n"
            if not report["ok"] else "启动自检有告警：\n")
    body = "\n".join(_suggest(c) for c in bad)
    tail = ""
    if not report["ok"]:
        tail = ("\n提示：数据目录不可写时进程会退出，避免凭据在内存里跑但配置无法落盘。\n"
                "     下载目录不可写时进程继续启动，可在面板「设置」里改成可写目录。\n")
    return head + body + tail
