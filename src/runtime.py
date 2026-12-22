"""Потокобезопасный снимок последнего состояния бота для меню «Статус»."""

from __future__ import annotations

import threading
from typing import Any

_DEFAULT_STATUS: dict[str, Any] = {
    "last_check_at": None,
    "last_check_ok": None,
    "last_error": None,
    "items_count": 0,
    "new_count": 0,
    "drop_count": 0,
    "next_check_at": None,
    "last_skip_reason": None,
    "last_skip_at": None,
}

_lock = threading.Lock()
_status: dict[str, Any] = dict(_DEFAULT_STATUS)


def reset() -> None:
    with _lock:
        _status.clear()
        _status.update(_DEFAULT_STATUS)


def update(**values: Any) -> None:
    with _lock:
        _status.update(values)


def snapshot() -> dict[str, Any]:
    with _lock:
        return dict(_status)
