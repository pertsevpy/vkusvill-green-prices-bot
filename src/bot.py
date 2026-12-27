"""Точка входа: периодическая проверка зелёных ценников и рассылка в Telegram."""

from __future__ import annotations

import argparse
import logging
import signal
import threading
import time

from src import config, menu, outbox, runtime, settings
from src.parser import (
    BrowserConnectionError,
    SiteHttpError,
    fetch_green_prices,
    get_last_address,
)
from src.state import diff_items, load_last, save_last
from src.telegram import (
    format_startup_message,
    format_update_messages,
    send_telegram,
)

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


def _skip_check(settings_data: dict) -> tuple[str | None, float]:
    """Причина пропуска проверки и время до её окончания."""
    if settings.is_paused(settings_data):
        remaining = settings.seconds_until_pause_end(settings_data)
        return "пауза", remaining or 0.0
    if settings.is_quiet_now(settings_data):
        remaining = settings.seconds_until_quiet_end(settings_data)
        return "тихие часы", remaining or 0.0
    return None, 0.0


def _flush_notifications(settings_data: dict) -> None:
    """Повторить отправку очереди, если уведомления сейчас разрешены."""
    if config.debug_mode() or not settings.notifications_enabled(settings_data):
        return
    try:
        report = outbox.flush_pending()
    except OSError:
        logger.exception("Не удалось сохранить очередь уведомлений")
        return
    if report.delivered or report.failed or report.dropped:
        logger.info(
            "Очередь Telegram: доставлено %d, ошибок %d, удалено %d, "
            "осталось %d",
            report.delivered,
            report.failed,
            report.dropped,
            report.pending,
        )


def check_once() -> None:
    """Один цикл: получить товары, сравнить со снимком, уведомить, сохранить."""
    logger.info("=== Проверка ===")
    _flush_notifications(settings.load_settings())
    try:
        items = fetch_green_prices()
    except BrowserConnectionError as exc:
        # Chrome не запущен / CDP недоступен — краткое предупреждение без traceback.
        logger.warning("%s", exc)
        runtime.update(
            last_check_at=time.time(),
            last_check_ok=False,
            last_error=str(exc)[:300],
            items_count=0,
            new_count=0,
            drop_count=0,
        )
        return
    except SiteHttpError as exc:
        # HTTP 401/403/429/5xx — понятная ошибка без traceback.
        logger.warning("%s", exc)
        runtime.update(
            last_check_at=time.time(),
            last_check_ok=False,
            last_error=str(exc)[:300],
            items_count=0,
            new_count=0,
            drop_count=0,
        )
        return
    except Exception as exc:
        # Сюда попадают сетевые ошибки, таймауты Playwright, протухшая сессия.
        logger.exception("Парсинг упал")
        runtime.update(
            last_check_at=time.time(),
            last_check_ok=False,
            last_error=f"Ошибка парсинга: {type(exc).__name__}",
            items_count=0,
            new_count=0,
            drop_count=0,
        )
        return

    if not items:
        logger.warning("Список зелёных ценников пуст — снимок не обновлён")
        runtime.update(
            last_check_at=time.time(),
            last_check_ok=False,
            last_error="Список зелёных ценников пуст",
            items_count=0,
            new_count=0,
            drop_count=0,
        )
        return
    if len(items) < config.MIN_ITEMS:
        logger.warning(
            "Товаров %d < MIN_ITEMS=%d — снимок не обновлён",
            len(items),
            config.MIN_ITEMS,
        )
        runtime.update(
            last_check_at=time.time(),
            last_check_ok=False,
            last_error=f"Товаров {len(items)} < MIN_ITEMS={config.MIN_ITEMS}",
            items_count=len(items),
            new_count=0,
            drop_count=0,
        )
        return

    previous = load_last()
    new_items, price_drops = diff_items(items, previous)
    logger.info("Новых: %d, снижений: %d", len(new_items), len(price_drops))

    settings_data = settings.load_settings()
    if config.debug_mode():
        _print_debug(items, new_items, price_drops)
    else:
        enabled = settings.notifications_enabled(settings_data)
        send_new = (
            new_items if settings.notify_new_items(settings_data) else []
        )
        send_drops = (
            price_drops if settings.notify_price_drops(settings_data) else []
        )
        if not enabled:
            logger.debug("Уведомления выключены — сообщение не отправлено")
        elif send_new or send_drops:
            chunks = format_update_messages(send_new, send_drops)
            try:
                outbox.enqueue_messages(chunks)
            except OSError:
                logger.exception("Не удалось сохранить очередь уведомлений")
                runtime.update(
                    last_check_at=time.time(),
                    last_check_ok=False,
                    last_error="Не удалось сохранить очередь уведомлений",
                    items_count=len(items),
                    new_count=len(new_items),
                    drop_count=len(price_drops),
                )
                return
        else:
            logger.debug(
                "Все типы уведомлений выключены — сообщение не отправлено"
            )

    save_last(items)
    _flush_notifications(settings_data)
    runtime.update(
        last_check_at=time.time(),
        last_check_ok=True,
        last_error=None,
        items_count=len(items),
        new_count=len(new_items),
        drop_count=len(price_drops),
    )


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

    saved_settings = settings.load_settings()
    address_override = settings.get_address_override(saved_settings)
    if address_override:
        config.ADDRESS = address_override
        logger.info("Применён адрес из настроек меню")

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

    if config.telegram_configured() and not config.debug_mode():
        try:
            menu.start_polling(stop_event)
        except Exception:
            logger.exception("Не удалось запустить меню Telegram")

    startup_notified = False
    while not stop_event.is_set():
        settings_data = settings.load_settings()
        wait_seconds = float(config.INTERVAL_SEC)
        skip_reason, remaining = _skip_check(settings_data)
        if skip_reason and remaining:
            wait_seconds = min(wait_seconds, max(remaining, 1.0))

        if skip_reason:
            logger.info("Проверка пропущена: %s", skip_reason)
            runtime.update(
                next_check_at=None,
                last_skip_reason=skip_reason,
                last_skip_at=time.time(),
            )
        else:
            runtime.update(last_skip_reason=None)
            try:
                check_once()
                if not startup_notified:
                    address = get_last_address()
                    if address:
                        if not settings.notifications_enabled(settings_data):
                            startup_notified = True
                        elif config.debug_mode():
                            send_telegram(format_startup_message(address))
                            startup_notified = True
                        else:
                            try:
                                outbox.enqueue_messages(
                                    [format_startup_message(address)]
                                )
                            except OSError:
                                logger.exception(
                                    "Не удалось поставить уведомление о запуске "
                                    "в очередь"
                                )
                            else:
                                _flush_notifications(settings_data)
                                startup_notified = True
            except Exception as exc:
                logger.exception("Непредвиденная ошибка в цикле проверки")
                runtime.update(
                    last_check_at=time.time(),
                    last_check_ok=False,
                    last_error=f"Ошибка цикла: {type(exc).__name__}",
                )
            runtime.update(
                next_check_at=time.time() + wait_seconds,
            )
        stop_event.wait(wait_seconds)

    logger.info("Бот остановлен")


if __name__ == "__main__":
    main()
