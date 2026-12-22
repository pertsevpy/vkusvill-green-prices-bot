"""Точка входа: периодическая проверка зелёных ценников и рассылка в Telegram."""

from __future__ import annotations

import argparse
import logging
import signal
import threading

from src import config
from src.parser import BrowserConnectionError, fetch_green_prices, get_last_address
from src.state import diff_items, load_last, save_last
from src.telegram import format_startup_message, format_updates, send_telegram

logger = logging.getLogger(__name__)


def configure_logging(level: int = logging.INFO) -> None:
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(message)s",
    )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Разобрать аргументы командной строки."""
    parser = argparse.ArgumentParser(
        description="Telegram-бот «Зелёные ценники» VkusVill.",
    )
    parser.add_argument(
        "--headless",
        dest="headless",
        action="store_true",
        default=None,
        help="Запустить браузер без окна (переопределяет HEADLESS).",
    )
    parser.add_argument(
        "--no-headless",
        dest="headless",
        action="store_false",
        help="Показать окно браузера (переопределяет HEADLESS).",
    )
    return parser.parse_args(argv)


def _format_item_line(item: dict) -> str:
    unit = str(item.get("unit") or "").strip()
    unit_suffix = f" ₽/{unit}" if unit else " ₽"
    name = item.get("name") or "—"
    rating = str(item.get("rating") or "").strip()
    rating_suffix = f" (★ {rating})" if rating else ""
    url = item.get("url") or ""
    return (
        f"  {item.get('id')} | {name}{rating_suffix} | "
        f"{item.get('price')}{unit_suffix} | {url}"
    )


def _print_debug(
    items: list[dict],
    new_items: list[dict],
    price_drops: list[dict],
) -> None:
    """Напечатать в консоль данные, полученные парсингом (режим отладки)."""
    print("=== Отладка: данные парсинга ===")
    print(f"Всего товаров в модалке: {len(items)}")

    if new_items:
        print(f"\n🟢 Новые зелёные ценники ({len(new_items)}):")
        for item in new_items:
            print(_format_item_line(item))

    if price_drops:
        print(f"\n🟡 Снижение цены ({len(price_drops)}):")
        for item in price_drops:
            line = _format_item_line(item)
            old_price = item.get("price_changed_from", item.get("old_price"))
            drop_pct = item.get("drop_pct")
            if old_price is not None:
                line += f" | было {old_price} ₽"
            if drop_pct is not None:
                line += f" | −{drop_pct}%"
            print(line)

    if not new_items and not price_drops:
        print("Изменений нет.")
    print()


def check_once() -> None:
    """Один цикл: получить товары, сравнить со снимком, уведомить, сохранить."""
    logger.info("=== Проверка ===")
    try:
        items = fetch_green_prices()
    except BrowserConnectionError as exc:
        # Chrome не запущен / CDP недоступен — краткое предупреждение без traceback.
        logger.warning("%s", exc)
        return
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

    if config.debug_mode():
        _print_debug(items, new_items, price_drops)
    elif new_items or price_drops:
        message = format_updates(new_items, price_drops)
        if not send_telegram(message):
            logger.error("Не удалось отправить сообщение в Telegram")

    save_last(items)


def main(argv: list[str] | None = None) -> None:
    """Первый прогон сразу, затем бесконечный цикл с graceful shutdown."""
    args = parse_args(argv)
    configure_logging()

    if args.headless is not None:
        config.HEADLESS = args.headless

    if not config.telegram_configured():
        logger.warning(
            "TG_TOKEN и/или TG_CHAT_ID не заданы — Telegram отключён. "
            "Работаю в режиме отладки: данные парсинга выводятся в консоль, "
            "запросы к api.telegram.org не выполняются."
        )
    elif config.DRY_RUN:
        logger.info(
            "DRY_RUN=1 — сообщения в Telegram не отправляются, "
            "данные парсинга выводятся в консоль."
        )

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
        "HEADLESS=%s, отладка=%s, CDP=%s",
        config.INTERVAL_SEC,
        config.MIN_ITEMS,
        config.MIN_DROP_PCT,
        config.HEADLESS,
        config.debug_mode(),
        config.CDP_URL or "нет",
    )

    startup_notified = False
    while not stop_event.is_set():
        try:
            check_once()
            if not startup_notified:
                address = get_last_address()
                if address:
                    send_telegram(format_startup_message(address))
                    startup_notified = True
        except Exception:
            logger.exception("Непредвиденная ошибка в цикле проверки")
        stop_event.wait(config.INTERVAL_SEC)

    logger.info("Бот остановлен")


if __name__ == "__main__":
    main()
