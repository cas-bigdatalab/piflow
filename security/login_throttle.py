"""登录失败轻量节流：同一标识符连续失败 5 次后锁定 30 秒。

进程内实现，不依赖数据库；成功登录即清零。
"""

import threading
import time

MAX_FAILURES = 5
LOCK_SECONDS = 30

_lock = threading.Lock()
_state: dict[str, dict] = {}


def _key(identifier: str) -> str:
    return (identifier or "").strip().lower()


def locked_seconds(identifier: str) -> int:
    """返回剩余锁定秒数，未锁定返回 0。"""
    key = _key(identifier)
    if not key:
        return 0

    now = time.monotonic()
    with _lock:
        item = _state.get(key)
        if not item:
            return 0
        until = item.get("locked_until", 0)
        if until <= now:
            if until:
                _state.pop(key, None)
            return 0
        return max(1, int(until - now + 0.999))


def record_failure(identifier: str) -> int:
    """记录一次失败，返回本次失败后剩余的锁定秒数（未锁定返回 0）。"""
    key = _key(identifier)
    if not key:
        return 0

    now = time.monotonic()
    with _lock:
        item = _state.setdefault(key, {"failures": 0, "locked_until": 0})
        item["failures"] += 1
        if item["failures"] >= MAX_FAILURES:
            item["failures"] = 0
            item["locked_until"] = now + LOCK_SECONDS
            return LOCK_SECONDS
        return 0


def clear(identifier: str) -> None:
    key = _key(identifier)
    if not key:
        return
    with _lock:
        _state.pop(key, None)
