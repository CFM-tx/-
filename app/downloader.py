"""多线程分段下载引擎（夸克式下载队列 + 断点续传）。

要点：
- 每次开跑都向 139 重新取一次直链（直链有时效，续传时旧链接会失效）
- 先探测是否支持 Range：支持就分段并发，不支持就整条流单线程下载
- .part 文件 + .parts.json 记录每段进度，暂停 / 重启面板都能续传
- 全局任务并发数 + 单任务分段数都可配
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import time
import uuid
from pathlib import Path

import aiofiles
import httpx

from . import logs
from .yun139 import Yun139Error

READ_SIZE = 256 * 1024
MIN_PIECE = 4 * 1024 * 1024
MAX_PIECE = 64 * 1024 * 1024
GB = 1024 * 1024 * 1024


def safe_name(name: str) -> str:
    name = (name or "").strip().replace("/", "_").replace("\\", "_")
    name = re.sub(r"[\x00-\x1f\x7f:*?\"<>|]", "_", name)
    name = name.strip(". ")
    if not name:
        return "未命名文件"
    # 按 UTF-8 字节截断：Linux 单文件名单个组件上限 255 字节
    raw = name.encode("utf-8")
    if len(raw) > 200:
        name = raw[:200].decode("utf-8", "ignore").strip(". ") or "未命名文件"
    return name


class TaskPaused(Exception):
    pass


class TaskCanceled(Exception):
    pass


class Downloader:
    def __init__(self, cfg: dict, resolver=None):
        self.cfg = cfg
        # resolver(file_id) -> {"url": ..., "size": ...}
        self.resolver = resolver
        self.state_path = Path(self.cfg.get("_data_dir", "/data")) / "tasks.json"
        self.tasks: dict[str, dict] = {}
        self.running: dict[str, asyncio.Task] = {}
        self.http = httpx.AsyncClient(timeout=httpx.Timeout(30.0, read=60.0),
                                     follow_redirects=True, limits=httpx.Limits(
                                         max_connections=64, max_keepalive_connections=32))
        self._save_lock = asyncio.Lock()
        self._rate_lock = asyncio.Lock()
        self._rate_next = 0.0
        self._closing = False
        self._load()

    # ---------- 持久化 ----------
    def _load(self):
        if not self.state_path.exists():
            return
        try:
            data = json.loads(self.state_path.read_text("utf-8"))
        except (json.JSONDecodeError, OSError):
            return
        for item in data.get("tasks", []):
            if not item.get("id"):
                continue
            # 上次没跑完的，重启后回到队列
            if item.get("status") in ("running", "queued"):
                item["status"] = "queued" if self.cfg.get("auto_start", True) else "paused"
            elif item.get("status") == "pausing":
                item["status"] = "paused"
            item["speed"] = 0
            item.pop("cancel_requested", None)
            item.pop("pause_requested", None)
            self.tasks[item["id"]] = item
        self._prune_history()

    async def _save(self):
        async with self._save_lock:
            snapshot = {"tasks": [{k: v for k, v in t.items()
                                  if k not in ("raw_url", "pause_requested", "cancel_requested")}
                                 for t in self.tasks.values()]}
            text = json.dumps(snapshot, ensure_ascii=False)

            def write():
                self.state_path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.state_path.with_suffix(".tmp")
                tmp.write_text(text, "utf-8")
                os.chmod(tmp, 0o600)
                os.replace(tmp, self.state_path)

            await asyncio.to_thread(write)

    # ---------- 任务管理 ----------
    def view(self, t: dict) -> dict:
        total = t.get("size") or 0
        loaded = t.get("loaded") or 0
        pct = round(loaded * 100 / total, 1) if total > 0 else 0
        eta = None
        if t.get("speed") and total and loaded < total:
            eta = int((total - loaded) / t["speed"])
        return {
            "id": t["id"],
            "name": t["name"],
            "file_id": t.get("file_id", ""),
            "dest": t["dest"],
            "size": total,
            "loaded": loaded,
            "percent": min(pct, 100.0) if t["status"] == "completed" else pct,
            "speed": round(t.get("speed") or 0),
            "status": t["status"],
            "error": t.get("error") or "",
            "threads": t.get("threads"),
            "eta": eta,
            "created": t.get("created"),
            "updated": t.get("updated"),
        }

    def list_views(self) -> list[dict]:
        return [self.view(t) for t in sorted(self.tasks.values(), key=lambda x: x.get("created", 0))]

    async def add(self, files: list[dict], dest_dir: str | None = None) -> list[dict]:
        added = []
        target = Path(dest_dir or self.cfg.get("download_root", "/downloads"))
        # 先落地探测，把「目录不可写」变成可读错误，而不是任务跑了半天才失败
        try:
            target.mkdir(parents=True, exist_ok=True)
            probe = target / ".write-test"
            probe.write_text("", "utf-8")
            probe.unlink()
        except OSError as e:
            raise Yun139Error(f"下载目录不可写：{target}（{e.strerror or e}），"
                              "请确认容器运行用户对 /downloads 有写权限") from e
        for item in files:
            fid = str(item.get("file_id") or "").strip()
            if not fid:
                continue
            # 同一文件已在队列里就别重复建，避免两个任务抢同一个 .part
            if any(v["file_id"] == fid and v["status"] not in ("completed", "canceled", "failed")
                   for v in self.tasks.values()):
                continue
            name = safe_name(item.get("name") or fid)
            dest, skip_reason = self._pick_dest(target, name)
            t = {
                "id": uuid.uuid4().hex[:12],
                "name": name,
                "file_id": fid,
                "size": int(item.get("size") or 0),
                "dest": str(dest),
                "loaded": 0,
                "speed": 0,
                "status": ("skipped" if skip_reason else
                             ("queued" if self.cfg.get("auto_start", True) else "paused")),
                "error": skip_reason,
                "threads": int(self.cfg.get("threads") or 8),
                "created": time.time(),
                "updated": time.time(),
                "raw_url": "",
                "pieces": [],
            }
            self.tasks[t["id"]] = t
            added.append(t)
        self._prune_history()
        for t in added:
            if t["status"] == "skipped":
                logs.add("warn", "下载已跳过", f"{t['name']}：{t['error']}")
            else:
                logs.add("info", "已加入下载任务", f"{t['name']} → {t['dest']}")
        await self._save()
        self.pump()
        return [self.view(t) for t in added]

    def _prune_history(self):
        limit = int(self.cfg.get("max_history") or 0)
        if limit <= 0:
            return
        terminal = [t for t in self.tasks.values()
                    if t.get("status") in ("completed", "failed", "canceled", "skipped")]
        if len(terminal) <= limit:
            return
        terminal.sort(key=lambda x: x.get("created") or 0)
        excess = terminal[:len(terminal) - limit]
        for t in excess:
            self.tasks.pop(t["id"], None)
        if excess:
            logs.add("info", "已清理历史任务", f"超出保留上限 {limit} 条，移除 {len(excess)} 条记录（不删成品）")

    def _pick_dest(self, target: Path, name: str) -> tuple[Path, str]:
        """按 name_conflict 返回目标路径；第二个值是跳过原因（空串表示正常）。"""
        dest = target / name
        mode = self.cfg.get("name_conflict") or "rename"
        used = {t["dest"] for t in self.tasks.values()}
        occupied = (str(dest) in used or dest.exists()
                    or Path(str(dest) + ".parts").exists())
        if mode == "overwrite":
            if str(dest) in used or Path(str(dest) + ".parts").exists():
                return dest, "同一目标正被其他任务或残留分段占用，已跳过"
            return dest, ""
        if mode == "skip" and occupied:
            return dest, "目标文件已存在，按「跳过」设置不下载"
        return self._unique_dest(dest), ""

    def _unique_dest(self, dest: Path, exclude_id: str | None = None) -> Path:
        used = {t["dest"] for tid, t in self.tasks.items() if tid != exclude_id}

        def free(p: Path) -> bool:
            # 磁盘上已存在、队列里已被别的任务占用、或残留 .parts，都算不可用
            return (str(p) not in used and not p.exists()
                    and not Path(str(p) + ".parts").exists())

        if free(dest):
            return dest
        stem, suffix = dest.stem, dest.suffix
        for i in range(1, 1000):
            cand = dest.with_name(f"{stem} ({i}){suffix}")
            if free(cand):
                return cand
        return dest.with_name(f"{stem} ({int(time.time())}){suffix}")

    async def pause(self, tid: str) -> dict:
        t = self.tasks.get(tid)
        if not t:
            raise KeyError(tid)
        if t["status"] == "running":
            t["pause_requested"] = True
            t["status"] = "pausing"
        elif t["status"] == "queued":
            t["status"] = "paused"
        await self._save()
        logs.add("info", "任务已暂停", t["name"])
        return self.view(t)

    async def resume(self, tid: str) -> dict:
        t = self.tasks.get(tid)
        if not t:
            raise KeyError(tid)
        if t["status"] in ("paused", "failed", "pausing"):
            t["pause_requested"] = False
            t["cancel_requested"] = False
            t["status"] = "queued"
            t["error"] = ""
        await self._save()
        logs.add("info", "任务继续", t["name"])
        self.pump()
        return self.view(t)

    async def cancel(self, tid: str, purge: bool = True) -> dict:
        t = self.tasks.get(tid)
        if not t:
            raise KeyError(tid)
        t["cancel_requested"] = True
        if t["status"] in ("queued", "paused", "failed"):
            self._cleanup_files(t)
            t["status"] = "canceled"
        await self._save()
        logs.add("warn", "任务已取消", t["name"])
        return self.view(t)

    async def delete(self, tid: str, purge: bool = False) -> None:
        t = self.tasks.get(tid)
        if not t:
            return
        t["cancel_requested"] = True
        at = self.running.get(tid)
        if at:
            at.cancel()
            await asyncio.sleep(0.2)
        if purge:
            self._cleanup_files(t)
        else:
            self._cleanup_partials(t)
        self.tasks.pop(tid, None)
        await self._save()

    def _cleanup_partials(self, t: dict):
        for suffix in (".parts", ".parts.json"):
            p = Path(t["dest"] + suffix)
            try:
                if p.exists() and p.is_file():
                    p.unlink()
            except OSError:
                pass

    def _cleanup_files(self, t: dict):
        for suffix in ("", ".parts", ".parts.json"):
            p = Path(t["dest"] + suffix)
            try:
                if p.exists() and p.is_file():
                    p.unlink()
            except OSError:
                pass

    # ---------- 调度 ----------
    def pump(self):
        if self._closing:
            return
        max_tasks = max(1, int(self.cfg.get("max_tasks") or 2))
        for tid, t in list(self.tasks.items()):
            if len(self.running) >= max_tasks:
                break
            if tid in self.running:
                continue
            if t["status"] == "queued":
                at = asyncio.create_task(self._run(tid))
                self.running[tid] = at
                at.add_done_callback(lambda _f, _tid=tid: self._on_done(_tid))

    def _on_done(self, tid: str):
        self.running.pop(tid, None)
        self.pump()

    async def shutdown(self):
        # 先停止调度，避免取消过程中 pump 又拉起下一个任务
        self._closing = True
        for at in self.running.values():
            at.cancel()
        if self.running:
            await asyncio.gather(*self.running.values(), return_exceptions=True)
        # 逐个任务在 finally 里已落盘，这里再存一次兜底，保证 SIGTERM 后任务状态完整
        try:
            await self._save()
        except Exception:  # noqa: BLE001,S110
            pass
        await self.http.aclose()

    # ---------- 核心下载 ----------
    async def _run(self, tid: str):
        t = self.tasks[tid]
        t["status"] = "running"
        t["updated"] = time.time()
        logs.add("info", "开始下载", f"{t['name']} → {t['dest']}，{t.get('threads')} 线程")
        await self._save()
        try:
            await self._download(t)
        except TaskPaused:
            t["status"] = "paused"
            t["speed"] = 0
        except TaskCanceled:
            self._cleanup_files(t)
            t["status"] = "canceled"
            t["speed"] = 0
        except asyncio.CancelledError:
            t["status"] = "paused"
            t["speed"] = 0
            await self._save()
            raise
        except Exception as e:  # noqa: BLE001
            t["status"] = "failed"
            if isinstance(e, OSError):
                t["error"] = f"写盘失败：{e.strerror or e}（检查下载目录权限与剩余空间）"
            else:
                t["error"] = str(e)[:300]
            t["speed"] = 0
        finally:
            t["updated"] = time.time()
            t.pop("pause_requested", None)
            if t["status"] == "completed":
                logs.add("success", "下载完成", f"{t['name']}，{t['size'] / GB:.2f}GB → {t['dest']}")
            elif t["status"] == "failed":
                logs.add("error", "下载失败", f"{t['name']}：{t.get('error') or '未知错误'}")
            await self._save()

    async def _download(self, t: dict):
        part = Path(t["dest"] + ".parts")
        parts_meta = Path(t["dest"] + ".parts.json")
        if not self.resolver:
            raise Yun139Error("下载器没有配置直链解析器")

        info = await self.resolver(t["file_id"])
        if not info.get("url"):
            raise Yun139Error("没有拿到下载直链，可能是授权过期或文件不可下载")
        t["raw_url"] = info["url"]
        if info.get("size"):
            t["size"] = int(info["size"])
        t["name"] = t["name"] or safe_name(t["file_id"])
        if t.get("size"):
            reserve = max(0, int(self.cfg.get("reserve_gb") or 0)) * GB
            free = self.disk_free(str(Path(t["dest"]).parent))
            if free and free < int(t["size"]) + reserve:
                raise Yun139Error(
                    f"磁盘空间不足：文件 {t['size'] / GB:.2f}GB + 预留 {reserve / GB:g}GB，"
                    f"剩余 {free / GB:.2f}GB")

        attempts = 1 + max(0, int(self.cfg.get("retry_count") or 0))
        interval = max(1, int(self.cfg.get("retry_interval") or 30))
        for attempt in range(attempts):
            try:
                await self._attempt(t, part, parts_meta)
                return
            except (httpx.HTTPError, Yun139Error) as e:
                if attempt >= attempts - 1:
                    raise
                logs.add("warn", "下载中断，准备重试",
                         f"{t['name']} 第 {attempt + 1}/{attempts} 次失败：{e}；{interval}s 后重试")
                # 直链有时效，重新取一次再续
                info = await self.resolver(t["file_id"])
                if info.get("url"):
                    t["raw_url"] = info["url"]
                await asyncio.sleep(interval)

    async def _attempt(self, t: dict, part: Path, parts_meta: Path):
        url = t["raw_url"]
        size = int(t.get("size") or 0)

        ranged = await self._supports_range(t, url)
        if ranged and size > 0:
            pieces = self._load_pieces(parts_meta, size, t)
            if not part.exists():
                part.parent.mkdir(parents=True, exist_ok=True)
                with open(part, "wb") as f:  # noqa: ASYNC230
                    f.truncate(size)
                for p in pieces:
                    p["done"] = 0
            t["pieces"] = pieces
            await self._run_ranged(t, url, part, pieces, parts_meta)
        else:
            # 单线程整条流：不支持 Range 时不保留断点，只能重下
            await self._run_single(t, url, part, size)

        await self._finalize(t, part, parts_meta)

    async def _supports_range(self, t: dict, url: str) -> bool:
        headers = self._auth_headers(url, t)
        headers["Range"] = "bytes=0-0"
        try:
            async with self.http.stream("GET", url, headers=headers) as r:
                code = r.status_code
        except httpx.HTTPError as e:
            raise Yun139Error(f"探测直链失败：{e}")
        if code == 206:
            return True
        if code == 200:
            return False
        if code in (401, 403):
            raise Yun139Error(f"直链鉴权失败（HTTP {code}），授权可能已过期，请重新登录")
        raise Yun139Error(f"直链不可用（HTTP {code}）")

    def _auth_headers(self, url: str, t: dict) -> dict:
        """直链都在 139 的 CDN 上，不带任何本地凭据，避免泄漏。"""
        return {"User-Agent": "yun139-downloader/1.0"}

    def _load_pieces(self, meta_path: Path, size: int, t: dict) -> list[dict]:
        threads = max(1, int(t.get("threads") or 8))
        if meta_path.exists():
            try:
                meta = json.loads(meta_path.read_text("utf-8"))
                if meta.get("size") == size and meta.get("pieces"):
                    return meta["pieces"]
            except (json.JSONDecodeError, OSError):
                pass
        piece_size = max(MIN_PIECE, min(MAX_PIECE, size // max(1, threads * 4)))
        pieces = []
        pos = 0
        while pos < size:
            end = min(pos + piece_size - 1, size - 1)
            pieces.append({"start": pos, "end": end, "done": 0})
            pos = end + 1
        self._write_meta(meta_path, size, pieces)
        t["loaded"] = 0
        return pieces

    @staticmethod
    def _write_meta(meta_path: Path, size: int, pieces: list[dict]):
        tmp = meta_path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"size": size, "pieces": pieces}), "utf-8")
        os.replace(tmp, meta_path)

    async def _run_ranged(self, t: dict, url: str, part: Path, pieces: list[dict],
                          meta_path: Path):
        pending = [i for i, p in enumerate(pieces) if p["start"] + p["done"] <= p["end"]]
        queue: asyncio.Queue[int] = asyncio.Queue()
        for i in pending:
            queue.put_nowait(i)
        loaded = sum(p["done"] for p in pieces)
        t["loaded"] = loaded

        threads = max(1, min(int(t.get("threads") or 8), len(pending) or 1))
        errors: list[Exception] = []

        async def worker():
            while True:
                try:
                    idx = queue.get_nowait()
                except asyncio.QueueEmpty:
                    return
                if t.get("pause_requested"):
                    raise TaskPaused()
                if t.get("cancel_requested"):
                    raise TaskCanceled()
                try:
                    await self._one_piece(t, url, part, pieces[idx])
                except (TaskPaused, TaskCanceled):
                    raise
                except Exception as e:  # noqa: BLE001
                    errors.append(e)
                    queue.put_nowait(idx)  # 放回队列，让外层重试时再试
                    return

        workers = [asyncio.create_task(worker()) for _ in range(threads)]
        prog = asyncio.create_task(self._progress_loop(t, pieces, meta_path))
        try:
            results = await asyncio.gather(*workers, return_exceptions=True)
            for res in results:
                if isinstance(res, (TaskPaused, TaskCanceled)):
                    raise res
        finally:
            prog.cancel()
            try:
                await prog
            except asyncio.CancelledError:
                pass
            self._write_meta(Path(t["dest"] + ".parts.json"), int(t["size"]), pieces)

        if errors:
            raise errors[0]

    async def _one_piece(self, t: dict, url: str, part: Path, piece: dict):
        pos = piece["start"] + piece["done"]
        end = piece["end"]
        if pos > end:
            return
        headers = self._auth_headers(url, t)
        headers["Range"] = f"bytes={pos}-{end}"
        async with self.http.stream("GET", url, headers=headers) as r:
            if r.status_code == 416:
                return
            if r.status_code not in (200, 206):
                raise Yun139Error(f"分段下载失败 HTTP {r.status_code}")
            if r.status_code == 200 and pos > piece["start"]:
                # 服务端无视 Range，无法安全续写
                raise Yun139Error("直链不支持断点续传（Range）")
            fh = await aiofiles.open(part, "r+b")
            try:
                await fh.seek(pos)
                remaining = end - pos + 1
                async for chunk in r.aiter_bytes(READ_SIZE):
                    if t.get("pause_requested"):
                        raise TaskPaused()
                    if t.get("cancel_requested"):
                        raise TaskCanceled()
                    if len(chunk) > remaining:
                        # 服务端不守 Range 上界时，绝不能写进相邻分段
                        chunk = chunk[:remaining]
                    await fh.write(chunk)
                    piece["done"] += len(chunk)
                    t["loaded"] += len(chunk)
                    await self._throttle(len(chunk), t)
                    remaining -= len(chunk)
                    if remaining <= 0:
                        break
            finally:
                await fh.close()
        if piece["start"] + piece["done"] != end + 1:
            raise Yun139Error("分段长度不匹配，可能链接被截断")

    async def _run_single(self, t: dict, url: str, part: Path, size: int):
        headers = self._auth_headers(url, t)
        part.parent.mkdir(parents=True, exist_ok=True)
        t["loaded"] = 0
        t["pieces"] = [{"start": 0, "end": max(size - 1, 0), "done": 0}]
        last = time.time()
        last_bytes = 0
        async with self.http.stream("GET", url, headers=headers) as r:
            if r.status_code not in (200, 206):
                raise Yun139Error(f"下载失败 HTTP {r.status_code}")
            fh = await aiofiles.open(part, "wb")
            try:
                async for chunk in r.aiter_bytes(READ_SIZE):
                    if t.get("pause_requested"):
                        raise TaskPaused()
                    if t.get("cancel_requested"):
                        raise TaskCanceled()
                    await fh.write(chunk)
                    t["loaded"] += len(chunk)
                    await self._throttle(len(chunk), t)
                    now = time.time()
                    if now - last > 1:
                        t["speed"] = (t["loaded"] - last_bytes) / (now - last)
                        last_bytes = t["loaded"]
                        self._tick(t)
                        last = now
            finally:
                await fh.close()
        if size and t["loaded"] != size:
            raise Yun139Error(f"文件不完整：{t['loaded']}/{size}")

    async def _throttle(self, n: int, t: dict):
        rate = float(self.cfg.get("speed_limit_mbps") or 0) * 1024 * 1024
        if rate <= 0 or n <= 0:
            return
        async with self._rate_lock:
            now = asyncio.get_running_loop().time()
            start = max(now, self._rate_next)
            self._rate_next = start + n / rate
            delay = self._rate_next - now
        if delay > 0:
            await asyncio.sleep(delay)

    async def _progress_loop(self, t: dict, pieces: list[dict], meta_path: Path):
        last_loaded = t.get("loaded", 0)
        last_t = time.time()
        while True:
            await asyncio.sleep(1)
            now = time.time()
            dt = now - last_t
            if dt <= 0:
                continue
            t["speed"] = (t["loaded"] - last_loaded) / dt
            last_loaded = t["loaded"]
            last_t = now
            if now - (t.get("updated") or 0) > 5:
                t["updated"] = now
                # 分段进度也定期落盘，进程被强杀后还能从断点续
                try:
                    self._write_meta(meta_path, int(t.get("size") or 0), pieces)
                except OSError:
                    pass
                await self._save()

    def _tick(self, t: dict):
        t["updated"] = time.time()

    async def _finalize(self, t: dict, part: Path, parts_meta: Path):
        size = int(t.get("size") or 0)
        if size and part.stat().st_size != size:
            raise Yun139Error(f"文件大小不符：{part.stat().st_size}/{size}")
        dest = Path(t["dest"])
        if dest.exists() and (self.cfg.get("name_conflict") or "rename") != "overwrite":
            dest = self._unique_dest(dest, exclude_id=t["id"])
            t["dest"] = str(dest)
        os.replace(part, dest)
        try:
            parts_meta.unlink()
        except OSError:
            pass
        t["status"] = "completed"
        t["loaded"] = dest.stat().st_size
        t["size"] = dest.stat().st_size
        t["speed"] = 0

    # ---------- 杂项 ----------
    @staticmethod
    def disk_free(path: str) -> int:
        try:
            return shutil.disk_usage(path).free
        except OSError:
            return 0
