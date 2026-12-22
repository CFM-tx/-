"""访问令牌：启用/停用、修改、文件权限、重启后仍生效。"""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

tmp = Path(tempfile.mkdtemp(prefix="yun139-token-"))
os.environ["DATA_DIR"] = str(tmp / "data")
os.environ["DOWNLOAD_ROOT"] = str(tmp / "dl")
os.environ["PANEL_PASSWORD"] = "test-panel-123"
Path(os.environ["DATA_DIR"]).mkdir(parents=True)
Path(os.environ["DOWNLOAD_ROOT"]).mkdir(parents=True)

from fastapi.testclient import TestClient

from app.main import app


def hdr(key: str) -> dict:
    return {"x-panel-key": key}


with TestClient(app) as c:
    assert c.get("/api/config").status_code == 401
    assert c.get("/api/config", headers=hdr("wrong")).status_code == 401
    print("[OK] 无 key / 错 key 均 401")

    r = c.get("/api/config", headers=hdr("test-panel-123"))
    assert r.status_code == 200, r.text
    assert r.json()["access_token_source"] == "env"
    assert r.json()["access_token_path"].endswith("access_token_settings.json")
    print("[OK] 环境变量令牌可登录，配置路径正确")

    r = c.post("/api/access-token", headers=hdr("test-panel-123"),
               json={"enabled": False, "current_token": "wrong"})
    assert r.status_code == 403, r.text
    print("[OK] 关闭验证时当前令牌错误 403")

    r = c.post("/api/access-token", headers=hdr("test-panel-123"),
               json={"enabled": False, "current_token": "test-panel-123"})
    assert r.status_code == 200 and r.json()["enabled"] is False, r.text
    assert r.json()["source"] == "settings-disabled", r.text
    assert c.get("/api/config").status_code == 200
    print("[OK] 关闭验证后无需 key 可访问")

    # 停用状态下直接重新启用，不需要当前令牌
    r = c.post("/api/access-token", json={"enabled": True, "token": "new-token-456"})
    assert r.status_code == 200 and r.json()["enabled"] is True, r.text
    assert c.get("/api/config", headers=hdr("test-panel-123")).status_code == 401
    assert c.get("/api/config", headers=hdr("new-token-456")).status_code == 200
    print("[OK] 重新启用无需旧令牌，旧令牌立即失效")

    r = c.post("/api/access-token", headers=hdr("new-token-456"),
               json={"enabled": True, "token": "third-token-789"})
    assert r.status_code == 403, r.text
    r = c.post("/api/access-token", headers=hdr("new-token-456"),
               json={"enabled": True, "token": "third-token-789", "current_token": "new-token-456"})
    assert r.status_code == 200 and r.json()["source"] == "settings", r.text
    assert c.get("/api/config", headers=hdr("new-token-456")).status_code == 401
    assert c.get("/api/config", headers=hdr("third-token-789")).status_code == 200
    print("[OK] 启用状态改令牌需验证当前令牌")

    r = c.get("/api/config", headers=hdr("third-token-789"))
    assert r.json()["access_token_enabled"] is True
    assert r.json()["panel_password_set"] is True
    assert "third-token-789" not in json.dumps(r.json())
    print("[OK] 配置接口不回传令牌")

path = Path(os.environ["DATA_DIR"]) / "access_token_settings.json"
assert path.exists()
mode = oct(path.stat().st_mode & 0o777)
assert mode == "0o600", mode
raw = path.read_text("utf-8")
assert "third-token-789" not in raw and "test-panel-123" not in raw
data = json.loads(raw)
assert data["enabled"] is True
assert data["algo"] == "pbkdf2_sha256" and data["iter"] >= 100000
print("[OK] 令牌文件 600，只存派生值")

env = {k: v for k, v in os.environ.items() if k != "PANEL_PASSWORD"}
env["DATA_DIR"] = os.environ["DATA_DIR"]
code = (f"import sys;sys.path.insert(0,{str(ROOT)!r});from app import auth;auth.init();"
        "print(auth.verify('third-token-789'), auth.enabled(), auth.source())")
out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=30, check=False)
assert out.returncode == 0, out.stderr
assert out.stdout.strip() == "True True settings", out.stdout
print("[OK] 重启（新进程、无环境变量）后令牌文件仍生效")

print("\n访问令牌测试全部通过")
