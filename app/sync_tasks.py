"""同步任务：把 139 网盘目录增量下载到本地。

只做「云端 → 本地」单向新增：
- 本地已存在且大小一致的文件跳过；
- 本地缺失的文件建普通下载任务，沿用下载队列、限速、重试与断点续传；
- 不覆盖、不删除本地已有文件，也不删除云端文件。
"""

from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from pathlib import Path

from . import logs
from .downloader import safe_name
from .yun139 import Yun139Error

MAX_DEPTH = 12
MIN_INTERVAL = 5
MAX_INTERVAL = 10080
MIN_FILES = 1
MAX_FILES = 500


def normalize_local_dir(raw: str) -> str:
    """本地子目录只允许相对路径，逐段清理，避免 ../ 或绝对路径。"""
    parts = [p for p in str(raw or "").replace("\\", "/").split("/")
             if p.strip() and p.strip() not in (".", "..")]
    safe = [safe_name(p) for p in parts[:5]]
    return "/".join(safe) or "139同步"


class SyncManager:
    def __init__(self, cfg: dict, client, downloader):
        self.cfg = cfg
        # 允许传 getter：setup 登录后会替换 state["client"]
        self._client_source = client
        self.dl = downloader
        self.path = Path(cfg.get("_data_dir", "/data")) / "syncs.json"
        self.tasks: dict[str, dict] = {}
        self._running: dict[str, asyncio.Task] = {}
        self._save_lock = asyncio.Lock()
        self._loop_task: asyncio.Task | None = None
        self._closing = False
        self._load()

    @property
    def client(self):
        return self._client_source() if callable(self._client_source) else self._client_source

    # ---------- 持久化 ----------
    def _load(self):
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text("utf-8"))
        except (json.JSONDecodeError, OSError):
            return
        for item in data.get("tasks", []):
            if not item.get("id"):
                continue
            item["running"] = False
            if item.get("last_status") == "syncing":
                item["last_status"] = "idle"
            item.setdefault("next_run", 0)
            self.tasks[item["id"]] = item

    async def _save(self):
        async with self._save_lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            payload = {"tasks": list(self.tasks.values())}
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), "utf-8")
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.path)

    # ---------- 生命周期 ----------
    async def start(self):
        self._closing = False
        self._loop_task = asyncio.create_task(self._loop())

    async def stop(self):
        self._closing = True
        if self._loop_task:
            self._loop_task.cancel()
            try:
                await self._loop_task
            except asyncio.CancelledError:
                pass
        for at in list(self._running.values()):
            at.cancel()
        for at in list(self._running.values()):
            try:
                await at
            except asyncio.CancelledError:
                pass
            except Exception as e:  # noqa: BLE001
                logs.add("warn", "同步任务停止异常", str(e))
        self._running.clear()

    async def _loop(self):
        while not self._closing:
            now = time.time()
            for tid, t in list(self.tasks.items()):
                if not t.get("enabled") or tid in self._running:
                    continue
                if float(t.get("next_run") or 0) <= now:
                    try:
                        self.start_run(tid)
                    except RuntimeError:
                        pass
            await asyncio.sleep(20)

    # ---------- 查询 ----------
    def view(self, t: dict) -> dict:
        if not t.get("enabled"):
            status = "disabled"
        elif t["id"] in self._running:
            status = "syncing"
        else:
            status = t.get("last_status") or "idle"
        return {
            "id": t["id"],
            "name": t["name"],
            "remote_path": t["remote_path"],
            "folder_id": t["folder_id"],
            "local_dir": t["local_dir"],
            "interval_min": t["interval_min"],
            "max_per_run": t["max_per_run"],
            "enabled": bool(t["enabled"]),
            "status": status,
            "last_run": t.get("last_run") or 0,
            "last_status": t.get("last_status") or "idle",
            "last_error": t.get("last_error") or "",
            "last_new": t.get("last_new") or 0,
            "last_exists": t.get("last_exists") or 0,
            "last_changed": t.get("last_changed") or 0,
            "last_scanned": t.get("last_scanned") or 0,
            "next_run": t.get("next_run") or 0,
            "created": t.get("created") or 0,
        }

    def list_views(self) -> list[dict]:
        return [self.view(t) for t in
                sorted(self.tasks.values(), key=lambda x: x.get("created") or 0, reverse=True)]

    def get(self, tid: str) -> dict:
        t = self.tasks.get(tid)
        if not t:
            raise KeyError(tid)
        return t

    # ---------- 目录解析 ----------
    async def resolve_remote(self, remote_path: str) -> tuple[str, str]:
        """把 /目录/子目录 解析成 folderId，并返回规范化后的展示路径。"""
        raw = str(remote_path or "").strip().strip("/")
        parts = [p.strip() for p in raw.split("/") if p.strip()]
        fid = "root"
        names: list[str] = []
        for part in parts:
            items = await self.client.list_personal(fid)
            matches = [i for i in items if i.get("is_dir") and i.get("name") == part]
            if not matches:
                raise Yun139Error(f"网盘目录里找不到「{part}」")
            if len(matches) > 1:
                raise Yun139Error(f"「{part}」下有多个同名目录，请改用更精确的路径")
            fid = matches[0]["id"]
            names.append(part)
        return fid, "/" + "/".join(names) if names else "/"

    # ---------- 增删改 ----------
    @staticmethod
    def _clean_payload(payload: dict, partial: bool = False) -> dict:
        out = {}
        if not partial or "name" in payload:
            out["name"] = str(payload.get("name") or "").strip()[:60]
        if not partial or "remote_path" in payload:
            out["remote_path"] = str(payload.get("remote_path") or "/").strip()[:500] or "/"
        if not partial or "local_dir" in payload:
            out["local_dir"] = normalize_local_dir(payload.get("local_dir"))
        if not partial or "interval_min" in payload:
            try:
                out["interval_min"] = max(MIN_INTERVAL, min(MAX_INTERVAL,
                                                           int(payload.get("interval_min") or 60)))
            except (TypeError, ValueError):
                raise ValueError("同步间隔必须是数字（分钟）")
        if not partial or "max_per_run" in payload:
            try:
                out["max_per_run"] = max(MIN_FILES, min(MAX_FILES,
                                                        int(payload.get("max_per_run") or 50)))
            except (TypeError, ValueError):
                raise ValueError("单次最多新建任务数必须是数字")
        if not partial or "enabled" in payload:
            out["enabled"] = bool(payload.get("enabled", True))
        return out

    async def create(self, payload: dict) -> dict:
        clean = self._clean_payload(payload)
        fid, remote_path = await self.resolve_remote(clean["remote_path"])
        for t in self.tasks.values():
            if t["folder_id"] == fid and t["local_dir"] == clean["local_dir"]:
                raise ValueError("同一个网盘目录和本地目录已有同步任务")
        now = time.time()
        if not clean["name"]:
            clean["name"] = remote_path.strip("/").split("/")[-1] or "139 同步"
        t = {
            "id": uuid.uuid4().hex[:12],
            **clean,
            "remote_path": remote_path,
            "folder_id": fid,
            "created": now,
            "last_run": 0,
            "last_status": "idle",
            "last_error": "",
            "last_new": 0,
            "last_exists": 0,
            "last_changed": 0,
            "last_scanned": 0,
            "next_run": now if clean["enabled"] else 0,
        }
        self.tasks[t["id"]] = t
        await self._save()
        logs.add("info", "已创建同步任务",
                 f"{t['name']}：{t['remote_path']} → {t['local_dir']}，每 {t['interval_min']} 分钟")
        return self.view(t)

    async def update(self, tid: str, payload: dict) -> dict:
        t = self.get(tid)
        clean = self._clean_payload(payload, partial=True)
        if "remote_path" in clean:
            fid, remote_path = await self.resolve_remote(clean["remote_path"])
            clean["folder_id"] = fid
            clean["remote_path"] = remote_path
        t.update(clean)
        if "enabled" in clean:
            t["next_run"] = time.time() if clean["enabled"] else 0
        if "interval_min" in clean and clean["enabled"]:
            t["next_run"] = time.time() + clean["interval_min"] * 60
        t["updated"] = time.time()
        await self._save()
        return self.view(t)

    async def remove(self, tid: str):
        self.get(tid)
        at = self._running.get(tid)
        if at:
            at.cancel()
        self.tasks.pop(tid, None)
        await self._save()
        logs.add("info", "已删除同步任务", tid)

    # ---------- 执行 ----------
    def start_run(self, tid: str) -> dict:
        t = self.get(tid)
        if tid in self._running:
            raise RuntimeError("这个同步任务正在运行")
        t["last_status"] = "syncing"
        t["last_error"] = ""
        t["next_run"] = time.time() + int(t["interval_min"]) * 60
        at = asyncio.create_task(self._run(tid))
        self._running[tid] = at
        at.add_done_callback(lambda _f, _tid=tid: self._running.pop(_tid, None))
        return self.view(t)

    async def _run(self, tid: str):
        t = self.tasks.get(tid)
        if not t:
            return
        logs.add("info", "开始同步", f"{t['name']}：{t['remote_path']}")
        try:
            counts = await self._scan(t)
            t["last_status"] = "ok"
            t["last_error"] = ""
            logs.add("success", "同步完成",
                     f"{t['name']}：扫描 {counts['scanned']} 个文件，新建 {counts['new']} 个下载任务，"
                     f"已存在 {counts['exists']} 个，大小不一致 {counts['changed']} 个")
        except asyncio.CancelledError:
            t["last_status"] = "idle"
            t["last_error"] = "已取消"
            await self._save()
            raise
        except Exception as e:  # noqa: BLE001
            t["last_status"] = "error"
            t["last_error"] = str(e)
            logs.add("error", "同步失败", f"{t['name']}：{e}")
        finally:
            t["last_run"] = time.time()
            t["next_run"] = time.time() + int(t["interval_min"]) * 60
            t["last_new"] = locals().get("counts", {}).get("new", 0)
            t["last_exists"] = locals().get("counts", {}).get("exists", 0)
            t["last_changed"] = locals().get("counts", {}).get("changed", 0)
            t["last_scanned"] = locals().get("counts", {}).get("scanned", 0)
            await self._save()

    async def _scan(self, t: dict) -> dict:
        root = Path(self.cfg.get("download_root", "/downloads")) / t["local_dir"]
        try:
            root.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            raise Yun139Error(f"本地目录不可写：{root}（{e.strerror or e}）") from e
        counts = {"scanned": 0, "new": 0, "exists": 0, "changed": 0}
        limit = int(t.get("max_per_run") or 50)
        batches: list[tuple[Path, list[dict]]] = []
        planned = 0

        async def walk(fid: str, dest: Path, depth: int):
            nonlocal planned
            if depth > MAX_DEPTH or planned >= limit:
                return
            items = await self.client.list_personal(fid)
            files: list[dict] = []
            for it in items:
                name = safe_name(it.get("name") or "")
                if it.get("is_dir"):
                    sub = dest / name
                    try:
                        sub.mkdir(parents=True, exist_ok=True)
                    except OSError as e:
                        raise Yun139Error(f"本地目录不可写：{sub}（{e.strerror or e}）") from e
                    await walk(it["id"], sub, depth + 1)
                    continue
                counts["scanned"] += 1
                local = dest / name
                if local.exists():
                    remote_size = int(it.get("size") or 0)
                    if remote_size and local.stat().st_size == remote_size:
                        counts["exists"] += 1
                    else:
                        counts["changed"] += 1
                    continue
                files.append({"file_id": it["id"], "name": name,
                              "size": int(it.get("size") or 0)})
                planned += 1
                if planned >= limit:
                    break
            if files:
                batches.append((dest, files))

        await walk(t["folder_id"], root, 0)
        for dest, files in batches:
            if counts["new"] >= limit:
                break
            remaining = limit - counts["new"]
            views = await self.dl.add(files[:remaining], dest_dir=str(dest))
            counts["new"] += len([v for v in views if v.get("status") != "skipped"])
        return counts
