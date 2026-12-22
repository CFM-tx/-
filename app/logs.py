"""内存环形日志：面板「日志与诊断」用，最多保留 500 条。

只放运行事件，不记录授权串、Cookie 或完整令牌；诊断包也只导出脱敏配置。
"""

from __future__ import annotations

import json
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path

MAX_ITEMS = 500
_items: deque[dict] = deque(maxlen=MAX_ITEMS)
_lock = threading.Lock()
_seq = 0


def add(level: str, title: str, detail: str = "") -> dict:
    """level: info / success / warn / error。"""
    global _seq
    level = level if level in ("info", "success", "warn", "error") else "info"
    with _lock:
        _seq += 1
        item = {
            "id": _seq,
            "ts": time.time(),
            "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "level": level,
            "title": str(title)[:200],
            "detail": str(detail)[:2000],
        }
        _items.append(item)
        return item


def snapshot(limit: int = MAX_ITEMS, query: str = "", level: str = "") -> dict:
    q = (query or "").strip().lower()
    with _lock:
        rows = list(_items)
    if level:
        rows = [r for r in rows if r["level"] == level]
    if q:
        rows = [r for r in rows if q in (r["title"] + " " + r["detail"]).lower()]
    total = len(rows)
    return {"items": rows[-max(1, min(limit, MAX_ITEMS)):], "total": total}


def clear() -> None:
    with _lock:
        _items.clear()


def export(path: Path) -> None:
    with _lock:
        rows = list(_items)
    path.write_text(json.dumps(rows, ensure_ascii=False, indent=2), "utf-8")
