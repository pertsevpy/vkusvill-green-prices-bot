"""Точка входа: периодическая проверка зелёных ценников и рассылка в Telegram."""

from __future__ import annotations

import logging
import signal
import threading

from src import config
from src.parser import fetch_green_prices
from src.state import diff_items, load_last, save_last
from src.telegram import format_updates, send_telegram

logger = logging.getLogger(__name__)


def configure_logging(level: int = logging.INFO) -> None:
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(message)s",
    )


def check_once() -> None:
    """Один цикл: получить товары, сравнить со снимком, уведомить, сохранить."""
    logger.info("=== Проверка ===")
    try:
        items = fetch_green_prices()
    except Exception:
        # Сюда попадают сетевые ошибки, таймауты Playwright, протухшая сессия.
        logger.exception("Парсинг упал")
        return

    if not items:
        logger.warning("Список зелёных ценников пуст — снимок не обновлён")
        return
    if len(items) < config.MIN_ITEMS:
        logger.warning(
            "Товаров %d < MIN_ITEMS=%d — снимок не обновлён",
            len(items),
            config.MIN_ITEMS,
        )
        return

    previous = load_last()
    new_items, price_drops = diff_items(items, previous)
    logger.info("Новых: %d, снижений: %d", len(new_items), len(price_drops))

    if new_items or price_drops:
        message = format_updates(new_items, price_drops)
        if not send_telegram(message):
            logger.error("Не удалось отправить сообщение в Telegram")

    save_last(items)


def main() -> None:
    """Первый прогон сразу, затем бесконечный цикл с graceful shutdown."""
    configure_logging()

    if not config.DRY_RUN and (not config.TG_TOKEN or not config.TG_CHAT_ID):
        logger.error("Не заданы TG_TOKEN и/или TG_CHAT_ID — заполните .env")
        raise SystemExit(1)
    if not config.CDP_URL and not config.STATE_FILE.exists():
        logger.error(
            "Файл сессии %s не найден. Запустите: python scripts/init_state.py",
            config.STATE_FILE,
        )
        raise SystemExit(1)

    stop_event = threading.Event()

    def _handle_signal(signum: int, _frame: object) -> None:
        logger.info(
            "Получен сигнал %s — завершаем работу", signal.Signals(signum).name
        )
        stop_event.set()

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    logger.info(
        "Бот запущен: интервал %d с, MIN_ITEMS=%d, MIN_DROP_PCT=%s, "
        "DRY_RUN=%s, CDP=%s",
        config.INTERVAL_SEC,
        config.MIN_ITEMS,
        config.MIN_DROP_PCT,
        config.DRY_RUN,
        config.CDP_URL or "нет",
    )

    while not stop_event.is_set():
        try:
            check_once()
        except Exception:
            logger.exception("Непредвиденная ошибка в цикле проверки")
        stop_event.wait(config.INTERVAL_SEC)

    logger.info("Бот остановлен")


if __name__ == "__main__":
    main()
