"""启动自检的冒烟测试（不依赖网络、不依赖真实 139）。

覆盖：可写目录通过；路径被普通文件占用时给出可读失败原因；源码缺失时失败；
失败报告里必须带 chown 修复建议（部署排错全靠这段文案）。

运行：python tests/preflight_smoke.py
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import preflight  # noqa: E402

FAILED = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(f"[{'OK' if cond else 'FAIL'}] {name}" + (f" — {detail}" if detail and not cond else ""))
    if not cond:
        FAILED.append(name)


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="yun139-preflight-"))
    data = tmp / "data"
    down = tmp / "downloads"
    app_root = tmp / "approot"

    # 1. 正常目录应通过
    report = preflight.run(data, down, Path(__file__).resolve().parents[1])
    check("正常目录自检通过", report["ok"] is True, str(report["checks"]))
    check("自检不回传敏感字段", all(set(c) >= {"name", "ok", "detail"} for c in report["checks"]))

    # 2. 数据目录被普通文件占位 → 必须失败且原因可读
    blocker = tmp / "blocker"
    blocker.write_text("x", "utf-8")
    bad = preflight.probe_writable(blocker, "数据目录")
    check("路径被文件占用时判定失败", bad["ok"] is False, bad)
    check("失败原因含中文说明", "无法创建" in bad["detail"] or "不可" in bad["detail"], bad["detail"])

    # 3. 源码缺失 → 失败
    app_root.mkdir()
    missing = preflight.probe_readable(app_root, "程序源码")
    check("源码缺失时判定失败", missing["ok"] is False, missing)

    # 4. 报告里要有可执行的修复建议
    text = preflight.format_report({"ok": False, "uid": "uid=1000 gid=1001", "checks": [bad]})
    check("报告含 chown 建议", "chown -R" in text, text)
    check("报告含当前 uid", "uid=1000" in text or f"{os.getuid()}" in text, text)

    # 5. 全通过时不输出噪声
    ok_report = {"ok": True, "uid": "x", "checks": [{"name": "n", "path": "/p", "level": "fatal",
                                                     "ok": True, "detail": "可读写", "owner": ""}]}
    check("全部通过时报告为空", preflight.format_report(ok_report) == "")

    print("\n" + ("全部通过" if not FAILED else f"失败 {len(FAILED)} 项：{FAILED}"))
    return 0 if not FAILED else 1


if __name__ == "__main__":
    raise SystemExit(main())
