"""Формирование и отправка HTML-сообщений в Telegram."""

from __future__ import annotations

import html
import logging
import re
import time
from dataclasses import dataclass

import requests

from src import config
from src.parser import parse_price

logger = logging.getLogger(__name__)

MINUS = "−"

TELEGRAM_MAX_ATTEMPTS = 3
TELEGRAM_RETRY_DELAY_SEC = 2.0
TELEGRAM_RETRY_AFTER_MAX_SEC = 60.0
# Telegram считает длину после разбора HTML-сущностей. Считаем исходный HTML
# в UTF-16, чтобы гарантированно не превысить лимит даже с учётом тегов.
TELEGRAM_MESSAGE_LIMIT = 4096
_HTML_TAG_RE = re.compile(r"<[^>]+>")


@dataclass(frozen=True)
class TelegramDeliveryResult:
    """Результат отправки одного сообщения одному чату."""

    ok: bool
    retryable: bool = False
    error: str = ""


def html_escape(value: object) -> str:
    """Экранировать пользовательскую строку для parse_mode=HTML."""
    return html.escape(str(value), quote=True)


def _format_price(value: object) -> str:
    raw = "" if value is None else str(value).strip()
    number = parse_price(value)
    if not number:
        return raw
    if number.is_integer():
        return str(int(number))
    return f"{number:.2f}".rstrip("0").rstrip(".")


def _item_name(item: dict) -> str:
    name = html_escape(item.get("name") or "Без названия")
    url = item.get("url")
    if not url:
        return name
    return f'<a href="{html_escape(url)}">{name}</a>'


def _price_suffix(item: dict) -> str:
    unit = str(item.get("unit") or "").strip()
    return f" ₽/{html_escape(unit)}" if unit else " ₽"


def _rating_suffix(item: dict) -> str:
    rating = str(item.get("rating") or "").strip()
    return f" (★ {html_escape(rating)})" if rating else ""


def _new_item_line(item: dict) -> str:
    line = (
        f"• {_item_name(item)}{_rating_suffix(item)} — "
        f"{_format_price(item.get('price'))}{_price_suffix(item)}"
    )
    old_price = item.get("old_price")
    if old_price and parse_price(old_price) > 0:
        line += f" (было <s>{_format_price(old_price)} ₽</s>)"
    return line


def _drop_item_line(item: dict) -> str:
    line = (
        f"• {_item_name(item)}{_rating_suffix(item)} — "
        f"{_format_price(item.get('price'))}{_price_suffix(item)}"
    )
    old_price = item.get("price_changed_from", item.get("old_price"))
    if old_price and parse_price(old_price) > 0:
        line += f" <s>{_format_price(old_price)} ₽</s>"
    drop_pct = item.get("drop_pct")
    if drop_pct is not None:
        line += f" ({MINUS}{float(drop_pct):.1f}%)"
    return line


def format_updates(new_items: list[dict], price_drops: list[dict]) -> str:
    """Собрать одно HTML-сообщение из блоков 🟢 новых товаров и 🟡 снижений."""
    blocks: list[str] = []
    if new_items:
        lines = [
            f"🟢 <b>Новые зелёные ценники</b> ({len(new_items)})",
            *(_new_item_line(item) for item in new_items),
        ]
        blocks.append("\n".join(lines))
    if price_drops:
        lines = [
            f"🟡 <b>Цена снизилась</b> ({len(price_drops)})",
            *(_drop_item_line(item) for item in price_drops),
        ]
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def format_new_items(new_items: list[dict]) -> str:
    """Legacy-обёртка: сообщение только о новых товарах."""
    return format_updates(new_items, [])


def format_startup_message(address: str) -> str:
    """Сообщение о том, что бот запущен и выбран адрес."""
    lines = ["✅ Бот запущен"]
    if address:
        lines.append(f"📍 Адрес: {html_escape(address)}")
    return "\n".join(lines)


def _utf16_len(text: str) -> int:
    """Длина строки в единицах UTF-16 (так считает Telegram)."""
    return len(text.encode("utf-16-le")) // 2


def _message_fits(text: str, limit: int) -> bool:
    return _utf16_len(text) <= limit


def _strip_html_tags(line: str) -> str:
    return html.unescape(_HTML_TAG_RE.sub("", line))


def _fit_html_line(line: str, limit: int) -> str:
    """Уложить одну строку в лимит, не ломая HTML.

    Штатные строки товаров короче лимита и возвращаются без изменений.
    Если карточка неожиданно огромная, используем безопасный текстовый
    fallback с многоточием: это лучше, чем отклонённое Telegram сообщение.
    """
    if _utf16_len(line) <= limit:
        return line
    plain = re.sub(r"\s+", " ", _strip_html_tags(line)).strip()
    escaped = html_escape(plain)
    if _utf16_len(escaped) <= limit:
        return escaped
    if limit <= 1:
        return ""
    suffix = "…"
    used = _utf16_len(suffix)
    result: list[str] = []
    for char in plain:
        escaped_char = html_escape(char)
        units = _utf16_len(escaped_char)
        if used + units > limit:
            break
        result.append(escaped_char)
        used += units
    return "".join(result) + suffix


def _split_long_line(line: str, limit: int) -> list[str]:
    """Разбить слишком длинную строку на части, экранируя их как текст."""
    plain = _strip_html_tags(line)
    parts: list[str] = []
    current: list[str] = []
    used = 0
    for char in plain:
        escaped_char = html_escape(char)
        units = _utf16_len(escaped_char)
        if units > limit:
            raise ValueError("Лимит сообщения слишком мал для одного символа")
        if used + units > limit:
            parts.append("".join(current))
            current = []
            used = 0
        current.append(escaped_char)
        used += units
    if current:
        parts.append("".join(current))
    return parts


def split_message(
    text: str, limit: int = TELEGRAM_MESSAGE_LIMIT
) -> list[str]:
    """Разбить HTML-сообщение на части не длиннее лимита Telegram.

    Разрез делается по строкам, поэтому теги и ссылки не разрываются.
    Отдельная строка длиннее лимита переводится в безопасный текст и
    режется по символам.
    """
    if not text:
        return []
    if limit <= 0:
        raise ValueError("Лимит сообщения должен быть положительным")
    if _message_fits(text, limit):
        return [text]

    messages: list[str] = []
    current: list[str] = []
    used = 0

    def flush() -> None:
        nonlocal current, used
        if current:
            messages.append("\n".join(current))
        current = []
        used = 0

    for line in text.split("\n"):
        line_units = _utf16_len(line)
        if not current and line_units > limit:
            messages.extend(_split_long_line(line, limit))
            continue
        candidate_units = line_units + (1 if current else 0)
        if used + candidate_units <= limit:
            current.append(line)
            used += candidate_units
            continue

        flush()
        if line_units <= limit:
            current = [line]
            used = line_units
        else:
            messages.extend(_split_long_line(line, limit))

    flush()
    return [message for message in messages if message]


def format_update_messages(
    new_items: list[dict],
    price_drops: list[dict],
    limit: int = TELEGRAM_MESSAGE_LIMIT,
) -> list[str]:
    """Собрать уведомления о новых товарах и снижениях в части Telegram.

    Заголовки блоков повторяются в начале каждой части, чтобы фрагмент
    оставался понятным. Каждая часть гарантированно помещается в лимит
    Telegram с учётом тегов и экранирования.
    """
    if limit <= 0:
        raise ValueError("Лимит сообщения должен быть положительным")
    sections: list[tuple[str, str, list[str]]] = []
    if new_items:
        sections.append(
            (
                f"🟢 <b>Новые зелёные ценники</b> ({len(new_items)})",
                "🟢 <b>Новые зелёные ценники</b> (продолжение)",
                [_new_item_line(item) for item in new_items],
            )
        )
    if price_drops:
        sections.append(
            (
                f"🟡 <b>Цена снизилась</b> ({len(price_drops)})",
                "🟡 <b>Цена снизилась</b> (продолжение)",
                [_drop_item_line(item) for item in price_drops],
            )
        )

    messages: list[str] = []
    current = ""

    for header, continuation, lines in sections:
        started = False
        for line in lines:
            if not started:
                candidate = (
                    f"{current}\n\n{header}\n{line}"
                    if current
                    else f"{header}\n{line}"
                )
                if _message_fits(candidate, limit):
                    current = candidate
                    started = True
                    continue
                if current:
                    messages.append(current)
                    current = ""
                prefix = header
            else:
                if current:
                    candidate = f"{current}\n{line}"
                    if _message_fits(candidate, limit):
                        current = candidate
                        continue
                    messages.append(current)
                    current = ""
                prefix = continuation

            budget = limit - _utf16_len(prefix) - 1
            current = f"{prefix}\n{_fit_html_line(line, budget)}"
            started = True

    if current:
        messages.append(current)
    return messages


def _telegram_api(
    method: str, payload: dict | None = None, http_timeout: int = 30
) -> dict | None:
    """Вызвать метод Telegram Bot API и вернуть JSON-ответ."""
    token = config.TG_TOKEN
    if not token:
        return None
    url = f"https://api.telegram.org/bot{token}/{method}"
    try:
        response = requests.post(url, json=payload or {}, timeout=http_timeout)
    except requests.RequestException as exc:
        logger.warning("Ошибка сети Telegram (%s): %s", method, exc)
        return None
    try:
        return response.json()
    except ValueError:
        logger.error(
            "Telegram вернул не-JSON (%s, HTTP %s)",
            method,
            getattr(response, "status_code", "?"),
        )
        return None


def _log_api_error(method: str, data: dict) -> None:
    logger.error(
        "Telegram API %s: %s",
        method,
        data.get("description") or "неизвестная ошибка",
    )


def send_chat_message(
    chat_id: str, text: str, reply_markup: dict | None = None
) -> bool:
    """Отправить сообщение одному чату (для меню и ответов на команды)."""
    if not text:
        return False
    payload: dict = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    if reply_markup is not None:
        payload["reply_markup"] = reply_markup
    data = _telegram_api("sendMessage", payload)
    if not data or not data.get("ok"):
        if data:
            _log_api_error("sendMessage", data)
        return False
    return True


def edit_chat_message(
    chat_id: str,
    message_id: int,
    text: str,
    reply_markup: dict | None = None,
) -> bool:
    """Отредактировать сообщение меню."""
    payload: dict = {
        "chat_id": chat_id,
        "message_id": message_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    if reply_markup is not None:
        payload["reply_markup"] = reply_markup
    data = _telegram_api("editMessageText", payload)
    if not data:
        return False
    if data.get("ok"):
        return True
    if "message is not modified" in str(data.get("description") or "").lower():
        return True
    _log_api_error("editMessageText", data)
    return False


def answer_callback(callback_query_id: str, text: str | None = None) -> bool:
    """Ответить на нажатие инлайн-кнопки."""
    payload: dict = {"callback_query_id": callback_query_id}
    if text:
        payload["text"] = text
    data = _telegram_api("answerCallbackQuery", payload)
    if not data or not data.get("ok"):
        if data:
            _log_api_error("answerCallbackQuery", data)
        return False
    return True


def fetch_updates(offset: int | None = None, timeout: int = 20) -> list[dict] | None:
    """Получить обновления Telegram (long polling)."""
    payload: dict = {
        "timeout": timeout,
        "allowed_updates": ["message", "callback_query"],
    }
    if offset is not None:
        payload["offset"] = offset
    data = _telegram_api("getUpdates", payload, http_timeout=timeout + 10)
    if not data:
        return None
    if not data.get("ok"):
        _log_api_error("getUpdates", data)
        return None
    result = data.get("result")
    return result if isinstance(result, list) else []


def set_telegram_commands(commands: list[dict[str, str]]) -> bool:
    """Зарегистрировать список команд в меню Telegram."""
    data = _telegram_api("setMyCommands", {"commands": commands})
    if not data or not data.get("ok"):
        if data:
            _log_api_error("setMyCommands", data)
        return False
    return True


def _response_description(response: requests.Response) -> str:
    try:
        data = response.json()
    except (ValueError, TypeError, AttributeError):
        data = None
    if isinstance(data, dict):
        description = data.get("description")
        if description:
            return str(description)
    return str(getattr(response, "text", ""))[:200]


def _is_retryable_status(status: int) -> bool:
    """Временные ответы Telegram; остальные 4xx требуют исправления запроса."""
    return status in (401, 408, 409, 429) or status >= 500


def _retry_after_seconds(response: requests.Response) -> float | None:
    if response.status_code != 429:
        return None
    try:
        data = response.json()
    except (ValueError, TypeError, AttributeError):
        return None
    if not isinstance(data, dict):
        return None
    parameters = data.get("parameters")
    if not isinstance(parameters, dict):
        return None
    try:
        return float(parameters.get("retry_after"))
    except (TypeError, ValueError):
        return None


def _post_message(
    url: str, payload: dict, chat_id: str
) -> requests.Response | None:
    """Отправить одно сообщение с повторами при временных сбоях сети/API."""
    for attempt in range(1, TELEGRAM_MAX_ATTEMPTS + 1):
        try:
            response = requests.post(url, json=payload, timeout=30)
        except requests.RequestException as exc:
            if attempt < TELEGRAM_MAX_ATTEMPTS:
                delay = TELEGRAM_RETRY_DELAY_SEC * attempt
                logger.warning(
                    "Сетевая ошибка Telegram (chat_id=%s), попытка %d/%d: %s; "
                    "повтор через %.0f с",
                    chat_id,
                    attempt,
                    TELEGRAM_MAX_ATTEMPTS,
                    exc,
                    delay,
                )
                time.sleep(delay)
                continue
            logger.error(
                "Не удалось отправить в Telegram (chat_id=%s) после %d попыток: %s",
                chat_id,
                TELEGRAM_MAX_ATTEMPTS,
                exc,
            )
            logger.debug("Подробности сетевой ошибки Telegram", exc_info=True)
            return None

        # 429 и 5xx — временные ответы Telegram, имеет смысл повторить.
        if response.status_code == 429 or response.status_code >= 500:
            if attempt < TELEGRAM_MAX_ATTEMPTS:
                delay = TELEGRAM_RETRY_DELAY_SEC * attempt
                if response.status_code == 429:
                    retry_after = _retry_after_seconds(response)
                    if retry_after is not None:
                        delay = min(
                            max(retry_after, 1.0),
                            TELEGRAM_RETRY_AFTER_MAX_SEC,
                        )
                logger.warning(
                    "Telegram временно недоступен (HTTP %s, chat_id=%s), "
                    "попытка %d/%d; повтор через %.0f с",
                    response.status_code,
                    chat_id,
                    attempt,
                    TELEGRAM_MAX_ATTEMPTS,
                    delay,
                )
                time.sleep(delay)
                continue
        return response

    return None  # pragma: no cover


def send_telegram_to_chat(text: str, chat_id: str) -> TelegramDeliveryResult:
    """Отправить одну часть сообщения одному чату и вернуть диагноз ошибки."""
    chat_id = str(chat_id)
    if not text:
        return TelegramDeliveryResult(False, False, "пустое сообщение")

    if config.debug_mode():
        logger.info(
            "Отладка: сообщение в Telegram не отправлено (chat_id=%s):\n%s",
            chat_id,
            text,
        )
        return TelegramDeliveryResult(True)

    token = config.TG_TOKEN
    if not token:
        return TelegramDeliveryResult(False, True, "TG_TOKEN не задан")
    if not chat_id:
        return TelegramDeliveryResult(False, False, "chat_id не задан")

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    response = _post_message(url, payload, chat_id)
    if response is None:
        return TelegramDeliveryResult(
            False,
            True,
            f"Сетевая ошибка Telegram (chat_id={chat_id})",
        )

    if not response.ok:
        description = _response_description(response)
        logger.error(
            "Telegram вернул HTTP %s: %s (chat_id=%s)",
            response.status_code,
            description,
            chat_id,
        )
        error = f"HTTP {response.status_code}"
        if description:
            error += f": {description}"
        return TelegramDeliveryResult(
            False,
            _is_retryable_status(response.status_code),
            error[:300],
        )

    logger.info("Сообщение отправлено в Telegram (chat_id=%s)", chat_id)
    return TelegramDeliveryResult(True)


def send_telegram(text: str) -> bool:
    """Отправить HTML-сообщение, при необходимости несколькими частями."""
    if not text:
        logger.warning("Пустое сообщение — отправка в Telegram пропущена")
        return False

    if config.debug_mode():
        logger.info("Отладка: сообщение в Telegram не отправлено:\n%s", text)
        return True

    token = config.TG_TOKEN
    chat_ids = config.tg_chat_ids()
    if not token or not chat_ids:
        logger.warning(
            "TG_TOKEN и TG_CHAT_ID не заданы — сообщение не отправлено."
        )
        return False

    parts = split_message(text)
    if not parts:
        logger.warning("Сообщение не удалось разбить на части — отправка пропущена")
        return False

    results: list[bool] = []
    for chat_id in chat_ids:
        for part in parts:
            result = send_telegram_to_chat(part, chat_id)
            results.append(result.ok)
    return all(results)
