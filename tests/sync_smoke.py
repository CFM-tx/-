"""同步任务冒烟：目录解析、递归扫描、增量下载、二次运行不重复、启停与删除。"""

import hashlib
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from http.server import ThreadingHTTPServer

import e2e_local as h

import app.yun139 as y

tmp = Path(tempfile.mkdtemp(prefix="yun139-sync-"))
os.environ["DATA_DIR"] = str(tmp / "data")
os.environ["DOWNLOAD_ROOT"] = str(tmp / "dl")
Path(os.environ["DATA_DIR"]).mkdir(parents=True)
Path(os.environ["DOWNLOAD_ROOT"]).mkdir(parents=True)

src = tmp / "root.bin"
src.write_bytes(os.urandom(1024 * 1024))
sub = tmp / "inside.bin"
sub.write_bytes(os.urandom(256 * 1024))

rs = ThreadingHTTPServer(("127.0.0.1", 0), h.RangeHandler)
h.RangeHandler.file_path = str(src)
rport = h.start(rs)


class SubRange(h.RangeHandler):
    file_path = str(sub)


rs2 = ThreadingHTTPServer(("127.0.0.1", 0), SubRange)
r2port = h.start(rs2)

fs = ThreadingHTTPServer(("127.0.0.1", 0), h.Fake139)
fport = h.start(fs)
h.Fake139.state = {
    "base": f"http://127.0.0.1:{fport}",
    "range_url": f"http://127.0.0.1:{rport}/root.bin",
    "share_url": f"http://127.0.0.1:{rport}/share.bin",
    "size": src.stat().st_size,
    "dir_items": {"d1": [
        {"fileId": "f3", "name": "inside.bin", "size": sub.stat().st_size, "type": "file",
         "updatedAt": "2026-12-01T10:00:00+08:00"},
    ]},
    "urls": {"f3": f"http://127.0.0.1:{r2port}/inside.bin"},
}
y.ROUTE_URL = f"http://127.0.0.1:{fport}/user/route/qryRoutePolicy"
y.SHARE_BASE = f"http://127.0.0.1:{fport}/yun-share"
y.SSO_ARTIFACT = f"http://127.0.0.1:{fport}/setting/s"
y.SSO_LOGIN = f"http://127.0.0.1:{fport}/user/thirdlogin"
y.REFRESH_URL = f"http://127.0.0.1:{fport}/tellin/authTokenRefresh.do"

from fastapi.testclient import TestClient

from app.main import app


def md5(path: Path) -> str:
    return hashlib.md5(path.read_bytes()).hexdigest()


def wait_sync(c: TestClient, sid: str, timeout: float = 20.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        row = next(x for x in c.get("/api/syncs").json() if x["id"] == sid)
        if row["status"] != "syncing":
            return row
        time.sleep(0.2)
    raise AssertionError("同步超时")


def wait_tasks(c: TestClient, timeout: float = 15.0) -> list[dict]:
    deadline = time.time() + timeout
    while time.time() < deadline:
        rows = c.get("/api/tasks").json()
        if rows and all(t["status"] in ("completed", "failed", "skipped", "canceled") for t in rows):
            return rows
        time.sleep(0.2)
    raise AssertionError("下载任务未结束")


with TestClient(app) as c:
    r = c.post("/api/setup", json={"mode": "authorization",
                                   "authorization": "Basic " + h.make_auth(days=1),
                                   "download_root": str(tmp / "dl")})
    assert r.status_code == 200, r.text

    r = c.post("/api/syncs", json={"name": "根目录同步", "remote_path": "/", "local_dir": "../同步测试"})
    assert r.status_code == 200, r.text
    row = r.json()
    assert row["remote_path"] == "/" and row["local_dir"] == "同步测试", row
    c.delete(f"/api/syncs/{row['id']}")

    r = c.post("/api/syncs", json={"name": "子目录同步", "remote_path": "/sub",
                                   "local_dir": "同步测试", "interval_min": 60,
                                   "max_per_run": 10, "enabled": True})
    assert r.status_code == 200, r.text
    row = r.json()
    sid = row["id"]
    assert row["folder_id"] == "d1" and row["remote_path"] == "/sub", row
    state_file = Path(os.environ["DATA_DIR"]) / "syncs.json"
    assert state_file.exists() and oct(state_file.stat().st_mode & 0o777) == "0o600"
    assert json.loads(state_file.read_text())["tasks"][0]["id"] == sid
    print("[OK] 网盘目录解析、路径清理与 600 持久化")

    r = c.post("/api/syncs", json={"remote_path": "/不存在", "local_dir": "x"})
    assert r.status_code == 400 and "找不到" in r.text, r.text
    print("[OK] 不存在的网盘目录返回 400")

    r = c.post(f"/api/syncs/{sid}/run")
    assert r.status_code == 200 and r.json()["status"] == "syncing", r.text
    row = wait_sync(c, sid)
    assert row["status"] == "ok", row
    assert row["last_new"] == 1 and row["last_scanned"] == 1, row
    print("[OK] 首次同步新建 1 个下载任务")

    tasks = wait_tasks(c)
    assert len(tasks) == 1 and tasks[0]["status"] == "completed", tasks
    dest = Path(tasks[0]["dest"])
    assert dest == tmp / "dl" / "同步测试" / "inside.bin", dest
    assert dest.exists() and md5(dest) == md5(sub)
    print("[OK] 同步文件落盘且 MD5 一致")

    before = len(tasks)
    r = c.post(f"/api/syncs/{sid}/run")
    assert r.status_code == 200
    row = wait_sync(c, sid)
    assert row["status"] == "ok" and row["last_new"] == 0 and row["last_exists"] == 1, row
    assert len(c.get("/api/tasks").json()) == before
    print("[OK] 二次同步跳过已存在文件，不产生重复任务")

    dest.write_bytes(b"local change, must not overwrite")
    r = c.post(f"/api/syncs/{sid}/run")
    assert r.status_code == 200
    row = wait_sync(c, sid)
    assert row["status"] == "ok" and row["last_changed"] == 1, row
    assert row["last_new"] == 0 and row["last_exists"] == 0, row
    assert dest.read_bytes() == b"local change, must not overwrite"
    print("[OK] 大小不一致只记录，不覆盖本地文件")

    r = c.patch(f"/api/syncs/{sid}", json={"enabled": False, "interval_min": 120})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "disabled" and r.json()["interval_min"] == 120
    print("[OK] 停用与修改间隔")

    r = c.delete(f"/api/syncs/{sid}")
    assert r.status_code == 200
    assert c.get("/api/syncs").json() == []
    assert c.delete(f"/api/syncs/{sid}").status_code == 404
    print("[OK] 删除同步任务")

print("\n同步任务测试全部通过，临时目录：", tmp)
