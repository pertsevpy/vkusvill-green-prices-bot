"""Формирование и отправка HTML-сообщений в Telegram."""

from __future__ import annotations

import html
import logging

import requests

from src import config
from src.parser import parse_price

logger = logging.getLogger(__name__)

MINUS = "−"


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


def _new_item_line(item: dict) -> str:
    line = (
        f"• {_item_name(item)} — "
        f"{_format_price(item.get('price'))}{_price_suffix(item)}"
    )
    old_price = item.get("old_price")
    if old_price and parse_price(old_price) > 0:
        line += f" (было <s>{_format_price(old_price)} ₽</s>)"
    return line


def _drop_item_line(item: dict) -> str:
    line = (
        f"• {_item_name(item)} — "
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
        try:
            response = requests.post(url, json=payload, timeout=30)
        except requests.RequestException:
            logger.exception("Ошибка сети при отправке в Telegram (chat_id=%s)", chat_id)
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
