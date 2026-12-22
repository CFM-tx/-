"""面板密码：鉴权、修改、文件权限、重启后仍生效。"""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

tmp = Path(tempfile.mkdtemp(prefix="yun139-auth-"))
os.environ["DATA_DIR"] = str(tmp / "data")
os.environ["DOWNLOAD_ROOT"] = str(tmp / "dl")
os.environ["PANEL_PASSWORD"] = "test-panel-123"
Path(os.environ["DATA_DIR"]).mkdir(parents=True)
Path(os.environ["DOWNLOAD_ROOT"]).mkdir(parents=True)

from fastapi.testclient import TestClient  # noqa: E402

from app import auth  # noqa: E402
from app.main import app  # noqa: E402


def hdr(key: str) -> dict:
    return {"x-panel-key": key}


with TestClient(app) as c:
    assert c.get("/api/config").status_code == 401
    assert c.get("/api/config", headers=hdr("wrong")).status_code == 401
    print("[OK] 无 key / 错 key 均 401")

    r = c.get("/api/config", headers=hdr("test-panel-123"))
    assert r.status_code == 200, r.text
    assert r.json()["panel_password_source"] == "env"
    print("[OK] 环境变量密码可登录")

    r = c.post("/api/panel-password", headers=hdr("test-panel-123"),
               json={"old_password": "wrong-old", "new_password": "new-panel-456"})
    assert r.status_code == 403, r.text
    r = c.post("/api/panel-password", headers=hdr("test-panel-123"),
               json={"old_password": "test-panel-123", "new_password": "short"})
    assert r.status_code == 400, r.text
    print("[OK] 旧密码错误 403，新密码太短 400")

    r = c.post("/api/panel-password", headers=hdr("test-panel-123"),
               json={"old_password": "test-panel-123", "new_password": "new-panel-456"})
    assert r.status_code == 200 and r.json()["source"] == "file", r.text
    print("[OK] 修改密码成功，来源切到文件")

    assert c.get("/api/config", headers=hdr("test-panel-123")).status_code == 401
    assert c.get("/api/config", headers=hdr("new-panel-456")).status_code == 200
    print("[OK] 旧密码立即失效，新密码可用")

    r = c.get("/api/config", headers=hdr("new-panel-456"))
    assert r.json()["panel_password_set"] is True
    assert r.json()["panel_password_source"] == "file"
    assert "new-panel-456" not in json.dumps(r.json())
    print("[OK] 配置接口不回传密码")

path = Path(os.environ["DATA_DIR"]) / "panel_auth.json"
assert path.exists()
mode = oct(path.stat().st_mode & 0o777)
assert mode == "0o600", mode
raw = path.read_text("utf-8")
assert "new-panel-456" not in raw and "test-panel-123" not in raw
data = json.loads(raw)
assert data["algo"] == "pbkdf2_sha256" and data["iter"] >= 100000
print("[OK] 密码文件 600，只存派生值")

env = {k: v for k, v in os.environ.items() if k != "PANEL_PASSWORD"}
env["DATA_DIR"] = os.environ["DATA_DIR"]
code = ("import sys;sys.path.insert(0,%r);from app import auth;auth.init();"
        "print(auth.verify('new-panel-456'), auth.source())" % str(ROOT))
out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=30)
assert out.returncode == 0, out.stderr
assert out.stdout.strip() == "True file", out.stdout
print("[OK] 重启（新进程、无环境变量）后文件密码仍生效")

print("\n面板密码测试全部通过")
