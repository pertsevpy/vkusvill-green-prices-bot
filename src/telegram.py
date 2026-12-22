"""Формирование и отправка HTML-сообщений в Telegram."""

from __future__ import annotations

import html
import logging
import time

import requests

from src import config
from src.parser import parse_price

logger = logging.getLogger(__name__)

MINUS = "−"

TELEGRAM_MAX_ATTEMPTS = 3
TELEGRAM_RETRY_DELAY_SEC = 2.0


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


def send_telegram(text: str) -> bool:
    """Отправить HTML-сообщение через Telegram Bot API. True — доставлено."""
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

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    results: list[bool] = []
    for chat_id in chat_ids:
        payload = {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        response = _post_message(url, payload, chat_id)
        if response is None:
            results.append(False)
            continue

        if not response.ok:
            description = ""
            try:
                description = response.json().get("description", "")
            except ValueError:
                description = response.text[:200]
            logger.error(
                "Telegram вернул HTTP %s: %s (chat_id=%s)",
                response.status_code,
                description,
                chat_id,
            )
            results.append(False)
            continue

        logger.info("Сообщение отправлено в Telegram (chat_id=%s)", chat_id)
        results.append(True)

    return all(results)
