"""Telegram-меню бота: статус, адрес, уведомления и тихие часы."""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timedelta

from src import config, outbox, parser, runtime, settings, telegram

logger = logging.getLogger(__name__)

COMMANDS = [
    {"command": "menu", "description": "Открыть меню"},
    {"command": "status", "description": "Статус бота"},
    {"command": "address", "description": "Адрес доставки"},
    {"command": "notifications", "description": "Уведомления и тихие часы"},
    {"command": "help", "description": "Помощь"},
]

CB_MAIN = "menu:main"
CB_STATUS = "menu:status"
CB_ADDRESS = "menu:address"
CB_NOTIFICATIONS = "menu:notifications"
CB_HELP = "menu:help"

CB_ADDRESS_EDIT = "address:edit"
CB_ADDRESS_CANCEL = "address:cancel"
CB_ADDRESS_RESET = "address:reset"

CB_NOTIFY_TOGGLE = "notify:toggle"
CB_NOTIFY_NEW = "notify:new"
CB_NOTIFY_DROPS = "notify:drops"
CB_PAUSE_1 = "notify:pause:1"
CB_PAUSE_8 = "notify:pause:8"
CB_PAUSE_24 = "notify:pause:24"
CB_PAUSE_CLEAR = "notify:pause:0"
CB_QUIET = "notify:quiet"

CB_QUIET_TOGGLE = "quiet:toggle"
CB_QUIET_START = "quiet:start"
CB_QUIET_END = "quiet:end"

_ADDRESS_INPUT_TTL = 15 * 60
_pending_address: dict[str, dict[str, object]] = {}
_pending_lock = threading.Lock()


def reset_state() -> None:
    """Сбросить незавершённый ввод адреса (для тестов и перезапуска)."""
    with _pending_lock:
        _pending_address.clear()


def _keyboard(rows: list[list[tuple[str, str]]]) -> dict:
    return {
        "inline_keyboard": [
            [{"text": text, "callback_data": data} for text, data in row]
            for row in rows
        ]
    }


def _fmt_epoch(value: object) -> str:
    try:
        timestamp = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return "—"
    return datetime.fromtimestamp(timestamp).strftime("%d.%m.%Y %H:%M")


def _truncate(value: object, limit: int = 300) -> str:
    text = str(value or "")
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _is_authorized(chat_id: object) -> bool:
    return str(chat_id) in set(config.tg_chat_ids())


def _render_main() -> tuple[str, dict]:
    text = (
        "🟢 <b>Зелёные ценники</b>\n\n"
        "Выберите раздел:"
    )
    return text, _keyboard(
        [
            [("📊 Статус", CB_STATUS), ("📍 Адрес", CB_ADDRESS)],
            [("🔔 Уведомления", CB_NOTIFICATIONS), ("❓ Помощь", CB_HELP)],
        ]
    )


def _render_status() -> tuple[str, dict]:
    status = runtime.snapshot()
    data = settings.load_settings()

    last_at = status.get("last_check_at")
    if last_at:
        if status.get("last_check_ok"):
            last_line = f"{_fmt_epoch(last_at)} — успешно"
        else:
            error = telegram.html_escape(
                _truncate(status.get("last_error") or "неизвестная ошибка")
            )
            last_line = f"{_fmt_epoch(last_at)} — ошибка: {error}"
    else:
        last_line = "ещё не было"

    skip_line = ""
    if status.get("last_skip_reason"):
        skip_line = (
            "\nПоследний цикл пропущен: "
            f"{telegram.html_escape(str(status.get('last_skip_reason')))} "
            f"({_fmt_epoch(status.get('last_skip_at'))})"
        )

    next_at = status.get("next_check_at")
    if settings.is_paused(data):
        next_line = f"— (пауза до {_fmt_epoch(settings.pause_until(data))})"
    elif settings.is_quiet_now(data):
        remaining = settings.seconds_until_quiet_end(data)
        if remaining is not None:
            end_dt = datetime.now() + timedelta(seconds=remaining)
            next_line = f"— (тихие часы до {end_dt.strftime('%d.%m.%Y %H:%M')})"
        else:
            next_line = "— (тихие часы)"
    elif next_at:
        next_line = _fmt_epoch(next_at)
    else:
        next_line = "—"

    current_address = telegram.html_escape(
        _truncate(parser.get_last_address() or "—")
    )
    target_address = telegram.html_escape(_truncate(config.ADDRESS or "—"))

    notifications_state = (
        "включены" if settings.notifications_enabled(data) else "выключены"
    )
    flags = (
        f"новые: {'вкл' if settings.notify_new_items(data) else 'выкл'}, "
        f"снижения: {'вкл' if settings.notify_price_drops(data) else 'выкл'}"
    )

    quiet = data.get("quiet_hours", {})
    quiet_enabled = bool(quiet.get("enabled"))
    quiet_start = telegram.html_escape(str(quiet.get("start", "22:00")))
    quiet_end = telegram.html_escape(str(quiet.get("end", "08:00")))
    if settings.quiet_hours_window(data) is None:
        quiet_line = (
            "выключены"
            if not quiet_enabled
            else f"включены, но окно пустое ({quiet_start}–{quiet_end})"
        )
    else:
        quiet_line = (
            f"{'активны' if settings.is_quiet_now(data) else 'не активны'} "
            f"({quiet_start}–{quiet_end})"
        )

    pause_line = "нет"
    if settings.is_paused(data):
        pause_line = f"до {_fmt_epoch(settings.pause_until(data))}"

    queue_status = outbox.status()
    if queue_status.pending:
        queue_line = f"⚠️ {queue_status.pending} (ждут повторной отправки)"
        if queue_status.last_error:
            queue_line += (
                "; последняя ошибка: "
                f"{telegram.html_escape(_truncate(queue_status.last_error, 150))}"
            )
    else:
        queue_line = "пусто"

    text = (
        "📊 <b>Статус</b>\n\n"
        f"Последняя проверка: {last_line}{skip_line}\n"
        f"Следующая проверка: {next_line}\n\n"
        f"🟢 Товаров: {status.get('items_count', 0)}\n"
        f"Новых: {status.get('new_count', 0)}, "
        f"снижений: {status.get('drop_count', 0)}\n\n"
        f"📍 Адрес: {current_address}\n"
        f"🎯 Целевой адрес: {target_address}\n\n"
        f"🔔 Уведомления: {notifications_state} ({flags})\n"
        f"⏸ Пауза: {pause_line}\n"
        f"🌙 Тихие часы: {quiet_line}\n"
        f"📨 Очередь уведомлений: {queue_line}\n"
        "🧭 Chrome: "
        f"{telegram.html_escape(config.CDP_URL) if config.CDP_URL else 'встроенный браузер'}"
    )
    return text, _keyboard(
        [
            [("🔄 Обновить", CB_STATUS)],
            [("⬅️ Назад", CB_MAIN)],
        ]
    )


def _render_address(note: str | None = None) -> tuple[str, dict]:
    data = settings.load_settings()
    override = settings.get_address_override(data)
    source = "из меню" if override else "из .env"
    current = parser.get_last_address() or "—"
    target = config.ADDRESS or "—"
    prefix = f"{telegram.html_escape(note)}\n\n" if note else ""
    text = (
        f"{prefix}📍 <b>Адрес доставки</b>\n\n"
        f"В браузере (последняя проверка): "
        f"{telegram.html_escape(_truncate(current))}\n"
        f"Целевой адрес: {telegram.html_escape(_truncate(target))}\n"
        f"Источник: {source}\n\n"
        "При следующей проверке бот сделает целевой адрес текущим.\n"
        "Если сейчас активны пауза или тихие часы — после их окончания.\n"
        "Если указать только город, уже выбранный адрес не изменится."
    )
    return text, _keyboard(
        [
            [("✏️ Указать адрес", CB_ADDRESS_EDIT)],
            [("♻️ Сбросить на .env", CB_ADDRESS_RESET)],
            [("⬅️ Назад", CB_MAIN)],
        ]
    )


def _render_address_prompt() -> tuple[str, dict]:
    text = (
        "📍 <b>Новый адрес</b>\n\n"
        "Отправьте адрес одним сообщением, например:\n"
        "<code>Город, улица, дом</code>\n\n"
        "Чем полнее адрес, тем точнее сайт его подберёт.\n"
        "Если указать только город, уже выбранный адрес не изменится."
    )
    return text, _keyboard([[("⬅️ Отмена", CB_ADDRESS_CANCEL)]])


def _render_notifications() -> tuple[str, dict]:
    data = settings.load_settings()
    enabled = settings.notifications_enabled(data)
    new_items = settings.notify_new_items(data)
    price_drops = settings.notify_price_drops(data)
    paused = settings.is_paused(data)
    pause_text = (
        f"до {_fmt_epoch(settings.pause_until(data))}" if paused else "нет"
    )

    quiet = data.get("quiet_hours", {})
    quiet_enabled = bool(quiet.get("enabled"))
    quiet_start = telegram.html_escape(str(quiet.get("start", "22:00")))
    quiet_end = telegram.html_escape(str(quiet.get("end", "08:00")))
    if settings.quiet_hours_window(data) is None:
        quiet_state = (
            "выключены"
            if not quiet_enabled
            else "включены, но окно пустое"
        )
    else:
        quiet_state = (
            f"{'активны' if settings.is_quiet_now(data) else 'не активны'} "
            f"({quiet_start}–{quiet_end})"
        )

    text = (
        "🔔 <b>Уведомления</b>\n\n"
        f"Уведомления: {'✅ включены' if enabled else '⛔ выключены'}\n"
        f"Новые товары: {'✅' if new_items else '⛔'}\n"
        f"Снижения цены: {'✅' if price_drops else '⛔'}\n\n"
        f"Пауза проверок: {pause_text}\n"
        f"Тихие часы: {quiet_state}\n"
        f"Интервал проверки: {config.INTERVAL_SEC} с\n\n"
        "Выключение уведомлений останавливает только сообщения, "
        "проверки продолжаются.\n"
        "Пауза и тихие часы останавливают сами проверки."
    )
    rows: list[list[tuple[str, str]]] = [
        [
            (
                "Выключить уведомления" if enabled else "Включить уведомления",
                CB_NOTIFY_TOGGLE,
            )
        ],
        [
            (f"Новые: {'вкл' if new_items else 'выкл'}", CB_NOTIFY_NEW),
            (f"Снижения: {'вкл' if price_drops else 'выкл'}", CB_NOTIFY_DROPS),
        ],
        [
            ("Пауза 1 ч", CB_PAUSE_1),
            ("Пауза 8 ч", CB_PAUSE_8),
            ("Пауза 24 ч", CB_PAUSE_24),
        ],
    ]
    if paused:
        rows.append([("Снять паузу", CB_PAUSE_CLEAR)])
    rows.append([("🌙 Тихие часы", CB_QUIET)])
    rows.append([("⬅️ Назад", CB_MAIN)])
    return text, _keyboard(rows)


def _render_quiet_hours() -> tuple[str, dict]:
    data = settings.load_settings()
    quiet = data.get("quiet_hours", {})
    enabled = bool(quiet.get("enabled"))
    start = str(quiet.get("start", "22:00"))
    end = str(quiet.get("end", "08:00"))

    if not enabled:
        status_text = "выключены"
    elif settings.quiet_hours_window(data) is None:
        status_text = "включены, но начало и конец совпадают — окно не действует"
    else:
        start_html = telegram.html_escape(start)
        end_html = telegram.html_escape(end)
        status_text = f"включены: {start_html}–{end_html}"
        if settings.is_quiet_now(data):
            status_text += " (сейчас активны)"
            remaining = settings.seconds_until_quiet_end(data)
            if remaining is not None:
                end_dt = datetime.now() + timedelta(seconds=remaining)
                status_text += (
                    f"\nЗакончатся: {end_dt.strftime('%d.%m.%Y %H:%M')}"
                )

    text = (
        "🌙 <b>Тихие часы</b>\n\n"
        f"{status_text}\n\n"
        "В это время бот не делает запросы к сайту.\n"
        "Время задаётся с точностью до часа (локальное время сервера); "
        "окно может переходить через полночь."
    )
    return text, _keyboard(
        [
            [
                (
                    "Выключить тихие часы" if enabled else "Включить тихие часы",
                    CB_QUIET_TOGGLE,
                )
            ],
            [
                (f"Начало: {start}", CB_QUIET_START),
                (f"Конец: {end}", CB_QUIET_END),
            ],
            [("⬅️ Назад", CB_NOTIFICATIONS)],
        ]
    )


def _render_quiet_hour_picker(kind: str) -> tuple[str, dict]:
    data = settings.load_settings()
    quiet = data.get("quiet_hours", {})
    current = str(
        quiet.get(kind, "22:00" if kind == "start" else "08:00")
    )
    title = "Начало" if kind == "start" else "Конец"
    prefix = "q:s" if kind == "start" else "q:e"
    text = (
        f"🌙 <b>Тихие часы: {title.lower()}</b>\n\n"
        f"Сейчас: {telegram.html_escape(current)}\n"
        "Выберите час:"
    )
    rows: list[list[tuple[str, str]]] = []
    for base in range(0, 24, 4):
        row: list[tuple[str, str]] = []
        for hour in range(base, base + 4):
            label = f"{hour:02d}"
            if f"{hour:02d}:00" == current:
                label += " •"
            row.append((label, f"{prefix}:{hour:02d}"))
        rows.append(row)
    rows.append([("⬅️ Назад", CB_QUIET)])
    return text, _keyboard(rows)


def _render_help() -> tuple[str, dict]:
    text = (
        "❓ <b>Помощь</b>\n\n"
        "Бот следит за зелёными ценниками ВкусВилла и присылает новые товары "
        "и снижения цены.\n"
        f"Интервал проверки: {config.INTERVAL_SEC} с.\n\n"
        "📊 <b>Статус</b> — последняя проверка, товары, ошибки.\n"
        "📍 <b>Адрес</b> — текущий и целевой адрес доставки.\n"
        "🔔 <b>Уведомления</b> — вкл/выкл, типы событий, пауза проверок.\n"
        "🌙 <b>Тихие часы</b> — время, когда проверки не выполняются.\n\n"
        "Команды: /menu, /status, /address, /notifications, /help\n\n"
        "Выключение уведомлений останавливает только сообщения — "
        "проверки продолжаются.\n"
        "Пауза и тихие часы останавливают сами проверки.\n"
        "Тихие часы по умолчанию выключены."
    )
    return text, _keyboard([[("⬅️ Назад", CB_MAIN)]])


def _send_screen(chat_id: object, text: str, keyboard: dict) -> None:
    telegram.send_chat_message(str(chat_id), text, keyboard)


def _edit_or_send(
    chat_id: object,
    message_id: object,
    text: str,
    keyboard: dict,
) -> None:
    if message_id is not None:
        try:
            if telegram.edit_chat_message(
                str(chat_id), int(message_id), text, keyboard
            ):
                return
        except (TypeError, ValueError):
            pass
    telegram.send_chat_message(str(chat_id), text, keyboard)


def _set_pending(chat_id: object, message_id: object) -> None:
    with _pending_lock:
        _pending_address[str(chat_id)] = {
            "ts": time.time(),
            "message_id": message_id,
        }


def _clear_pending(chat_id: object) -> None:
    with _pending_lock:
        _pending_address.pop(str(chat_id), None)


def _get_pending(chat_id: object) -> dict[str, object] | None:
    with _pending_lock:
        pending = _pending_address.get(str(chat_id))
        if not pending:
            return None
        if time.time() - float(pending.get("ts", 0)) > _ADDRESS_INPUT_TTL:
            _pending_address.pop(str(chat_id), None)
            return None
        return dict(pending)


def _save_address(chat_id: object, text: str, pending: dict[str, object]) -> None:
    address = " ".join(text.split())
    if not address:
        telegram.send_chat_message(
            str(chat_id), "Адрес не может быть пустым. Отправьте адрес ещё раз."
        )
        return
    if len(address) > 300:
        telegram.send_chat_message(
            str(chat_id),
            "Адрес слишком длинный. Сократите его и отправьте ещё раз.",
        )
        return

    data = settings.load_settings()
    data["address"] = address
    try:
        settings.save_settings(data)
    except OSError:
        logger.exception("Не удалось сохранить адрес из меню")
        telegram.send_chat_message(
            str(chat_id),
            "❌ Не удалось сохранить настройки. Попробуйте ещё раз.",
        )
        return

    config.ADDRESS = address
    message_id = pending.get("message_id")
    _clear_pending(chat_id)
    screen, keyboard = _render_address(
        note="✅ Адрес сохранён. Он применится при следующей проверке."
    )
    _edit_or_send(chat_id, message_id, screen, keyboard)


def _handle_address_input(
    chat_id: object, text: str, pending: dict[str, object]
) -> None:
    _save_address(chat_id, text, pending)


def _handle_message(message: dict) -> None:
    chat = message.get("chat") or {}
    chat_id = chat.get("id")
    if chat_id is None or not _is_authorized(chat_id):
        logger.debug("Сообщение от неавторизованного чата проигнорировано")
        return

    raw_text = message.get("text")
    if not isinstance(raw_text, str):
        return
    text = raw_text.strip()
    if not text:
        return

    if not text.startswith("/"):
        pending = _get_pending(chat_id)
        if pending is not None:
            _handle_address_input(chat_id, text, pending)
        elif chat.get("type") == "private":
            _send_screen(chat_id, *_render_main())
        return

    _clear_pending(chat_id)
    command = text.split()[0].lstrip("/").split("@")[0].lower()
    if command in ("start", "menu"):
        _send_screen(chat_id, *_render_main())
    elif command == "status":
        _send_screen(chat_id, *_render_status())
    elif command == "address":
        _send_screen(chat_id, *_render_address())
    elif command == "notifications":
        _send_screen(chat_id, *_render_notifications())
    elif command == "help":
        _send_screen(chat_id, *_render_help())
    else:
        _send_screen(chat_id, *_render_main())


def _route_callback(
    data: str, chat_id: object, message_id: object
) -> tuple[str, dict] | None:
    if data == CB_MAIN:
        return _render_main()
    if data == CB_STATUS:
        return _render_status()
    if data == CB_ADDRESS:
        return _render_address()
    if data == CB_NOTIFICATIONS:
        return _render_notifications()
    if data == CB_HELP:
        return _render_help()

    if data == CB_ADDRESS_EDIT:
        _set_pending(chat_id, message_id)
        return _render_address_prompt()
    if data == CB_ADDRESS_CANCEL:
        _clear_pending(chat_id)
        return _render_address(note="Изменение адреса отменено.")
    if data == CB_ADDRESS_RESET:
        data_settings = settings.load_settings()
        data_settings["address"] = ""
        settings.save_settings(data_settings)
        config.ADDRESS = config.ADDRESS_ENV
        return _render_address(note="Используется адрес из .env.")

    if data == CB_NOTIFY_TOGGLE:
        data_settings = settings.load_settings()
        data_settings["notifications"]["enabled"] = (
            not settings.notifications_enabled(data_settings)
        )
        settings.save_settings(data_settings)
        return _render_notifications()
    if data == CB_NOTIFY_NEW:
        data_settings = settings.load_settings()
        data_settings["notifications"]["new_items"] = (
            not settings.notify_new_items(data_settings)
        )
        settings.save_settings(data_settings)
        return _render_notifications()
    if data == CB_NOTIFY_DROPS:
        data_settings = settings.load_settings()
        data_settings["notifications"]["price_drops"] = (
            not settings.notify_price_drops(data_settings)
        )
        settings.save_settings(data_settings)
        return _render_notifications()
    if data in (CB_PAUSE_1, CB_PAUSE_8, CB_PAUSE_24):
        hours = {"1": 1, "8": 8, "24": 24}[data.rsplit(":", 1)[-1]]
        data_settings = settings.load_settings()
        data_settings["pause_until"] = time.time() + hours * 3600
        settings.save_settings(data_settings)
        return _render_notifications()
    if data == CB_PAUSE_CLEAR:
        data_settings = settings.load_settings()
        data_settings["pause_until"] = None
        settings.save_settings(data_settings)
        return _render_notifications()

    if data == CB_QUIET:
        return _render_quiet_hours()
    if data == CB_QUIET_TOGGLE:
        data_settings = settings.load_settings()
        data_settings["quiet_hours"]["enabled"] = (
            not bool(data_settings["quiet_hours"].get("enabled"))
        )
        settings.save_settings(data_settings)
        return _render_quiet_hours()
    if data == CB_QUIET_START:
        return _render_quiet_hour_picker("start")
    if data == CB_QUIET_END:
        return _render_quiet_hour_picker("end")
    if data.startswith("q:s:") or data.startswith("q:e:"):
        parts = data.split(":")
        try:
            hour = int(parts[2])
        except (IndexError, ValueError):
            return _render_quiet_hours()
        if not 0 <= hour <= 23:
            return _render_quiet_hours()
        key = "start" if parts[1] == "s" else "end"
        data_settings = settings.load_settings()
        data_settings["quiet_hours"][key] = f"{hour:02d}:00"
        settings.save_settings(data_settings)
        return _render_quiet_hours()

    return _render_main()


def _handle_callback_query(callback: dict) -> None:
    callback_id = callback.get("id")
    message = callback.get("message") or {}
    chat = message.get("chat") or {}
    chat_id = chat.get("id")
    if chat_id is None:
        chat_id = (callback.get("from") or {}).get("id")
    message_id = message.get("message_id")
    if chat_id is None:
        return

    if not _is_authorized(chat_id):
        if callback_id:
            telegram.answer_callback(str(callback_id), "Нет доступа")
        return

    if callback_id:
        telegram.answer_callback(str(callback_id))

    data = str(callback.get("data") or "")
    try:
        screen = _route_callback(data, chat_id, message_id)
    except OSError:
        logger.exception("Не удалось сохранить настройки из меню")
        screen = (
            "❌ Не удалось сохранить настройки.",
            _keyboard([[("⬅️ Назад", CB_MAIN)]]),
        )
    if screen is None:
        return
    text, keyboard = screen
    _edit_or_send(chat_id, message_id, text, keyboard)


def handle_update(update: dict) -> None:
    """Обработать одно обновление Telegram."""
    if not isinstance(update, dict):
        return
    message = update.get("message")
    if isinstance(message, dict):
        _handle_message(message)
        return
    callback = update.get("callback_query")
    if isinstance(callback, dict):
        _handle_callback_query(callback)


def start_polling(stop_event: threading.Event) -> threading.Thread:
    """Запустить поток приёма команд и кнопок Telegram."""
    def worker() -> None:
        telegram.set_telegram_commands(COMMANDS)
        offset: int | None = None
        while not stop_event.is_set():
            updates = telegram.fetch_updates(offset=offset, timeout=20)
            if updates is None:
                stop_event.wait(2)
                continue
            if not updates:
                stop_event.wait(0.5)
                continue
            for update in updates:
                update_id = update.get("update_id")
                if isinstance(update_id, int):
                    offset = update_id + 1
                try:
                    handle_update(update)
                except Exception:
                    logger.exception("Ошибка обработки обновления Telegram")

    logger.info("Запуск меню Telegram")
    thread = threading.Thread(
        target=worker, name="telegram-menu", daemon=True
    )
    thread.start()
    return thread
