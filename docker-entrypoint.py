#!/usr/bin/env python3
"""容器入口：按需降权，并统一处理监听端口与反代真实 IP。

真实部署有两个诉求：
1. 群晖/飞牛/Unraid 习惯用 PUID/PGID 指定落盘属主，而不是让 compose 写 user:；
2. 面板挂在 nginx / frp 反代后面，uvicorn 要信任 X-Forwarded-For 才能记录真实来源。

这里不做任何目录 chown——批量改属主风险太大，权限不对时由启动自检给出具体命令。
"""

from __future__ import annotations

import os
import sys


def _ensure_passwd(uid: int, gid: int) -> None:
    """写一条 /etc/passwd 记录，让容器内 id / ps 显示成 normal user（失败忽略）。"""
    name = "app"
    try:
        import grp
        import pwd

        try:
            pwd.getpwuid(uid)
            return
        except KeyError:
            pass
        try:
            grp.getgrgid(gid)
        except KeyError:
            with open("/etc/group", "a", encoding="utf-8") as fh:
                fh.write(f"{name}:x:{gid}:\n")
        with open("/etc/passwd", "a", encoding="utf-8") as fh:
            fh.write(f"{name}:x:{uid}:{gid}:app:/data:/sbin/nologin\n")
    except OSError:
        pass


def drop_privileges() -> None:
    puid = (os.environ.get("PUID") or "").strip()
    pgid = (os.environ.get("PGID") or "").strip()
    if os.geteuid() != 0:
        # 已经是非 root（compose 里写了 user:），PUID/PGID 无意义，直接启动
        if puid:
            print("[入口] 当前已是非 root 启动，忽略 PUID/PGID", file=sys.stderr, flush=True)
        return
    if not puid:
        print("[入口] 提示：以 root 运行且未设置 PUID/PGID。"
              "下载文件将属于 root，建议设置 PUID/PGID 或在 compose 里写 user:",
              file=sys.stderr, flush=True)
        return
    try:
        uid = int(puid)
        gid = int(pgid or puid)
    except ValueError:
        print(f"[入口] PUID/PGID 必须是数字，收到 PUID={puid!r} PGID={pgid!r}",
              file=sys.stderr, flush=True)
        raise SystemExit(2)
    _ensure_passwd(uid, gid)
    os.setgroups([])
    os.setgid(gid)
    os.setuid(uid)
    if os.getuid() != uid or os.getgid() != gid:  # pragma: no cover
        print("[入口] 降权失败，仍以 root 运行", file=sys.stderr, flush=True)
        raise SystemExit(2)
    print(f"[入口] 已降权到 uid={uid} gid={gid}", flush=True)


def main() -> None:
    drop_privileges()
    port = (os.environ.get("PORT") or "8500").strip()
    forwarded = (os.environ.get("FORWARDED_ALLOW_IPS") or "127.0.0.1").strip()
    cmd = [
        "uvicorn",
        "app.main:app",
        "--host", "0.0.0.0",
        "--port", port,
        "--proxy-headers",
        "--forwarded-allow-ips", forwarded,
        "--no-server-header",
    ]
    # 允许 CMD 追加参数覆盖上面的默认值（后写的同名参数生效）
    cmd.extend(sys.argv[1:])
    os.execvp(cmd[0], cmd)


if __name__ == "__main__":
    main()
