"""面板 API 冒烟：登录 → 浏览 → 建任务 → 完成 → 分享解析 → 状态。"""

import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from http.server import ThreadingHTTPServer  # noqa: E402

import e2e_local as h  # 复用 e2e 里的 Fake139 / RangeHandler
import app.yun139 as y  # noqa: E402

tmp = Path(tempfile.mkdtemp(prefix="yun139-api-"))
os.environ["DATA_DIR"] = str(tmp / "data")
os.environ["DOWNLOAD_ROOT"] = str(tmp / "dl")
Path(os.environ["DATA_DIR"]).mkdir(parents=True)
Path(os.environ["DOWNLOAD_ROOT"]).mkdir(parents=True)

src = tmp / "source.bin"
src.write_bytes(os.urandom(16 * 1024 * 1024))
share_src = tmp / "share.bin"
share_src.write_bytes(os.urandom(512 * 1024))

rs = ThreadingHTTPServer(("127.0.0.1", 0), h.RangeHandler)
h.RangeHandler.file_path = str(src)
rport = h.start(rs)
class ShareRange(h.RangeHandler):
    file_path = str(share_src)

rs2 = ThreadingHTTPServer(("127.0.0.1", 0), ShareRange)
r2port = h.start(rs2)

fs = ThreadingHTTPServer(("127.0.0.1", 0), h.Fake139)
fport = h.start(fs)
h.Fake139.state = {
    "base": f"http://127.0.0.1:{fport}",
    "range_url": f"http://127.0.0.1:{rport}/movie.bin",
    "share_url": f"http://127.0.0.1:{r2port}/share.bin",
    "size": src.stat().st_size,
}
y.ROUTE_URL = f"http://127.0.0.1:{fport}/user/route/qryRoutePolicy"
y.SHARE_BASE = f"http://127.0.0.1:{fport}/yun-share"
y.SSO_ARTIFACT = f"http://127.0.0.1:{fport}/setting/s"
y.SSO_LOGIN = f"http://127.0.0.1:{fport}/user/thirdlogin"
y.REFRESH_URL = f"http://127.0.0.1:{fport}/tellin/authTokenRefresh.do"

# v2.0.x 的明文配置应在首次加载时就地加密，且凭据可正常读出
legacy_cfg = Path(os.environ["DATA_DIR"], "config.json")
legacy_cfg.write_text(json.dumps({"authorization": "Basic legacy-plain",
                                  "mail_cookies": "Os_Sso_Sid=a; RMKEY=b"}), "utf-8")
from app import config as cfgmod
assert cfgmod.load()["authorization"] == "Basic legacy-plain"
migrated = json.loads(legacy_cfg.read_text("utf-8"))
assert migrated["authorization"].startswith("enc:v1:")
assert migrated["mail_cookies"].startswith("enc:v1:")
print("[OK] 旧明文配置首次加载自动加密")

from fastapi.testclient import TestClient  # noqa: E402

from app.main import PWD_RE, app, parse_share_link  # noqa: E402

assert parse_share_link("https://yun.139.com/w/#/share/aBc123?x=1") == "aBc123"
assert parse_share_link("aBc123") == "aBc123"
# 2026 年起分享页改用 shareweb：#/w/i/<id>
assert parse_share_link("https://yun.139.com/shareweb/#/w/i/2zwSfH60DB9az") == "2zwSfH60DB9az"
assert parse_share_link("https://yun.139.com/w/#/w/i/2zwSfH60DB9az?pwd=ijfb") == "2zwSfH60DB9az"
assert PWD_RE.search("https://yun.139.com/shareweb/#/w/i/2zwSfH60DB9az?pwd=ijfb").group(1) == "ijfb"
assert parse_share_link("https://example.com/not-a-share") == ""
print("[OK] 分享链接解析（含 shareweb 新格式与提取码）")
assert y.Yun139Client.normalize_mail_cookies(
    "https://appmail.mail.10086.cn/x?sid=abc123&RMKEY=key456") == "Os_Sso_Sid=abc123; RMKEY=key456"
assert y.Yun139Client.normalize_mail_cookies("Os_Sso_Sid=a; RMKEY=b; other=1") == "Os_Sso_Sid=a; RMKEY=b; other=1"
print("[OK] 登录 URL 可还原 Cookie")

with TestClient(app) as c:
    r = c.get("/api/config")
    assert r.status_code == 200, r.text
    cfg = r.json()
    assert cfg["name_conflict"] == "rename"
    assert cfg["reserve_gb"] == 1
    assert cfg["speed_limit_mbps"] == 0
    assert cfg["retry_count"] == 3 and cfg["retry_interval"] == 30
    assert cfg["access_token_enabled"] is False
    assert cfg["sync_interval_min"] == 60 and cfg["sync_max_per_run"] == 50
    assert cfg["sync_local_dir"] == "139同步"
    print("[OK] GET /api/config（下载 / 同步默认字段）")

    r = c.post("/api/config", json={"sync_interval_min": 45, "sync_max_per_run": 12,
                                    "sync_local_dir": "../同步/测试"})
    assert r.json().get("ok") is True, r.text
    cfg = c.get("/api/config").json()
    assert cfg["sync_interval_min"] == 45 and cfg["sync_max_per_run"] == 12
    assert cfg["sync_local_dir"] == "同步/测试", cfg["sync_local_dir"]
    print("[OK] 同步默认参数保存，路径清理 ../")

    r = c.post("/api/setup", json={"mode": "authorization", "authorization": "Basic " + h.make_auth(days=1),
                                   "download_root": str(tmp / "dl")})
    data = r.json()
    assert data.get("ok") is True, data
    print("[OK] 授权串登录（含 Basic 前缀），根目录项目数:", data["root_items"])
    stored = json.loads(Path(os.environ["DATA_DIR"], "config.json").read_text())
    assert stored["download_root"] == str(tmp / "dl"), stored["download_root"]
    assert stored["authorization"].startswith("enc:v1:"), "授权串应加密落盘"
    raw_cfg = Path(os.environ["DATA_DIR"], "config.json").read_text()
    assert "Basic " not in raw_cfg and h.make_auth(days=1) not in raw_cfg
    key_path = Path(os.environ["DATA_DIR"], ".config_key")
    assert key_path.exists() and oct(key_path.stat().st_mode & 0o777) == "0o600"
    print("[OK] 授权串加密落盘，密钥单独 600")
    print("[OK] 续期回写没有重置配置")

    r = c.post("/api/setup", json={"mode": "authorization", "authorization": ""})
    assert r.json().get("ok") is True, r.text
    print("[OK] 凭据留空时沿用已保存授权串")

    time.sleep(0.5)
    r = c.get("/api/browse?id=root")
    items = r.json()["items"]
    assert any(i["name"] == "movie.bin" for i in items), items
    print("[OK] 浏览个人云根目录，", len(items), "项")

    r = c.post("/api/tasks", json={"files": [
        {"file_id": "f1", "name": "movie.bin", "size": src.stat().st_size}],
        "dest_dir": "/tmp/should-not-be-used"})
    assert not Path("/tmp/should-not-be-used").exists(), "dest_dir 不应被采纳"
    tid = r.json()["tasks"][0]["id"]
    done = False
    for _ in range(200):
        t = [x for x in c.get("/api/tasks").json() if x["id"] == tid][0]
        if t["status"] in ("completed", "failed"):
            done = True
            break
        time.sleep(0.3)
    assert done and t["status"] == "completed", t
    assert Path(t["dest"]).stat().st_size == src.stat().st_size
    print("[OK] 任务完成并落盘:", t["dest"])

    r = c.post("/api/setup", json={"mode": "authorization", "authorization": "Basic not-a-token"})
    assert r.status_code == 400 and r.json().get("ok") is False, r.text
    print("[OK] 登录失败返回 400，不再 200+ok:false")

    r = c.post("/api/share", json={"link": "https://yun.139.com/w/#/share/L1", "password": ""})
    assert r.json()["ok"] is True, r.text
    assert len(r.json()["items"]) == 2
    print("[OK] 分享解析，返回", len(r.json()["items"]), "项")

    r = c.get("/api/shares")
    shares = r.json()
    assert shares and shares[0]["link"] == "L1" and shares[0]["has_password"] is False
    assert "password" not in shares[0]
    r = c.post("/api/shares/0/open")
    assert r.json()["ok"] is True and len(r.json()["items"]) == 2
    print("[OK] 分享记录（不回传提取码，打开走服务端）")

    mode = oct(os.stat(Path(os.environ["DATA_DIR"], "config.json")).st_mode & 0o777)
    assert mode == "0o600", mode
    print("[OK] 配置文件权限 600")

    r = c.get("/api/status")
    s = r.json()
    assert s["ready"] is True and s["account"].startswith("138")
    print("[OK] 状态：", s["account"], "磁盘剩余", s["disk"]["free"])

    r = c.get("/api/account")
    a = r.json()
    assert a["ready"] is True and a["account"].startswith("138") and a["disk"]["total"] > 0
    assert "authorization" not in a and "mail_cookies" not in a
    print("[OK] 账号卡片：", a["account"], "到期剩余", a["days_left"], "天")

    r = c.post("/api/config", json={"name_conflict": "skip", "reserve_gb": 2,
                                    "speed_limit_mbps": 0, "retry_count": 1,
                                    "retry_interval": 60, "notify_browser": True})
    assert r.status_code == 200, r.text
    r = c.post("/api/tasks", json={"files": [
        {"file_id": "f1", "name": "movie.bin", "size": src.stat().st_size}]})
    assert r.status_code == 200, r.text
    skipped = r.json()["tasks"][0]
    assert skipped["status"] == "skipped" and "已存在" in skipped["error"], skipped
    print("[OK] 同名文件按「跳过」设置不覆盖")
    c.post("/api/tasks/clear-finished")

    r = c.get("/api/logs?limit=100")
    logs = r.json()
    assert logs["items"] and logs["total"] >= 1
    assert any("下载完成" in x["title"] for x in logs["items"])
    print("[OK] 日志接口，累计", logs["total"], "条")

    r = c.get("/api/diagnostics.zip")
    assert r.status_code == 200 and r.content[:2] == b"PK", r.status_code
    z = __import__("zipfile").ZipFile(__import__("io").BytesIO(r.content))
    names = set(z.namelist())
    assert {"runtime.json", "config.redacted.json", "tasks.json", "logs.json"} <= names
    assert "third-token" not in z.read("config.redacted.json").decode()
    runtime = json.loads(z.read("runtime.json"))
    assert "fnos" in runtime
    print("[OK] 诊断包包含运行信息/脱敏配置/任务/日志")

    r = c.delete("/api/logs")
    assert r.status_code == 200
    assert c.get("/api/logs").json()["total"] == 1
    print("[OK] 清空日志后只保留一条操作记录")

    r = c.get("/")
    assert r.status_code == 200 and "移动云" in r.text
    print("[OK] 首页")

for srv in (rs, rs2, fs):
    srv.shutdown()
print("\nAPI 冒烟全部通过")
