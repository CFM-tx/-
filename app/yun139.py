"""中国移动云盘（139）直连驱动：不依赖 OpenList / AList 等第三方组件。

实现范围（对照 OpenList 139 驱动的行为，接口为 139 网页端/App 端在用接口）：
- 授权串（Authorization）解析、自动续期（authTokenRefresh）
- 路由查询，拿到个人云 / 家庭云 / 群组域名
- 个人云（新版）目录列表、取下载直链
- 分享链接：列目录、取下载直链（AES 加解密）
- 邮箱 Cookie 快速登录（mail.10086.cn 的 Os_Sso_Sid + RMKEY → SSO → 授权串）

未实现：账号密码 + 短信验证码登录（涉及邮箱登录 XML 表单、RSA 加密、风控短信，
留作下一步；当前可用「授权串」或「邮箱 Cookie + 手机号」两种登录方式）。

接口与参数结构参考 OpenList 的 139Yun 驱动（AGPL-3.0），本文件按其行为重写为
Python 实现，因此本项目整体按 AGPL-3.0 发布，详见 LICENSE。
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import random
import string
import time
import urllib.parse
import xml.etree.ElementTree as ET
from typing import Any

import httpx
from Crypto.Cipher import AES
from Crypto.Util.Padding import pad, unpad

# OpenList 139 驱动里用到的固定 AES 材料
_KEY_HEX_1 = "73634235495062495331515373756c734e7253306c673d3d"  # 外层请求（SSO）
_KEY_HEX_2 = "7150714477323633586746674c337538"                  # 内层响应
_SHARE_AES_KEY = b"PVGDwmcvfs1uV3d1"                      # 分享接口

_UA_PC = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
          "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")

# 接口入口（测试时可整体替换，生产保持默认）
ROUTE_URL = "https://user-njs.yun.139.com/user/route/qryRoutePolicy"
REFRESH_URL = "https://aas.caiyun.feixin.10086.cn:443/tellin/authTokenRefresh.do"
SHARE_BASE = "https://share-kd-njs.yun.139.com/yun-share"
SSO_ARTIFACT = "https://smsrebuild1.mail.10086.cn/setting/s"
SSO_LOGIN = "https://user-njs.yun.139.com/user/thirdlogin"


def api_url(host: str, path: str) -> str:
    if host.startswith(("http://", "https://")):
        return host.rstrip("/") + path
    return f"https://{host}{path}"


class Yun139Error(Exception):
    pass


def _rand_str(n: int = 16) -> str:
    return "".join(random.choice(string.ascii_letters + string.digits) for _ in range(n))


def _encode_uri_component(s: str) -> str:
    out = urllib.parse.quote(s, safe="~")
    # 与网页端保持一致：这些字符虽然会被转义，但要还原回来
    for a, b in (("%21", "!"), ("%27", "'"), ("%28", "("), ("%29", ")"), ("%2A", "*")):
        out = out.replace(a, b)
    return out


def cal_sign(body: str, ts: str, rand_str: str) -> str:
    """与网页端一致的 mcloud-sign 算法。"""
    enc = _encode_uri_component(body)
    enc = "".join(sorted(enc))
    b64 = base64.b64encode(enc.encode()).decode()
    md5_b64 = hashlib.md5(b64.encode()).hexdigest()
    md5_ts = hashlib.md5(f"{ts}:{rand_str}".encode()).hexdigest()
    return hashlib.md5((md5_b64 + md5_ts).encode()).hexdigest().upper()


def _sorted_json(obj: Any) -> str:
    """分享 / SSO 接口要求 body 按键排序后的 JSON 字符串。"""
    if obj is None:
        return "null"
    if isinstance(obj, str):
        try:
            return _sorted_json(json.loads(obj))
        except json.JSONDecodeError:
            return json.dumps(obj, ensure_ascii=False)
    if isinstance(obj, bool):
        return "true" if obj else "false"
    if isinstance(obj, (int, float)):
        return json.dumps(obj)
    if isinstance(obj, list):
        return "[" + ",".join(_sorted_json(i) for i in obj) + "]"
    if isinstance(obj, dict):
        parts = []
        for k in sorted(obj.keys()):
            parts.append(f"{json.dumps(k, ensure_ascii=False)}:{_sorted_json(obj[k])}")
        return "{" + ",".join(parts) + "}"
    return json.dumps(obj, ensure_ascii=False)


def _aes_cbc_encrypt(data: bytes, key: bytes, iv: bytes) -> bytes:
    return AES.new(key, AES.MODE_CBC, iv).encrypt(pad(data, 16))


def _aes_cbc_decrypt(data: bytes, key: bytes, iv: bytes) -> bytes:
    return unpad(AES.new(key, AES.MODE_CBC, iv).decrypt(data), 16)


def _aes_ecb_decrypt(data: bytes, key: bytes) -> bytes:
    return unpad(AES.new(key, AES.MODE_ECB).decrypt(data), 16)


class Yun139Client:
    def __init__(self, cfg: dict, save_cb=None):
        raw_auth = (cfg.get("authorization") or "").strip()
        # 用户常直接从 DevTools 复制整行 "Basic xxx"，这里统一去掉前缀，避免拼成两次
        if raw_auth[:7].lower() == "basic ":
            raw_auth = raw_auth[7:].strip()
        self.authorization = raw_auth
        self.mail_cookies = self.normalize_mail_cookies(cfg.get("mail_cookies") or "")
        self.username = (cfg.get("username") or "").strip()
        self.save_cb = save_cb
        self.account = ""
        self.token_str = ""
        self.prefix = "pc"
        self.personal_host = ""
        self.family_host = ""
        self.group_host = ""
        self._ready = False
        self._expiry_ms = 0
        self._refresh_lock = asyncio.Lock()
        # 分享提取码缓存：root 详情接口会带回 password，拿到后子目录与取直链自动复用
        self._share_pwd: dict[str, str] = {}
        self._http = httpx.AsyncClient(timeout=httpx.Timeout(30.0, read=60.0), follow_redirects=True)

    # ---------- 基础 ----------
    async def close(self):
        await self._http.aclose()

    def _parse_auth(self):
        raw = self.authorization
        if raw.lower().startswith("basic "):
            raw = raw[6:].strip()
        try:
            decoded = base64.b64decode(raw).decode("utf-8")
        except Exception as e:  # noqa: BLE001
            raise Yun139Error(f"授权串不是合法的 Base64：{e}")
        parts = decoded.split(":")
        if len(parts) < 3:
            raise Yun139Error("授权串格式不对，应形如 Basic <base64(pc:手机号:token|...|过期时间)>")
        self.prefix = parts[0] or "pc"
        self.account = parts[1]
        self.token_str = parts[2]
        seg = self.token_str.split("|")
        if len(seg) >= 4 and seg[3].isdigit():
            self._expiry_ms = int(seg[3])
        else:
            self._expiry_ms = 0

    def auth(self) -> str:
        return self.authorization

    async def refresh_token(self) -> bool:
        """接近过期时用 XML 接口续期，成功后回写配置。"""
        if not self._expiry_ms:
            return False
        async with self._refresh_lock:
            # 锁内重新判断：并发调用时只让第一个真正续期
            remain = self._expiry_ms - int(time.time() * 1000)
            if remain > 1000 * 60 * 60 * 24 * 15:
                return False
            return await self._do_refresh()

    async def _do_refresh(self) -> bool:
        body = (f"<root><token>{self.token_str}</token><account>{self.account}</account>"
                "<clienttype>656</clienttype></root>")
        r = await self._http.post(REFRESH_URL,
                                  content=body, headers={"Content-Type": "application/xml"})
        root = ET.fromstring(r.text)
        if (root.findtext("return") or "") != "0":
            raise Yun139Error(f"授权续期失败：{root.findtext('desc') or '未知原因'}")
        new_token = root.findtext("token") or ""
        if not new_token:
            raise Yun139Error("授权续期失败：未返回新 token")
        self.token_str = new_token
        self.authorization = base64.b64encode(
            f"{self.prefix}:{self.account}:{new_token}".encode()).decode()
        # 关键：同步新的过期时间，否则 15 天内每次请求都会再续一次
        seg = new_token.split("|")
        self._expiry_ms = int(seg[3]) if len(seg) >= 4 and seg[3].isdigit() else 0
        if self.save_cb:
            self.save_cb(self.authorization)
        return True

    def _personal_headers(self, body: bytes) -> dict:
        ts = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())
        rand_str = _rand_str()
        sign = cal_sign(body.decode(), ts, rand_str)
        return {
            "Accept": "application/json, text/plain, */*",
            "Authorization": "Basic " + self.authorization,
            "Caller": "web",
            "Cms-Device": "default",
            "Mcloud-Channel": "1000101",
            "Mcloud-Client": "10701",
            "Mcloud-Route": "001",
            "Mcloud-Sign": f"{ts},{rand_str},{sign}",
            "Mcloud-Version": "7.14.0",
            "Content-Type": "application/json",
            "x-DeviceInfo": "||9|7.14.0|chrome|120.0.0.0|||windows 10||zh-CN|||",
            "x-huawei-channelSrc": "10000034",
            "x-inner-ntwk": "2",
            "x-m4c-caller": "PC",
            "x-m4c-src": "10002",
            "x-SvcType": "1",
            "X-Yun-Api-Version": "v1",
            "X-Yun-App-Channel": "10000034",
            "X-Yun-Channel-Source": "10000034",
            "X-Yun-Client-Info": "||9|7.14.0|chrome|120.0.0.0|||windows 10||zh-CN|||undefined||",
            "X-Yun-Module-Type": "100",
            "X-Yun-Svc-Type": "1",
            "Origin": "https://yun.139.com",
            "Referer": "https://yun.139.com/w/",
        }

    async def _personal_post(self, pathname: str, payload: dict) -> dict:
        if not self.personal_host:
            raise Yun139Error("还没有初始化个人云域名，请先检查授权串")
        body = _sorted_json(payload).encode()
        url = api_url(self.personal_host, pathname)
        r = await self._http.post(url, content=body,
                                  headers=self._personal_headers(body))
        try:
            data = r.json()
        except json.JSONDecodeError:
            raise Yun139Error(f"个人云接口返回异常：HTTP {r.status_code}")
        if not data.get("success", False):
            raise Yun139Error(data.get("message") or f"接口失败 code={data.get('code')}")
        return data

    # ---------- 初始化 ----------
    async def ensure_ready(self):
        if self._ready:
            return
        self._parse_auth()
        await self.refresh_token()
        route = await self._query_route()
        for item in route:
            name = item.get("modName")
            host = (item.get("httpsUrl") or "").replace("https://", "").strip("/")
            if name == "personal":
                self.personal_host = host
            elif name == "family":
                self.family_host = host
            elif name == "group":
                self.group_host = host
        if not self.personal_host:
            raise Yun139Error("拿不到个人云域名，授权串可能已失效")
        self._ready = True

    async def _query_route(self) -> list[dict]:
        payload = {
            "userInfo": {"userType": 1, "accountType": 1, "accountName": self.account},
            "modAddrType": 1,
        }
        body = _sorted_json(payload).encode()
        headers = self._personal_headers(body)
        r = await self._http.post(ROUTE_URL,
                                  content=body, headers=headers)
        try:
            data = r.json()
        except json.JSONDecodeError:
            raise Yun139Error("路由接口返回非 JSON，授权可能已过期")
        if not data.get("success", False):
            raise Yun139Error(f"路由查询失败：{data.get('message') or data.get('code')}")
        return (data.get("data") or {}).get("routePolicyList") or []

    # ---------- 个人云 ----------
    async def list_personal(self, parent_id: str = "root") -> list[dict]:
        await self.ensure_ready()
        await self.refresh_token()
        parent_id = parent_id or "root"
        out: list[dict] = []
        cursor = ""
        for _ in range(200):  # 最多 2 万项，防异常目录把接口拖死
            data = await self._personal_post("/file/list", {
                "imageThumbnailStyleList": ["Small", "Large"],
                "orderBy": "updated_at",
                "orderDirection": "DESC",
                "pageInfo": {"pageCursor": cursor, "pageSize": 100},
                "parentFileId": parent_id,
            })
            items = (data.get("data") or {}).get("items") or []
            for it in items:
                out.append({
                    "id": it.get("fileId") or "",
                    "name": it.get("name") or "",
                    "size": int(it.get("size") or 0),
                    "is_dir": (it.get("type") == "folder"),
                    "modified": it.get("updatedAt") or it.get("createdAt"),
                })
            cursor = (data.get("data") or {}).get("nextPageCursor") or ""
            if not cursor:
                break
        return out

    async def link_personal(self, file_id: str) -> dict:
        await self.ensure_ready()
        data = await self._personal_post("/file/getDownloadUrl", {"fileId": file_id})
        d = data.get("data") or {}
        cdn = d.get("cdnUrl") or ""
        url = cdn if (cdn and d.get("cdnSwitch")) else (d.get("url") or cdn)
        if not url:
            raise Yun139Error("没有拿到下载直链，可能是文件被审核或链接失效")
        return {"url": url, "size": 0}

    # ---------- 分享 ----------
    def _share_headers(self) -> dict:
        auth = self.authorization
        if auth and not auth.lower().startswith("basic "):
            auth = "Basic " + auth
        return {
            "User-Agent": _UA_PC,
            "Accept": "application/json, text/plain, */*",
            "Content-Type": "application/json;charset=UTF-8",
            "X-Deviceinfo": "||9|12.27.0|chrome|120.0.0.0|||windows 10|1920X526|zh-CN|||",
            "hcy-cool-flag": "1",
            "CMS-DEVICE": "default",
            "x-m4c-caller": "PC",
            "X-Yun-Api-Version": "v1",
            "Origin": "https://yun.139.com",
            "Referer": "https://yun.139.com/",
            "Authorization": auth,
        }

    async def _share_post(self, pathname: str, payload: dict) -> dict:
        body = _sorted_json(payload)
        iv = os.urandom(16)
        cipher = _aes_cbc_encrypt(body.encode(), _SHARE_AES_KEY, iv)
        wire = base64.b64encode(iv + cipher)
        url = SHARE_BASE + pathname
        r = await self._http.post(url, content=wire, headers=self._share_headers())
        text = r.text.strip()
        if text.startswith("{"):
            try:
                data = json.loads(text)
            except json.JSONDecodeError as e:
                raise Yun139Error(f"分享接口返回异常 JSON（HTTP {r.status_code}）") from e
        else:
            try:
                raw = base64.b64decode(text, validate=True)
            except ValueError as e:
                raise Yun139Error(f"分享接口返回异常（HTTP {r.status_code}）") from e
            if len(raw) < 16:
                raise Yun139Error("分享接口返回数据异常")
            try:
                data = json.loads(_aes_cbc_decrypt(raw[16:], _SHARE_AES_KEY, raw[:16]))
            except (ValueError, json.JSONDecodeError) as e:
                raise Yun139Error(f"分享接口解密失败（HTTP {r.status_code}）") from e
        # resultCode 才是权威结果码：参数不合法时服务端仍会回 success=true（如 200000409），
        # 只看 success 会把错误当成"空目录"，所以先校验 resultCode
        code = str(data.get("resultCode") or data.get("code") or "")
        if code and code != "0":
            raise Yun139Error(data.get("desc") or data.get("message")
                              or f"分享接口失败（resultCode={code}）")
        if data.get("success") is False:
            raise Yun139Error(data.get("message") or "分享接口失败（提取码错误或链接失效）")
        return data

    async def list_share(self, link_id: str, password: str, node_id: str = "root") -> list[dict]:
        await self.ensure_ready()
        pwd = password or self._share_pwd.get(link_id, "")
        data = await self._share_post("/richlifeApp/devapp/IOutLink/getOutLinkInfoV6", {
            "getOutLinkInfoReq": {
                "account": self.account,
                "linkID": link_id,
                "passwd": pwd,
                "pCaID": node_id or "root",
            }
        })
        d = data.get("data") or {}
        # 详情接口会把提取码回显出来，缓存后子目录/直链就不用再让用户填
        if not pwd and d.get("password"):
            self._share_pwd[link_id] = str(d["password"])
        out = []
        seen: set[str] = set()
        cursor = ""
        for _ in range(100):  # 单目录最多 1 万项，防止异常游标把接口拖死
            before = len(out)
            for ca in d.get("caLst") or []:
                ca_id = ca.get("caID") or ca.get("caId")
                if not ca_id or f"dir:{ca_id}" in seen:
                    continue
                seen.add(f"dir:{ca_id}")
                out.append({"id": f"dir:{ca_id}", "name": ca.get("caName") or "",
                            "size": 0, "is_dir": True, "modified": ca.get("udTime")})
            for co in d.get("coLst") or []:
                co_id = co.get("coID") or co.get("coId")
                if not co_id or f"file:{co_id}" in seen:
                    continue
                seen.add(f"file:{co_id}")
                out.append({"id": f"file:{co_id}", "name": co.get("coName") or "",
                            "size": int(co.get("coSize") or 0), "is_dir": False,
                            "modified": co.get("udTime")})
            cursor = str(d.get("nextPageCursor") or "")
            if not cursor or len(out) == before:
                break
            # 大目录（>100 项）服务端分页；游标无效时会返回同一页，靠 seen 去重后自然退出
            data = await self._share_post("/richlifeApp/devapp/IOutLink/getOutLinkInfoV6", {
                "getOutLinkInfoReq": {
                    "account": self.account,
                    "linkID": link_id,
                    "passwd": pwd,
                    "pCaID": node_id or "root",
                    "pageInfo": {"pageCursor": cursor, "pageSize": 100},
                }
            })
            d = data.get("data") or {}
            if not d:
                break
        return out

    async def link_share(self, link_id: str, password: str, co_id: str) -> dict:
        await self.ensure_ready()
        pwd = password or self._share_pwd.get(link_id, "")
        data = await self._share_post("/richlifeApp/devapp/IOutLink/dlFromOutLinkV3", {
            "dlFromOutLinkReqV3": {
                "account": self.account,
                "linkID": link_id,
                "passwd": pwd,
                "coIDLst": {"item": [co_id]},
            }
        })
        d = data.get("data") or {}
        ext = (d.get("extInfo") or {})
        url = ext.get("cdnDownloadUrl") or d.get("redrUrl") or d.get("downloadURL") or ""
        if not url:
            raise Yun139Error("分享文件没有返回直链（可能需要登录账号，或该分享禁止下载）")
        return {"url": url, "size": 0}

    # ---------- 统一入口 ----------
    def decode_id(self, fid: str) -> dict:
        """把面板使用的文件 ID 还原成上下文。

        个人云：纯 fileId；分享：s:<base64(json)>
        """
        if fid.startswith("s:"):
            try:
                raw = base64.urlsafe_b64decode(fid[2:] + "===")
                info = json.loads(raw)
            except (ValueError, json.JSONDecodeError) as e:
                raise Yun139Error(f"文件 ID 不合法：{e}") from e
            if not isinstance(info, dict) or not info.get("link"):
                raise Yun139Error("分享文件 ID 缺少必要字段")
            return info
        return {"kind": "personal", "file_id": fid}

    async def resolve_link(self, fid: str) -> dict:
        await self.ensure_ready()
        await self.refresh_token()
        info = self.decode_id(fid)
        if info.get("kind") == "share":
            co = str(info.get("co") or "")
            if not co or co in ("root", "None"):
                raise Yun139Error("这是分享目录 ID，不能直接下载，请选择具体文件")
            return await self.link_share(info["link"], info.get("pass", ""), co)
        return await self.link_personal(fid)

    # ---------- 邮箱 Cookie 快速登录 ----------
    @staticmethod
    def normalize_mail_cookies(raw: str) -> str:
        """接受三种输入：完整 Cookie、登录后完整 URL、或 sid/RMKEY 片段。

        appmail.mail.10086.cn 下拿不到 host-only 的 Os_Sso_Sid，但登录跳转 URL
        的 sid 参数就是它，所以这里直接从 URL 里还原，避免用户卡在抓 Cookie。
        """
        raw = (raw or "").strip()
        if not raw:
            return ""
        if raw.startswith("http") or ("sid=" in raw and "RMKEY=" in raw):
            parsed = urllib.parse.urlparse(raw)
            params = {}
            for part in (parsed.query, parsed.fragment):
                for k, v in urllib.parse.parse_qs(part).items():
                    params.setdefault(k, v[0])
            sid = params.get("sid") or params.get("Os_Sso_Sid") or ""
            rmkey = params.get("RMKEY") or params.get("rmkey") or ""
            if sid and rmkey:
                return f"Os_Sso_Sid={sid}; RMKEY={rmkey}"
        return raw

    @staticmethod
    def _cookie_value(cookies: str, name: str) -> str:
        for part in cookies.split(";"):
            k, _, v = part.strip().partition("=")
            if k == name:
                return v
        return ""

    async def fast_login(self) -> str:
        """用 mail.10086.cn 的 Os_Sso_Sid + RMKEY 换取授权串。"""
        sid = self._cookie_value(self.mail_cookies, "Os_Sso_Sid")
        rmkey = self._cookie_value(self.mail_cookies, "RMKEY")
        if not sid or not rmkey:
            raise Yun139Error("邮箱 Cookie 里缺少 Os_Sso_Sid 或 RMKEY")
        cguid = str(int(time.time() * 1000))
        url = (SSO_ARTIFACT + "?func="
               + urllib.parse.quote("umc:getArtifact") + f"&sid={sid}&cguid={cguid}")
        r = await self._http.post(url, content=b"", headers={
            "Cookie": f"RMKEY={self._cookie_value(self.mail_cookies, 'RMKEY')}",
            "Content-Type": "text/xml; charset=utf-8",
            "User-Agent": "okhttp/4.12.0",
        })
        dycpwd = ""
        try:
            j = r.json()
            dycpwd = ((j.get("var") or {}).get("artifact") or "")
        except json.JSONDecodeError:
            try:
                root = ET.fromstring(r.text)
                dycpwd = root.findtext(".//artifact") or ""
            except ET.ParseError:
                pass
        if not dycpwd:
            raise Yun139Error("邮箱 Cookie 已失效，换不到登录凭证；请重新抓取 Cookie")

        # step3：单点登录（两层 AES）
        body = _sorted_json({
            "clientkey_decrypt": "l3TryM&Q+X7@dzwk)qP",
            "clienttype": "886",
            "cpid": "507",
            "dycpwd": dycpwd,
            "extInfo": {"ifOpenAccount": "0"},
            "loginMode": "0",
            "msisdn": self.username,
            "pintype": "13",
            "secinfo": hashlib.sha1(f"fetion.com.cn:{dycpwd}".encode()).hexdigest().upper(),
            "version": "20250901",
        })
        key1 = bytes.fromhex(_KEY_HEX_1)
        iv = os.urandom(16)
        wire = base64.b64encode(iv + _aes_cbc_encrypt(body.encode(), key1, iv))
        r = await self._http.post(SSO_LOGIN, content=wire, headers={
            "hcy-cool-flag": "1",
            "x-huawei-channelSrc": "10246600",
            "x-MM-Source": "0",
            "x-DeviceInfo": "4|127.0.0.1|5|1.2.6|Xiaomi|23116PN5BC||02-00-00-00-00-00-00|android 15|1440x3200|android|||",
            "Content-Type": "text/plain;charset=UTF-8",
            "User-Agent": "okhttp/3.12.2",
        })
        outer_text = r.text.strip()
        if outer_text.startswith("{"):
            outer = json.loads(outer_text)
        else:
            raw = base64.b64decode(outer_text)
            outer = json.loads(_aes_cbc_decrypt(raw[16:], key1, raw[:16]))
        inner_hex = outer.get("data") or ""
        if not inner_hex:
            raise Yun139Error(outer.get("message") or "登录失败，可能是手机号与 Cookie 不匹配")
        final = json.loads(_aes_ecb_decrypt(bytes.fromhex(inner_hex), bytes.fromhex(_KEY_HEX_2)))
        auth_token = final.get("authToken") or ""
        account = final.get("account") or ""
        if not auth_token or not account:
            raise Yun139Error("登录失败了：没有返回 authToken")
        self.account = account
        self.authorization = base64.b64encode(f"pc:{account}:{auth_token}".encode()).decode()
        self._ready = False
        if self.save_cb:
            self.save_cb(self.authorization)
        return self.authorization
