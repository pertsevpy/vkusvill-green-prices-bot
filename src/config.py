"""Конфигурация приложения: переменные окружения и пути к файлам."""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent

# .env лежит рядом с проектом; уже заданные переменные окружения имеют приоритет.
load_dotenv(BASE_DIR / ".env")


def _env_str(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"{name}: ожидалось целое число, получено {raw!r}") from exc


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name, "").strip().replace(",", ".")
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ValueError(f"{name}: ожидалось число, получено {raw!r}") from exc


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name, "").strip().lower()
    if not raw:
        return default
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{name}: ожидалось 1/0 (или true/false), получено {raw!r}")


def _env_path(name: str, default: Path) -> Path:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = BASE_DIR / path
    return path


TG_TOKEN = _env_str("TG_TOKEN")
TG_CHAT_ID = _env_str("TG_CHAT_ID")
CDP_URL = _env_str("CDP_URL")
DRY_RUN = _env_bool("DRY_RUN", False)
STEALTH = _env_bool("STEALTH", False)
ADDRESS_ENV = _env_str("ADDRESS", "Москва")
ADDRESS = ADDRESS_ENV
ADDRESS_FLAT = _env_str("ADDRESS_FLAT")
ADDRESS_ENTRANCE = _env_str("ADDRESS_ENTRANCE")
ADDRESS_FLOOR = _env_str("ADDRESS_FLOOR")
ADDRESS_INTERCOM = _env_str("ADDRESS_INTERCOM")

INTERVAL_SEC = _env_int("INTERVAL_SEC", 3600)
HEADLESS = _env_bool("HEADLESS", True)
MIN_ITEMS = _env_int("MIN_ITEMS", 1)
MIN_DROP_PCT = _env_float("MIN_DROP_PCT", 0.0)

STATE_FILE = _env_path("STATE_FILE", BASE_DIR / "state.json")
ITEMS_FILE = _env_path("ITEMS_FILE", BASE_DIR / "data" / "last_items.json")
SETTINGS_FILE = _env_path("SETTINGS_FILE", BASE_DIR / "data" / "settings.json")
OUTBOX_FILE = _env_path("OUTBOX_FILE", BASE_DIR / "data" / "outbox.json")


def tg_chat_ids() -> list[str]:
    """Список chat_id (через запятую) для рассылки."""
    return [cid.strip() for cid in TG_CHAT_ID.split(",") if cid.strip()]


def telegram_configured() -> bool:
    """True, если заданы TG_TOKEN и хотя бы один TG_CHAT_ID."""
    return bool(TG_TOKEN and tg_chat_ids())


def debug_mode() -> bool:
    """Режим отладки: не слать в Telegram, а печатать данные парсинга."""
    return DRY_RUN or not telegram_configured()

if INTERVAL_SEC <= 0:
    raise ValueError("INTERVAL_SEC должен быть больше нуля")
if MIN_ITEMS < 0:
    raise ValueError("MIN_ITEMS не может быть отрицательным")
if MIN_DROP_PCT < 0:
    raise ValueError("MIN_DROP_PCT не может быть отрицательным")
