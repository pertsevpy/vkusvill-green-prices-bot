"""Пользовательские настройки бота: меню, тихие часы, пауза и адрес."""

from __future__ import annotations

import copy
import json
import logging
import os
import time
from datetime import datetime, time as datetime_time, timedelta
from pathlib import Path
from typing import Any

from src import config

logger = logging.getLogger(__name__)

DEFAULT_SETTINGS: dict[str, Any] = {
    "address": "",
    "notifications": {
        "enabled": True,
        "new_items": True,
        "price_drops": True,
    },
    "pause_until": None,
    "quiet_hours": {
        "enabled": False,
        "start": "22:00",
        "end": "08:00",
    },
}


def _settings_path(path: Path | str | None) -> Path:
    return Path(path) if path is not None else config.SETTINGS_FILE


def _merge_defaults(defaults: Any, value: Any) -> Any:
    """Дополнить пользовательский dict значениями по умолчанию."""
    if isinstance(defaults, dict):
        source = value if isinstance(value, dict) else {}
        result: dict[str, Any] = {}
        for key, default_value in defaults.items():
            merged = _merge_defaults(default_value, source.get(key, default_value))
            result[key] = merged
        for key, extra in source.items():
            if key not in result:
                result[key] = copy.deepcopy(extra)
        return result
    if value is None:
        return copy.deepcopy(defaults)
    return copy.deepcopy(value)


def load_settings(path: Path | str | None = None) -> dict[str, Any]:
    """Загрузить настройки, отсутствующий/битый файл → значения по умолчанию."""
    settings_path = _settings_path(path)
    if not settings_path.exists():
        return copy.deepcopy(DEFAULT_SETTINGS)
    try:
        with settings_path.open(encoding="utf-8") as file:
            data = json.load(file)
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Не удалось прочитать настройки %s: %s", settings_path, exc)
        return copy.deepcopy(DEFAULT_SETTINGS)
    if not isinstance(data, dict):
        logger.warning("Настройки %s имеют неверный формат", settings_path)
        return copy.deepcopy(DEFAULT_SETTINGS)
    return _merge_defaults(DEFAULT_SETTINGS, data)


def save_settings(data: dict[str, Any], path: Path | str | None = None) -> None:
    """Атомарно сохранить настройки."""
    settings_path = _settings_path(path)
    merged = _merge_defaults(DEFAULT_SETTINGS, data)
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = settings_path.with_name(settings_path.name + ".tmp")
    try:
        with tmp_path.open("w", encoding="utf-8") as file:
            json.dump(merged, file, ensure_ascii=False, indent=2)
            file.write("\n")
        os.replace(tmp_path, settings_path)
    except OSError:
        logger.exception("Не удалось сохранить настройки %s", settings_path)
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _notifications(data: dict[str, Any]) -> dict[str, Any]:
    raw = data.get("notifications") if isinstance(data, dict) else None
    if not isinstance(raw, dict):
        raw = {}
    return {**DEFAULT_SETTINGS["notifications"], **raw}


def notifications_enabled(data: dict[str, Any]) -> bool:
    return bool(_notifications(data).get("enabled", True))


def notify_new_items(data: dict[str, Any]) -> bool:
    return bool(_notifications(data).get("new_items", True))


def notify_price_drops(data: dict[str, Any]) -> bool:
    return bool(_notifications(data).get("price_drops", True))


def get_address_override(data: dict[str, Any]) -> str:
    if not isinstance(data, dict):
        return ""
    return str(data.get("address") or "").strip()


def _quiet_hours(data: dict[str, Any]) -> dict[str, Any]:
    raw = data.get("quiet_hours") if isinstance(data, dict) else None
    if not isinstance(raw, dict):
        raw = {}
    return {**DEFAULT_SETTINGS["quiet_hours"], **raw}


def _parse_time(value: object, default: str) -> datetime_time:
    try:
        return datetime.strptime(str(value), "%H:%M").time()
    except (TypeError, ValueError):
        return datetime.strptime(default, "%H:%M").time()


def quiet_hours_window(
    data: dict[str, Any],
) -> tuple[datetime_time, datetime_time] | None:
    """Вернуть (начало, конец) активного окна или None, если оно не задано."""
    quiet = _quiet_hours(data)
    if not quiet.get("enabled"):
        return None
    default_start = DEFAULT_SETTINGS["quiet_hours"]["start"]
    default_end = DEFAULT_SETTINGS["quiet_hours"]["end"]
    start = _parse_time(quiet.get("start"), default_start)
    end = _parse_time(quiet.get("end"), default_end)
    if start == end:
        return None
    return start, end


def is_quiet_now(
    data: dict[str, Any], now: datetime | None = None
) -> bool:
    window = quiet_hours_window(data)
    if window is None:
        return False
    start, end = window
    now = now or datetime.now()
    current = now.time().replace(second=0, microsecond=0)
    if start < end:
        return start <= current < end
    return current >= start or current < end


def seconds_until_quiet_end(
    data: dict[str, Any], now: datetime | None = None
) -> float | None:
    if not is_quiet_now(data, now):
        return None
    window = quiet_hours_window(data)
    if window is None:
        return None
    _start, end = window
    now = now or datetime.now()
    end_dt = datetime.combine(now.date(), end, tzinfo=now.tzinfo)
    if end_dt <= now:
        end_dt += timedelta(days=1)
    return max((end_dt - now).total_seconds(), 0.0)


def pause_until(data: dict[str, Any]) -> float | None:
    if not isinstance(data, dict):
        return None
    raw = data.get("pause_until")
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def is_paused(data: dict[str, Any], now_ts: float | None = None) -> bool:
    until = pause_until(data)
    if until is None:
        return False
    now_ts = time.time() if now_ts is None else now_ts
    return until > now_ts


def seconds_until_pause_end(
    data: dict[str, Any], now_ts: float | None = None
) -> float | None:
    until = pause_until(data)
    if until is None:
        return None
    now_ts = time.time() if now_ts is None else now_ts
    remaining = until - now_ts
    return remaining if remaining > 0 else None
