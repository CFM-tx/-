"""飞牛应用包静态校验：manifest/权限/资源/入口/启停/图标保持一致。"""

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "fnos" / "yun139-downloader"

manifest = dict(
    line.split("=", 1) for line in (PKG / "manifest").read_text().splitlines()
    if "=" in line and not line.startswith("#")
)
version = re.search(r'__version__ = "([^"]+)"', (ROOT / "app" / "__init__.py").read_text()).group(1)
assert manifest["appname"] == "yun139-downloader"
assert manifest["version"] == version, (manifest["version"], version)
assert manifest["service_port"] == "8500"
assert manifest["desktop_applaunchname"] == "yun139-downloader.main"
assert manifest["desktop_uidir"] == "ui"
print("[OK] manifest：", manifest["display_name"], manifest["version"])

privilege = json.loads((PKG / "config" / "privilege").read_text())
assert privilege["defaults"]["run-as"] == "package"
assert privilege["username"] == "docker-yun139-downloader"
print("[OK] privilege：package 用户")

resource = json.loads((PKG / "config" / "resource").read_text())
project = resource["docker-project"]["projects"][0]
assert project == {"name": "yun139-downloader", "path": "docker"}
assert [s["name"] for s in resource["data-share"]["shares"]] == ["downloads"]
assert resource["api-scope"] == ["trim.system.getPlatformConfig"]
print("[OK] resource：Docker 项目、downloads 共享、平台配置 Scope")

ui = json.loads((PKG / "app" / "ui" / "config").read_text())[".url"]["yun139-downloader.main"]
assert ui["port"] == manifest["service_port"] and ui["type"] == "iframe"
print("[OK] 桌面入口：", ui["title"], "port", ui["port"])

compose = (PKG / "app" / "docker" / "docker-compose.yaml").read_text()
assert f"yun139-downloader:{version}" in compose
assert "container_name: yun139-downloader" in compose
assert "${TRIM_SERVICE_PORT}:8500" in compose
assert "/var/apps/yun139-downloader/shares/downloads:/downloads" in compose
assert "/var/run/trim_open_gateway_apiscope.socket" in compose
print("[OK] compose：镜像版本、端口、downloads 卷、API socket")

main = (PKG / "cmd" / "main").read_text()
assert "CONTAINER_NAME=\"yun139-downloader\"" in main
assert "State.Running" in main and "exit 3" in main
assert (PKG / "cmd" / "main").stat().st_mode & 0o111
print("[OK] cmd/main：容器状态与可执行权限")

for name, size in (("ICON.PNG", 64), ("ICON_256.PNG", 256)):
    raw = (PKG / name).read_bytes()
    assert raw[:8] == b"\x89PNG\r\n\x1a\n"
    assert int.from_bytes(raw[16:20], "big") == size
print("[OK] 图标：64 / 256 PNG")

import shutil
import subprocess

fnpack = shutil.which("fnpack")
if fnpack:
    out = subprocess.run([fnpack, "build", "--nosign"], cwd=PKG,
                         capture_output=True, text=True, check=False)
    assert out.returncode == 0, out.stderr
    assert (PKG / "yun139-downloader.fpk").exists()
    print("[OK] fnpack 构建通过")
else:
    print("[SKIP] 未安装 fnpack，跳过实际打包")

print("\n飞牛应用包校验全部通过")
