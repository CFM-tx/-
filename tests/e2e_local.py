"""端到端验证（全程本地假服务，不碰真实 139）：

1. 授权串 → 路由 → 个人云列表 → 取直链 → 分段下载
2. 暂停 / 继续、进程重启后状态保留
3. 分享链接：AES 加解密、列目录、取下载直链
4. 邮箱 Cookie 快速登录：SSO 两层 AES 换取授权串

假服务会校验 mcloud-sign，签名算法错了这里就会 403。
"""

import asyncio
import base64
import hashlib
import json
import os
import re
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import app.yun139 as y  # noqa: E402
from app.downloader import Downloader  # noqa: E402
from Crypto.Cipher import AES  # noqa: E402
from Crypto.Util.Padding import pad  # noqa: E402

SIZE = 48 * 1024 * 1024
DELAY = 0.008
PHONE = "13800138000"


class RangeHandler(BaseHTTPRequestHandler):
    file_path = ""
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_GET(self):
        size = os.path.getsize(self.file_path)
        rng = self.headers.get("Range")
        start, end = 0, size - 1
        code = 200
        if rng:
            m = re.match(r"bytes=(\d+)-(\d*)", rng)
            if m:
                start = int(m.group(1))
                end = int(m.group(2)) if m.group(2) else size - 1
            if start >= size:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            code = 206
        self.send_response(code)
        if code == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        self.end_headers()
        with open(self.file_path, "rb") as f:
            f.seek(start)
            left = end - start + 1
            while left > 0:
                chunk = f.read(min(65536, left))
                if not chunk:
                    break
                try:
                    self.wfile.write(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    return
                left -= len(chunk)
                time.sleep(DELAY)


class OvershootRange(RangeHandler):
    """故意无视 Range 的 end，从 start 一直发到文件尾，用来验证客户端截断。"""

    def do_GET(self):
        size = os.path.getsize(self.file_path)
        start = 0
        rng = self.headers.get("Range")
        if rng:
            m = re.match(r"bytes=(\d+)-", rng)
            if m:
                start = int(m.group(1))
        self.send_response(206)
        self.send_header("Content-Range", f"bytes {start}-{size - 1}/{size}")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(size - start))
        self.end_headers()
        with open(self.file_path, "rb") as f:
            f.seek(start)
            left = size - start
            while left > 0:
                chunk = f.read(min(65536, left))
                if not chunk:
                    break
                try:
                    self.wfile.write(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    return
                left -= len(chunk)


def sign_ok(headers, body: bytes) -> bool:
    raw = headers.get("Mcloud-Sign") or headers.get("mcloud-sign") or ""
    parts = raw.split(",")
    if len(parts) != 3:
        return False
    ts, rand, sign = parts
    return y.cal_sign(body.decode("utf-8"), ts, rand) == sign


class Fake139(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    state: dict = {}

    def log_message(self, *a):
        pass

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _bin(self, data: bytes):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._json({"success": False, "message": "not found"}, 404)

    def do_POST(self):
        st = self.state
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        path = urlparse(self.path).path

        if path == "/tellin/authTokenRefresh.do":
            tok = f"tok|v|2|{int(time.time() * 1000) + 60 * 86400 * 1000}"
            xml = (f"<root><return>0</return><token>{tok}</token></root>").encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/xml")
            self.send_header("Content-Length", str(len(xml)))
            self.end_headers()
            self.wfile.write(xml)
            return

        if path == "/setting/s":
            q = parse_qs(urlparse(self.path).query)
            if not q.get("sid"):
                return self._json({"success": False, "message": "missing sid"})
            return self._json({"var": {"artifact": "dycpwd-test"}})

        if path == "/user/thirdlogin":
            key1 = bytes.fromhex(y._KEY_HEX_1)
            wire = base64.b64decode(raw.decode())
            inner = json.loads(y._aes_cbc_decrypt(wire[16:], key1, wire[:16]))
            # 139 的排序序列化会把纯数字字符串转成数字，这里按字符串比较
            if str(inner.get("dycpwd")) != "dycpwd-test" or str(inner.get("msisdn")) != PHONE:
                return self._json({"success": False, "message": "bad credentials"})
            token = f"tok|v|1|{int(time.time() * 1000) + 60 * 86400 * 1000}"
            payload = json.dumps({"authToken": token, "account": PHONE,
                                  "userDomainId": "ud-test"}).encode()
            hex_inner = AES.new(bytes.fromhex(y._KEY_HEX_2), AES.MODE_ECB).encrypt(pad(payload, 16)).hex()
            outer = json.dumps({"data": hex_inner}).encode()
            iv = os.urandom(16)
            return self._bin(base64.b64encode(iv + y._aes_cbc_encrypt(outer, key1, iv)))

        if path == "/user/route/qryRoutePolicy":
            if not sign_ok(self.headers, raw):
                return self._json({"success": False, "message": "bad sign"}, 403)
            return self._json({"success": True, "code": "0", "data": {"routePolicyList": [
                {"modName": "personal", "httpsUrl": st["base"]},
                {"modName": "family", "httpsUrl": st["base"]},
                {"modName": "group", "httpsUrl": st["base"]},
            ]}})

        if path == "/file/list":
            if not sign_ok(self.headers, raw):
                return self._json({"success": False, "message": "bad sign"}, 403)
            body = json.loads(raw or b"{}")
            parent = body.get("parentFileId")
            if parent == "root":
                items = [
                    {"fileId": "f1", "name": "movie.bin", "size": st["size"], "type": "file",
                     "updatedAt": "2026-12-01T10:00:00+08:00"},
                    {"fileId": "d1", "name": "sub", "size": 0, "type": "folder",
                     "updatedAt": "2026-12-01T10:00:00+08:00"},
                    {"fileId": "f2", "name": "over.bin", "size": st.get("over_size", 0), "type": "file",
                     "updatedAt": "2026-12-01T10:00:00+08:00"},
                ]
            else:
                items = st.get("dir_items", {}).get(parent, [])
            return self._json({"success": True, "data": {"items": items, "nextPageCursor": ""}})

        if path == "/file/getDownloadUrl":
            if not sign_ok(self.headers, raw):
                return self._json({"success": False, "message": "bad sign"}, 403)
            body = json.loads(raw or b"{}")
            fid = body.get("fileId")
            url = st.get("urls", {}).get(fid) or {"f1": st["range_url"],
                                                  "f2": st.get("over_url")}.get(fid)
            if not url:
                return self._json({"success": False, "message": "no such file"})
            return self._json({"success": True, "data": {
                "cdnUrl": url, "cdnSwitch": True, "url": url}})

        if path.startswith("/yun-share/"):
            key = y._SHARE_AES_KEY
            wire = base64.b64decode(raw.decode())
            req = json.loads(y._aes_cbc_decrypt(wire[16:], key, wire[:16]))
            if path.endswith("/getOutLinkInfoV6"):
                req_info = req["getOutLinkInfoReq"]
                if req_info["linkID"] == "L1":
                    resp = {"success": True, "data": {
                        "caLst": [{"caId": "ca1", "caName": "目录", "udTime": "20261201120000"}],
                        "coLst": [{"coId": "co1", "coName": "share.bin",
                                   "coSize": st["size"], "udTime": "20261201120000"}]}}
                elif req_info["linkID"] == "L2":
                    # 新版字段 caID/coID；root 详情回显 password，子目录不给提取码就报错
                    if req_info["pCaID"] == "ca2" and req_info["passwd"] != "ijfb":
                        resp = {"success": False, "message": "提取码错误"}
                    elif req_info["pCaID"] == "ca2":
                        resp = {"success": True, "data": {"coLst": [
                            {"coID": "co2", "coName": "share2.bin", "coSize": 2048,
                             "udTime": "20261201120000"}]}}
                    else:
                        resp = {"success": True, "data": {"password": "ijfb", "caLst": [
                            {"caID": "ca2", "caName": "新目录", "udTime": "20261201120000"}],
                            "coLst": [{"coID": "co2", "coName": "share2.bin", "coSize": 2048,
                                       "udTime": "20261201120000"}]}}
                else:
                    resp = {"success": False, "message": "分享不存在"}
            elif path.endswith("/dlFromOutLinkV3"):
                resp = {"success": True, "data": {"extInfo": {"cdnDownloadUrl": st["share_url"]}}}
            else:
                resp = {"success": False, "message": "unknown"}
            plain = json.dumps(resp, ensure_ascii=False).encode()
            iv = os.urandom(16)
            return self._bin(base64.b64encode(iv + y._aes_cbc_encrypt(plain, key, iv)))

        self._json({"success": False, "message": f"unhandled {path}"}, 404)


def start(server):
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server.server_address[1]


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def make_auth(phone=PHONE, days=60):
    exp = int(time.time() * 1000) + days * 86400 * 1000
    return base64.b64encode(f"pc:{phone}:tok|v|1|{exp}".encode()).decode()


async def wait_status(dl, tid, targets, timeout=120):
    t0 = time.time()
    while time.time() - t0 < timeout:
        t = dl.tasks.get(tid)
        if t and t["status"] in targets:
            return t
        await asyncio.sleep(0.1)
    t = dl.tasks.get(tid, {})
    raise TimeoutError(f"{targets} 超时，当前 {t.get('status')}: {t.get('error')}")


async def main():
    tmp = Path(tempfile.mkdtemp(prefix="yun139-e2e-"))
    src = tmp / "source.bin"
    src.write_bytes(os.urandom(SIZE))
    share_src = tmp / "share.bin"
    share_src.write_bytes(os.urandom(1024 * 1024))
    expect = sha256(src)
    expect_share = sha256(share_src)

    rs = ThreadingHTTPServer(("127.0.0.1", 0), RangeHandler)
    RangeHandler.file_path = str(src)
    rport = start(rs)

    class ShareRange(RangeHandler):
        file_path = str(share_src)
    rs2 = ThreadingHTTPServer(("127.0.0.1", 0), ShareRange)
    r2port = start(rs2)

    over_src = tmp / "over.bin"
    over_src.write_bytes(os.urandom(2 * 1024 * 1024))
    expect_over = sha256(over_src)

    class OverRange(OvershootRange):
        file_path = str(over_src)
    rs3 = ThreadingHTTPServer(("127.0.0.1", 0), OverRange)
    r3port = start(rs3)

    fs = ThreadingHTTPServer(("127.0.0.1", 0), Fake139)
    fport = start(fs)
    Fake139.state = {
        "base": f"http://127.0.0.1:{fport}",
        "range_url": f"http://127.0.0.1:{rport}/movie.bin",
        "share_url": f"http://127.0.0.1:{r2port}/share.bin",
        "over_url": f"http://127.0.0.1:{r3port}/over.bin",
        "over_size": 2 * 1024 * 1024,
        "size": SIZE,
    }
    y.ROUTE_URL = f"http://127.0.0.1:{fport}/user/route/qryRoutePolicy"
    y.SHARE_BASE = f"http://127.0.0.1:{fport}/yun-share"
    y.SSO_ARTIFACT = f"http://127.0.0.1:{fport}/setting/s"
    y.SSO_LOGIN = f"http://127.0.0.1:{fport}/user/thirdlogin"
    y.REFRESH_URL = f"http://127.0.0.1:{fport}/tellin/authTokenRefresh.do"

    c = y.Yun139Client({"authorization": "Basic " + make_auth(days=1)})
    await c.ensure_ready()
    assert c.authorization and not c.authorization.lower().startswith("basic ")
    assert c._expiry_ms > int(time.time() * 1000) + 30 * 86400 * 1000
    assert await c.refresh_token() is False  # 续期后必须更新过期时间，不能再续
    print("[OK] 授权串兼容 Basic 前缀，续期后不重复续期")
    items = await c.list_personal("root")
    assert [i["name"] for i in items] == ["movie.bin", "sub", "over.bin"], items
    from app.downloader import safe_name
    long_name = safe_name("移动云盘超长文件名" * 30)
    assert len(long_name.encode()) <= 200, len(long_name.encode())
    print("[OK] 授权串 / 路由 / 个人云列表（签名校验通过）")

    link = await c.resolve_link("f1")
    assert link["url"].endswith("/movie.bin"), link
    print("[OK] 个人云取直链")

    share_items = await c.list_share("L1", "")
    new_items = await c.list_share("L2", "")
    assert [i["id"] for i in new_items] == ["dir:ca2", "file:co2"], new_items
    assert c._share_pwd.get("L2") == "ijfb", c._share_pwd
    sub_items = await c.list_share("L2", "", "ca2")  # 不显式传提取码，靠缓存
    assert sub_items and sub_items[0]["id"] == "file:co2", sub_items
    print("[OK] 分享新格式链接 / caID 字段 / 提取码自动复用")
    assert share_items[0]["is_dir"] and share_items[1]["name"] == "share.bin", share_items
    sid = "s:" + base64.urlsafe_b64encode(json.dumps(
        {"kind": "share", "link": "L1", "pass": "", "co": "co1"}).encode()).decode().rstrip("=")
    slink = await c.resolve_link(sid)
    assert slink["url"].endswith("/share.bin"), slink
    print("[OK] 分享 AES 加解密 / 目录 / 直链")

    c2 = y.Yun139Client({"mail_cookies": "Os_Sso_Sid=sid-test; RMKEY=rmkey-test", "username": PHONE})
    auth = await c2.fast_login()
    assert auth and c2.account == PHONE
    await c2.ensure_ready()
    assert await c2.list_personal("root")
    print("[OK] 邮箱 Cookie 快速登录（两层 AES）")

    cfg = {"_data_dir": str(tmp / "data"), "download_root": str(tmp / "dl"),
           "max_tasks": 1, "threads": 6, "auto_start": True}
    Path(cfg["_data_dir"]).mkdir(parents=True, exist_ok=True)
    Path(cfg["download_root"]).mkdir(parents=True, exist_ok=True)
    dl = Downloader(cfg, resolver=c.resolve_link)

    views = await dl.add([{"file_id": "f1", "name": "movie.bin", "size": SIZE}])
    tid = views[0]["id"]
    assert views[0]["size"] == SIZE, views[0]  # 大小必须保留，否则不会走分段
    await wait_status(dl, tid, {"completed", "failed"})
    assert len(dl.tasks[tid]["pieces"]) > 1, "应走分段下载"
    assert sha256(Path(dl.tasks[tid]["dest"])) == expect
    print("[OK] 个人云分段下载完成，SHA-256 一致（分段数", len(dl.tasks[tid]["pieces"]), "）")

    await dl.add([{"file_id": "f1", "name": "movie.bin", "size": SIZE}])
    tid2 = [k for k, v in dl.tasks.items() if v["status"] in ("queued", "running")][0]
    await wait_status(dl, tid2, {"running"})
    await asyncio.sleep(0.8)
    await dl.pause(tid2)
    t2 = await wait_status(dl, tid2, {"paused"})
    assert 0 < t2["loaded"] < SIZE, t2["loaded"]
    await dl.resume(tid2)
    await wait_status(dl, tid2, {"completed", "failed"})
    assert sha256(Path(dl.tasks[tid2]["dest"])) == expect
    print("[OK] 暂停 / 继续，哈希一致")

    over_task = (await dl.add([{"file_id": "f2", "name": "over.bin",
                                "size": 2 * 1024 * 1024}]))[0]["id"]
    await wait_status(dl, over_task, {"completed", "failed"})
    assert sha256(Path(dl.tasks[over_task]["dest"])) == expect_over
    print("[OK] 服务端无视 Range 上界时按分段截断，哈希一致")

    sid_task = (await dl.add([{"file_id": sid, "name": "share.bin", "size": 1024 * 1024}]))[0]["id"]
    await wait_status(dl, sid_task, {"completed", "failed"})
    assert sha256(Path(dl.tasks[sid_task]["dest"])) == expect_share
    print("[OK] 分享文件下载完成，哈希一致")

    fake = {"id": "probe", "dest": str(tmp / "dl" / "dup.bin")}
    dl.tasks["probe"] = fake
    assert dl._unique_dest(tmp / "dl" / "dup.bin") != tmp / "dl" / "dup.bin"
    assert dl._unique_dest(tmp / "dl" / "dup.bin", exclude_id="probe") == tmp / "dl" / "dup.bin"
    dl.tasks.pop("probe")
    print("[OK] 同名文件按队列占用避让")

    # 删除记录默认不删已下载的文件
    dest = Path(dl.tasks[tid]["dest"])
    await dl.delete(tid)
    assert dest.exists() and tid not in dl.tasks
    print("[OK] 删除记录保留文件")

    state = json.loads(Path(cfg["_data_dir"], "tasks.json").read_text())
    assert all("raw_url" not in t for t in state["tasks"])
    print("[OK] 任务状态不落盘直链")

    await dl.shutdown()
    dl2 = Downloader(dict(cfg, auto_start=False), resolver=c.resolve_link)
    assert tid2 in dl2.tasks
    assert all("cancel_requested" not in t and "pause_requested" not in t
               for t in dl2.tasks.values())
    print("[OK] 任务状态持久化（重启可读回，无残留取消标记）")
    await dl2.shutdown()

    for s in (rs, rs2, rs3, fs):
        s.shutdown()
    await c.close()
    await c2.close()
    print("\n全部通过，临时目录：", tmp)


if __name__ == "__main__":
    asyncio.run(main())
