"""Персистентная очередь недоставленных Telegram-уведомлений."""

from __future__ import annotations

import json
import logging
import os
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from src import config, telegram
from src.telegram import TelegramDeliveryResult

logger = logging.getLogger(__name__)

OUTBOX_RETRY_BASE_SEC = 60.0
OUTBOX_RETRY_MAX_SEC = 3600.0
_ERROR_LIMIT = 300

Sender = Callable[[str, str], TelegramDeliveryResult]


@dataclass(frozen=True)
class QueueStatus:
    """Сводка очереди для экрана «Статус»."""

    pending: int = 0
    last_error: str | None = None


@dataclass(frozen=True)
class FlushResult:
    """Итог одной попытки разобрать очередь."""

    delivered: int = 0
    failed: int = 0
    dropped: int = 0
    pending: int = 0
    last_error: str | None = None


def _outbox_path(path: Path | str | None) -> Path:
    return Path(path) if path is not None else config.OUTBOX_FILE


def _as_float(value: object, default: float = 0.0) -> float:
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def _as_attempts(value: object) -> int:
    try:
        return max(int(value), 0)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0


def _normalize_entry(raw: object) -> dict | None:
    if not isinstance(raw, dict):
        return None
    text = raw.get("text")
    chat_id = raw.get("chat_id")
    if not isinstance(text, str) or not text:
        return None
    if chat_id is None or not str(chat_id).strip():
        return None

    entry_id = raw.get("id")
    if not isinstance(entry_id, str) or not entry_id:
        entry_id = uuid.uuid4().hex

    last_error = raw.get("last_error")
    if last_error is not None:
        last_error = str(last_error)[:_ERROR_LIMIT] or None

    return {
        "id": entry_id,
        "chat_id": str(chat_id),
        "text": text,
        "created_at": _as_float(raw.get("created_at")),
        "attempts": _as_attempts(raw.get("attempts")),
        "next_attempt_at": _as_float(raw.get("next_attempt_at")),
        "last_attempt_at": _as_float(raw.get("last_attempt_at")),
        "last_error": last_error,
    }


def load_outbox(path: Path | str | None = None) -> list[dict]:
    """Загрузить очередь; отсутствующий/битый файл → пустой список."""
    outbox_path = _outbox_path(path)
    if not outbox_path.exists():
        return []

    try:
        with outbox_path.open(encoding="utf-8") as file:
            data = json.load(file)
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Не удалось прочитать очередь %s: %s", outbox_path, exc)
        return []

    if not isinstance(data, list):
        logger.warning("Очередь %s имеет неверный формат", outbox_path)
        return []

    entries: list[dict] = []
    for raw in data:
        entry = _normalize_entry(raw)
        if entry is not None:
            entries.append(entry)
    return entries


def save_outbox(
    entries: list[dict], path: Path | str | None = None
) -> None:
    """Атомарно сохранить очередь."""
    outbox_path = _outbox_path(path)
    outbox_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = outbox_path.with_name(outbox_path.name + ".tmp")
    try:
        with tmp_path.open("w", encoding="utf-8") as file:
            json.dump(entries, file, ensure_ascii=False, indent=2)
            file.write("\n")
        os.replace(tmp_path, outbox_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def enqueue_messages(
    texts: list[str],
    chat_ids: list[str] | None = None,
    path: Path | str | None = None,
    now: float | None = None,
) -> list[dict]:
    """Добавить части сообщений в очередь для каждого chat_id."""
    messages = [text for text in texts if isinstance(text, str) and text]
    if not messages:
        return []

    raw_chat_ids = config.tg_chat_ids() if chat_ids is None else chat_ids
    unique_chat_ids: list[str] = []
    for chat_id in raw_chat_ids:
        value = str(chat_id).strip()
        if value and value not in unique_chat_ids:
            unique_chat_ids.append(value)
    if not unique_chat_ids:
        logger.warning("Очередь уведомлений: не задан ни один chat_id")
        return []

    entries = load_outbox(path)
    created_at = time.time() if now is None else float(now)
    created: list[dict] = []
    for text in messages:
        for chat_id in unique_chat_ids:
            entry = {
                "id": uuid.uuid4().hex,
                "chat_id": chat_id,
                "text": text,
                "created_at": created_at,
                "attempts": 0,
                "next_attempt_at": 0.0,
                "last_attempt_at": 0.0,
                "last_error": None,
            }
            entries.append(entry)
            created.append(entry)

    save_outbox(entries, path)
    logger.info(
        "В очередь Telegram добавлено сообщений: %d (частей: %d, чатов: %d)",
        len(created),
        len(messages),
        len(unique_chat_ids),
    )
    return created


def _latest_error(entries: list[dict]) -> str | None:
    latest: str | None = None
    latest_at = -1.0
    for entry in entries:
        error = entry.get("last_error")
        if not error:
            continue
        attempt_at = _as_float(entry.get("last_attempt_at"))
        if attempt_at >= latest_at:
            latest = str(error)
            latest_at = attempt_at
    return latest


def status(path: Path | str | None = None) -> QueueStatus:
    """Вернуть количество сообщений в очереди и последнюю ошибку доставки."""
    entries = load_outbox(path)
    return QueueStatus(pending=len(entries), last_error=_latest_error(entries))


def _retry_delay(attempts: int) -> float:
    """Экспоненциальная задержка после неудачной попытки."""
    exponent = max(attempts - 1, 0)
    return min(
        OUTBOX_RETRY_BASE_SEC * (2**exponent),
        OUTBOX_RETRY_MAX_SEC,
    )


def flush_pending(
    *,
    path: Path | str | None = None,
    now: float | None = None,
    chat_ids: list[str] | None = None,
    sender: Sender | None = None,
) -> FlushResult:
    """Отправить готовые сообщения из очереди, соблюдая их порядок.

    Для каждого чата соблюдается FIFO: если раннее сообщение ещё не
    отправлено, следующие сообщения этого чата ждут. Успешные и
    безвозвратно ошибочные сообщения удаляются, временные ошибки остаются
    с экспоненциальной задержкой.
    """
    entries = load_outbox(path)
    if not entries:
        return FlushResult(pending=0)

    raw_chat_ids = config.tg_chat_ids() if chat_ids is None else chat_ids
    allowed = {
        str(chat_id).strip()
        for chat_id in raw_chat_ids
        if str(chat_id).strip()
    }
    if not allowed:
        return FlushResult(
            pending=len(entries),
            last_error=_latest_error(entries),
        )

    if sender is None and config.debug_mode():
        return FlushResult(
            pending=len(entries),
            last_error=_latest_error(entries),
        )

    send = sender or telegram.send_telegram_to_chat
    now_value = time.time() if now is None else float(now)
    remaining: list[dict] = []
    blocked_chats: set[str] = set()
    delivered = 0
    failed = 0
    dropped = 0
    changed = False

    for entry in entries:
        chat_id = entry["chat_id"]
        if chat_id not in allowed:
            dropped += 1
            changed = True
            logger.warning(
                "Очередь Telegram: chat_id=%s больше не настроен, "
                "сообщение удалено из очереди",
                chat_id,
            )
            continue

        if chat_id in blocked_chats:
            remaining.append(entry)
            continue

        if entry["next_attempt_at"] > now_value:
            blocked_chats.add(chat_id)
            remaining.append(entry)
            continue

        try:
            result = send(entry["text"], chat_id)
        except Exception as exc:  # noqa: BLE001
            logger.exception(
                "Очередь Telegram: сбой отправки (chat_id=%s)", chat_id
            )
            result = TelegramDeliveryResult(
                False,
                True,
                f"Ошибка отправки: {type(exc).__name__}: {exc}",
            )

        if result.ok:
            delivered += 1
            changed = True
            continue

        attempts = entry["attempts"] + 1
        error = (result.error or "неизвестная ошибка")[:_ERROR_LIMIT]
        if not result.retryable:
            dropped += 1
            changed = True
            blocked_chats.add(chat_id)
            logger.warning(
                "Очередь Telegram: постоянная ошибка (chat_id=%s), "
                "сообщение удалено: %s",
                chat_id,
                error,
            )
            continue

        updated = dict(entry)
        updated["attempts"] = attempts
        updated["last_attempt_at"] = now_value
        updated["last_error"] = error
        updated["next_attempt_at"] = now_value + _retry_delay(attempts)
        remaining.append(updated)
        blocked_chats.add(chat_id)
        failed += 1
        changed = True
        logger.warning(
            "Очередь Telegram: сообщение не доставлено (chat_id=%s), "
            "попытка %d, повтор через %.0f с: %s",
            chat_id,
            attempts,
            _retry_delay(attempts),
            error,
        )

    if changed:
        save_outbox(remaining, path)

    return FlushResult(
        delivered=delivered,
        failed=failed,
        dropped=dropped,
        pending=len(remaining),
        last_error=_latest_error(remaining),
    )
