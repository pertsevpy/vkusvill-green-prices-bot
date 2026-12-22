# Архитектура

## Компоненты

```text
┌────────────────┐     ┌────────────────┐     ┌──────────────────┐
│    bot.py      │────▶│   parser.py    │────▶│ Playwright /     │
│ (цикл проверок)│     │   (fetch)      │     │ Chromium         │
└───────┬────────┘     └────────────────┘     └──────────────────┘
        │
        ├──▶ state.py      (снимок и diff)
        ├──▶ telegram.py   (HTML-сообщение и отправка)
        └──▶ config.py     (.env, окружение, пути)
```

`parser.py` отвечает за браузер и селекторы, `state.py` — за формат снимка
и сравнение, `telegram.py` — за форматирование и доставку, `bot.py` —
за расписание и обработку ошибок.

## Поток данных

```python
main()
└─ цикл каждые INTERVAL_SEC:
   check_once()
   ├─ items = fetch_green_prices()          # ошибка → log.exception, выход из итерации
   ├─ if not items or len(items) < MIN_ITEMS: return   # снимок не трогаем
   ├─ prev = load_last()
   ├─ new, drops = diff_items(items, prev)
   ├─ if new or drops: send_telegram(format_updates(new, drops))
   └─ save_last(items)                      # снимок перезаписан
```

Первый прогон выполняется сразу после старта. Если `last_items.json` ещё нет,
`load_last()` возвращает `{}`, поэтому все товары считаются новыми и попадают
в одно сообщение.

## Модули

### `src/parser.py`

- `fetch_green_prices() -> list[dict]` — полный цикл:
  - открывает Chromium с `storage_state` из `state.json` либо подключается
    к уже запущенному Chrome по `CDP_URL`;
  - `close_popups()` — cookie-баннер, онбординг и купон корзины;
  - `ensure_address()` — делает текущим адрес из `ADDRESS`: сравнивает его
    с адресом в шапке, при отличии выбирает подходящий сохранённый адрес
    из «Моих адресов» или добавляет новый через подсказки; если задан
    только город, уже выбранный адрес не меняет;
  - `cart_is_empty()` и `add_first_piece_product()` — наполняет корзину,
    если она пуста;
  - `open_green_modal()` — `/cart/` → закрытие попапов → инициализация
    ленивой секции «Зелёные ценники» → `"empty" | "slider" | "modal"`;
    при `"modal"` нажимает «Показать все» и проверяет заголовок;
  - `parse_green_slider()` — карточки из слайдера корзины, если зелёных
    товаров 4 или меньше и кнопки «Показать все» нет;
  - `parse_green_prices()` — карточки из `#js-modal-cart-prods-items`.
- `parse_price(s) -> float` — нормализация `"1 131" → 1131.0`,
  `"175,50" → 175.5`, нечисловое → `0.0`.
- `parse_green_prices(page)` фильтрует карточки без маркера
  `data-is-green="Y"` и возвращает поля
  `id, name, url, price, old_price, unit, rating, is_green, max_qty`.
- `browser_context(...)` — контекстный менеджер для скриптов и `fetch_*`;
  поддерживает запуск своего Chromium и `chromium.connect_over_cdp()`.
  В CDP-режиме закрывается только созданная вкладка, внешний Chrome остаётся.
  При `STEALTH=1` запуск Playwright включает антидетект
  (`--disable-blink-features=AutomationControlled`, «человеческое» окружение
  и playwright-stealth); без CDP — обычный запуск.
- `AddressNotSelectedError` — сигнал о протухшей сессии.

### `src/state.py`

- `load_last(path=None) -> dict[id -> item]` — читает снимок, мигрирует
  старый формат-список, при отсутствии/повреждении файла возвращает `{}`.
- `save_last(items, path=None) -> None` — атомарно пишет JSON
  (`.tmp` + `os.replace`), нормализует `id` в строку, а `price`/`old_price`
  в числа.
- `diff_items(current, previous, min_drop_pct=None) -> (new_items, price_drops)` —
  новые `id` и снижения цены. Порог по умолчанию берётся из
  `config.MIN_DROP_PCT`.

### `src/telegram.py`

- `send_telegram(text) -> bool` — POST `sendMessage`, `parse_mode=HTML`,
  `disable_web_page_preview=true`; в режиме отладки сообщение только
  логируется, а запрос к API не выполняется.
- `format_updates(new_items, price_drops) -> str` — одно сообщение из блоков
  🟢 и 🟡.
- `format_new_items(new_items) -> str` — legacy-обёртка только с новыми.
- `html_escape` — экранирование имени и URL через `html.escape`.

### `src/config.py`

Чтение окружения и `.env`: `TG_TOKEN`, `TG_CHAT_ID`, `INTERVAL_SEC`,
`HEADLESS`, `MIN_ITEMS`, `MIN_DROP_PCT`, `DRY_RUN`, `CDP_URL`, `STEALTH`,
`ADDRESS`.
Пути: `STATE_FILE`, `ITEMS_FILE`. Невалидные числа/булевы значения
приводят к понятной ошибке при старте.

`telegram_configured()` возвращает `True`, когда заданы и токен, и chat_id;
`debug_mode()` — `DRY_RUN or not telegram_configured()`. В режиме отладки
`check_once()` печатает распарсенные данные в консоль вместо отправки
в Telegram.

### `src/bot.py`

- `main()` — проверка конфигурации, обработка `SIGTERM`/`SIGINT`,
  бесконечный цикл с ожиданием `stop_event`. Флаги `--headless`/
  `--no-headless` переопределяют `HEADLESS`. Без `CDP_URL` требуется
  `state.json`; при отсутствии Telegram-токена бот автоматически работает
  в режиме отладки.
- `check_once()` — один полный цикл.
- `configure_logging()` — формат
  `%(asctime)s %(levelname)s %(message)s`.

### `scripts/`

- `init_state.py` — видимый браузер, ручной выбор адреса, сохранение
  `state.json`.
- `dump_modal.py` — диагностика: открывает модалку, печатает товары
  и сохраняет HTML в `docs/dumps/`.

## Инварианты

1. `id` товара (`data-id`) — единственный ключ сравнения; в JSON — строка.
2. Снимок перезаписывается **только** при непустом результате
   размером ≥ `MIN_ITEMS`.
3. `price` / `old_price` в снимке — **числа** (float), не строки.
4. Цена сравнивается за единицу (`/шт` или `/кг`).
5. Сообщение в Telegram — **одно** на прогон (новые + снижения).
6. Все пользовательские строки экранируются через `html.escape`.
7. Селекторы живут только в `parser.py`; при изменении синхронно
   обновляется `docs/SELECTORS.md`.
8. Запись снимка атомарна: сбой записи не оставляет полуфайл.

## Внешние зависимости

| Зависимость | Зачем | Риск |
|---|---|---|
| Playwright + Chromium | браузер | обновление Chromium, системные библиотеки |
| vkusvill.ru | источник данных | смена вёрстки → чинить селекторы |
| Telegram Bot API | доставка | лимиты 30 msg/s, ошибки HTML parse, сетевые обрывы (3 попытки с backoff) |

## Что сознательно не входит в архитектуру

- Авторизация в личном кабинете (работаем анонимно, корзина по cookie).
- Автоматический выбор адреса (делается один раз вручную).
- Обход капчи (при появлении — увеличить интервал / сменить IP).
- Хранение истории цен (только последний снимок + diff).
