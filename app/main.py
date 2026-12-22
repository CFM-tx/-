"""yun139-downloader 后端：单进程直连中国移动云盘，不再依赖 OpenList。"""

from __future__ import annotations

import base64
import hmac
import json
import os
import re
import shutil
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import config as cfgmod
from .downloader import Downloader
from .yun139 import Yun139Client, Yun139Error

STATIC_DIR = Path(__file__).parent / "static"
PANEL_PASSWORD = os.environ.get("PANEL_PASSWORD", "")
state: dict = {"dl": None, "cfg": None, "client": None}

LINK_RE = re.compile(r"/share/([A-Za-z0-9_\-]+)")


@asynccontextmanager
async def lifespan(app: FastAPI):
    cfg = cfgmod.load()
    cfg["_data_dir"] = str(cfgmod.DATA_DIR)
    state["cfg"] = cfg
    state["client"] = _make_client(cfg)
    state["dl"] = Downloader(cfg, resolver=state["client"].resolve_link)
    state["dl"].pump()
    yield
    await state["dl"].shutdown()
    await state["client"].close()


app = FastAPI(title="移动云下载器", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.middleware("http")
async def guard(request: Request, call_next):
    if PANEL_PASSWORD and request.url.path.startswith("/api"):
        key = request.headers.get("x-panel-key") or request.cookies.get("panel_key") or ""
        if not hmac.compare_digest(key, PANEL_PASSWORD):
            return JSONResponse({"detail": "面板密码错误"}, status_code=401)
    resp = await call_next(request)
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "no-referrer")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    return resp


def _bind_saver(client: Yun139Client, cfg: dict) -> Yun139Client:
    """把续期回调绑到“完整配置”上，避免用临时配置回写导致 config.json 被重置。"""
    def on_auth(auth: str):
        cfg["authorization"] = auth
        try:
            cfgmod.save(cfg)
        except Exception:  # noqa: BLE001,S110
            pass

    client.save_cb = on_auth
    return client


def _make_client(cfg: dict) -> Yun139Client:
    return _bind_saver(Yun139Client(cfg), cfg)


def dl() -> Downloader:
    return state["dl"]


def cfg() -> dict:
    return state["cfg"]


def enc_share(link: str, password: str, node: str) -> str:
    payload = json.dumps({"kind": "share", "link": link, "pass": password, "co": node},
                         ensure_ascii=False).encode()
    return "s:" + base64.urlsafe_b64encode(payload).decode().rstrip("=")


@app.get("/")
async def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/healthz")
async def healthz():
    return {"ok": True}


# ---------- 配置 ----------
@app.get("/api/config")
async def get_config():
    c = dict(cfg())
    c.pop("_data_dir", None)
    c.pop("recent_shares", None)  # 分享记录单独走 /api/shares，不在这里回传
    c["authorization_set"] = bool(c.get("authorization"))
    c["mail_cookies_set"] = bool(c.get("mail_cookies"))
    c["authorization"] = ""
    c["mail_cookies"] = ""
    c["panel_password_set"] = bool(PANEL_PASSWORD)
    return c


@app.post("/api/config")
async def set_config(payload: dict = Body(...)):  # noqa: B008
    c = cfg()
    if payload.get("download_root"):
        c["download_root"] = str(payload["download_root"]).strip()
    for key, cap in (("max_tasks", 8), ("threads", 32)):
        if payload.get(key) not in (None, ""):
            try:
                c[key] = max(1, min(cap, int(payload[key])))
            except (TypeError, ValueError):
                raise HTTPException(400, f"{key} 必须是数字")
    if "auto_start" in payload:
        c["auto_start"] = bool(payload["auto_start"])
    cfgmod.save(c)
    Path(c["download_root"]).mkdir(parents=True, exist_ok=True)
    dl().cfg = c
    return {"ok": True}


@app.post("/api/setup")
async def setup(payload: dict = Body(...)):  # noqa: B008
    """两种登录：粘贴授权串，或用邮箱 Cookie + 手机号快速登录。"""
    c = cfg()
    mode = payload.get("mode") or ("authorization" if payload.get("authorization") else "cookies")
    # 面板留空表示沿用已保存的凭据，避免每次改下载设置都要重新抓一遍
    tmp_cfg = {
        "authorization": str(payload.get("authorization") or "").strip()
        or (c.get("authorization") or ""),
        "mail_cookies": str(payload.get("mail_cookies") or "").strip()
        or (c.get("mail_cookies") or ""),
        "username": str(payload.get("username") or "").strip()
        or (c.get("username") or ""),
    }
    # 用临时凭据做验证，但续期回调写回完整配置 c，不能写 tmp_cfg
    client = _bind_saver(Yun139Client(tmp_cfg), c)
    try:
        if mode == "cookies":
            if not tmp_cfg["mail_cookies"] or not tmp_cfg["username"]:
                raise Yun139Error("邮箱 Cookie 和手机号都要填")
            await client.fast_login()
        if not client.authorization:
            raise Yun139Error("没有可用的授权串")
        await client.ensure_ready()
        items = await client.list_personal("root")
    except Yun139Error as e:
        await client.close()
        return JSONResponse({"ok": False, "message": str(e)}, status_code=200)

    c["authorization"] = client.authorization
    c["mail_cookies"] = tmp_cfg["mail_cookies"]
    c["username"] = tmp_cfg["username"]
    cfgmod.save(c)

    old = state.get("client")
    state["client"] = client
    dl().resolver = client.resolve_link
    if old is not None and old is not client:
        try:
            await old.close()
        except Exception:  # noqa: BLE001,S110
            pass
    return {"ok": True, "account": client.account, "root_items": len(items)}


@app.get("/api/status")
async def status():
    c = cfg()
    info = {"download_root": c["download_root"], "max_tasks": c["max_tasks"],
            "threads": c["threads"], "ready": False, "account": ""}
    client = state["client"]
    try:
        await client.ensure_ready()
        info["ready"] = True
        acct = client.account
        info["account"] = acct[:3] + "****" + acct[-4:] if len(acct) >= 7 else acct
    except Exception as e:  # noqa: BLE001
        info["error"] = str(e)
    try:
        du = shutil.disk_usage(c["download_root"])
        info["disk"] = {"total": du.total, "used": du.used, "free": du.free}
    except OSError:
        info["disk"] = None
    return info


# ---------- 浏览 ----------
@app.get("/api/browse")
async def browse(id: str = "", link: str = "", password: str = ""):
    client = state["client"]
    try:
        if link:
            root = enc_share(link, password, "root")
            items = await client.list_share(link, password, "root")
            return {"id": root, "items": _share_items(items, link, password)}
        fid = id or "root"
        info = client.decode_id(fid)
        if info.get("kind") == "share":
            items = await client.list_share(info["link"], info.get("pass", ""), info.get("co", "root"))
            return {"id": fid, "items": _share_items(items, info["link"], info.get("pass", ""))}
        items = await client.list_personal(fid)
        items.sort(key=lambda x: (not x["is_dir"], x["name"] or ""))
        return {"id": fid, "items": items}
    except Yun139Error as e:
        raise HTTPException(502, str(e))


def _share_items(items: list[dict], link: str, password: str) -> list[dict]:
    out = []
    for it in items:
        node = it["id"].split(":", 1)[1]
        out.append({"id": enc_share(link, password, node), "name": it["name"],
                    "size": it["size"], "is_dir": it["is_dir"], "modified": it["modified"]})
    out.sort(key=lambda x: (not x["is_dir"], x["name"] or ""))
    return out


# ---------- 分享 ----------
def parse_share_link(raw: str) -> str:
    raw = (raw or "").strip()
    if not raw:
        return ""
    m = LINK_RE.search(raw)
    if m:
        return m.group(1)
    if raw.startswith("http"):
        for key in ("shareId=", "linkId="):
            if key in raw:
                return raw.split(key, 1)[1].split("&")[0]
        return ""
    return re.sub(r"[^A-Za-z0-9_\-]", "", raw)[:200]


@app.post("/api/share")
async def add_share(payload: dict = Body(...)):  # noqa: B008
    link = parse_share_link(payload.get("link", ""))
    if not link:
        raise HTTPException(400, "分享链接格式不对，应形如 https://yun.139.com/w/#/share/xxxx")
    password = str(payload.get("password") or "").strip()
    client = state["client"]
    try:
        items = await client.list_share(link, password, "root")
    except Yun139Error as e:
        raise HTTPException(502, str(e))
    recent = cfg().setdefault("recent_shares", [])
    if not any(s.get("link") == link for s in recent):
        recent.insert(0, {"link": link, "password": password, "count": len(items)})
        cfg()["recent_shares"] = recent[:20]
        cfgmod.save(cfg())
    return {"ok": True, "id": enc_share(link, password, "root"),
            "items": _share_items(items, link, password)}


@app.get("/api/shares")
async def list_shares():
    # 不回传提取码本身，只告诉前端有没有；打开时由服务端取
    return [{"link": s.get("link", ""), "count": s.get("count", 0),
             "has_password": bool(s.get("password"))}
            for s in (cfg().get("recent_shares") or [])]


@app.post("/api/shares/{index}/open")
async def open_share(index: int):
    recent = cfg().get("recent_shares") or []
    if not (0 <= index < len(recent)):
        raise HTTPException(404, "分享记录不存在")
    link = recent[index].get("link") or ""
    password = recent[index].get("password") or ""
    try:
        items = await state["client"].list_share(link, password, "root")
    except Yun139Error as e:
        raise HTTPException(502, str(e))
    return {"ok": True, "id": enc_share(link, password, "root"),
            "items": _share_items(items, link, password)}


@app.delete("/api/shares")
async def drop_share(index: int = 0):
    recent = cfg().get("recent_shares") or []
    if 0 <= index < len(recent):
        recent.pop(index)
        cfgmod.save(cfg())
    return {"ok": True}


# ---------- 任务 ----------
@app.get("/api/tasks")
async def list_tasks():
    return dl().list_views()


@app.post("/api/tasks")
async def create_tasks(payload: dict = Body(...)):  # noqa: B008
    files = payload.get("files") or []
    if isinstance(files, str):
        files = [{"file_id": files}]
    if not isinstance(files, list) or not files:
        raise HTTPException(400, "files 不能为空")
    clean = []
    for item in files:
        if not isinstance(item, dict) or not item.get("file_id"):
            raise HTTPException(400, "每个文件都需要 file_id")
        try:
            size = max(0, int(item.get("size") or 0))
        except (TypeError, ValueError):
            size = 0
        clean.append({"file_id": str(item["file_id"]),
                      "name": str(item.get("name") or ""),
                      "size": size})
    # 目标目录固定为配置里的 download_root，不接受客户端传来的任意路径
    views = await dl().add(clean)
    if not views:
        raise HTTPException(409, "这些文件已经在任务队列里了")
    return {"ok": True, "tasks": views}


@app.post("/api/tasks/{tid}/{action}")
async def task_action(tid: str, action: str, purge: bool = False):
    try:
        if action == "pause":
            return await dl().pause(tid)
        if action == "resume":
            return await dl().resume(tid)
        if action == "cancel":
            return await dl().cancel(tid)
        if action == "delete":
            await dl().delete(tid, purge=purge)
            return {"ok": True}
    except KeyError:
        raise HTTPException(404, "任务不存在")
    raise HTTPException(400, f"未知操作 {action}")


@app.post("/api/tasks/clear-finished")
async def clear_finished():
    for tid, t in list(dl().tasks.items()):
        if t["status"] in ("completed", "canceled"):
            await dl().delete(tid, purge=False)
    return {"ok": True}
