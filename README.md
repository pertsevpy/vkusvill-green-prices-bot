# VkusVill Green Prices Bot

Telegram-бот, который раз в час парсит модальное окно «Зелёные ценники (−40%)»
на сайте [vkusvill.ru](https://vkusvill.ru) и присылает новые товары и снижения
цены.

## Что делает

1. Открывает `https://vkusvill.ru` через Playwright (headless Chromium).
2. Проверяет, что адрес доставки выбран (сессия из `state.json`).
3. Если корзина пуста — добавляет первый штучный товар с главной.
4. Переходит в `/cart/` и определяет состояние зелёных ценников: товаров
   нет, ≤ 4 (читает слайдер) или > 4 (открывает «Показать все»).
5. Парсит карточки: `id`, название, ссылка, цена, старая цена, единица, рейтинг.
6. Сравнивает с прошлым снимком (`data/last_items.json`):
   - новый `id` → 🟢 «Новый зелёный ценник»;
   - тот же `id`, цена снизилась → 🟡 «Цена снизилась»;
   - остальное → молчит.
7. Отправляет одно сообщение в Telegram (HTML, ссылка в имени товара).
8. Повторяет раз в час.

При старте, после того как адрес доставки выбран, бот присылает
в Telegram уведомление «Бот запущен» с этим адресом.

## Требования

- Python 3.11+
- Playwright + Chromium
- Обычный Chrome/Chromium — для CDP-режима, если сайт блокирует Playwright
- Доступ к `https://vkusvill.ru` (без VPN, регион РФ)
- Telegram Bot Token + `chat_id`
- Один раз пройденный мастер выбора адреса (см. `scripts/init_state.py`)

## Установка

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
playwright install chromium
# Для Linux без системных библиотек Chromium:
# playwright install --with-deps chromium
cp .env.example .env
```

Заполните в `.env` как минимум `TG_TOKEN` и `TG_CHAT_ID`.

Для тестов установите dev-зависимости:

```bash
pip install -r requirements-dev.txt
pytest
```

## Первый запуск (один раз)

```bash
python scripts/init_state.py
```

Откроется браузер. Скрипт сделает текущим адрес из `ADDRESS` (по умолчанию
«Москва»): если адрес уже есть в «Моих адресах», выберет его, иначе
подставит и возьмёт первое совпадение из подсказок. Затем сохранит сессию
в `state.json` (файл в git не попадает).

## Запуск

```bash
python -m src.bot
```

Первый прогон выполняется сразу. Если снимка ещё нет, все найденные товары
придут как новые. Снимок сохраняется в `data/last_items.json` (каталог
создаётся автоматически).

Остановка — `Ctrl+C` или `SIGTERM`: бот завершает текущую итерацию
и выходит, не дожидаясь конца интервала.

### Режим отладки

Если `TG_TOKEN` и/или `TG_CHAT_ID` не заданы, бот автоматически работает
в режиме отладки: в консоль выводится предупреждение, распарсенные товары
и снижения цен, а запросы к `api.telegram.org` не выполняются.
Принудительно включить отладку даже при заполненном токене можно `DRY_RUN=1`.

### Флаги командной строки

`python -m src.bot` поддерживает флаги `--headless` и `--no-headless`,
которые переопределяют `HEADLESS` из окружения/`.env`. В CDP-режиме они
не влияют: видимость окна определяет запущенный Chrome.

### Если сайт блокирует Playwright (CDP-режим)

QRATOR может отвечать `401`/`403` на браузер, запущенный Playwright.
В этом случае подключите бота к обычному Chrome через CDP:

1. Запустите Chrome с remote debugging и оставьте окно открытым:

   ```bash
   google-chrome --remote-debugging-port=9222 \
     --user-data-dir="$HOME/.local/share/vv-green-chrome" \
     --no-first-run --no-default-browser-check \
     https://vkusvill.ru/
   ```

   Если порт `9222` не открывается на Wayland, добавьте
   `--ozone-platform=x11 --disable-gpu`. Если Chrome не стартует из-за
   sandbox — `--no-sandbox` (на свой риск).

2. Выберите адрес доставки в этом окне.
3. Добавьте в `.env`:

   ```env
   CDP_URL=http://127.0.0.1:9222
   DRY_RUN=1   # сначала проверить без отправки в Telegram
   ```

4. Запустите `python -m src.bot`. Бот откроет новую вкладку в этом Chrome,
   выполнит проверку и закроет вкладку. Само окно Chrome не закрывается.

В CDP-режиме `state.json` не нужен: сессия и адрес хранятся в профиле Chrome.
`HEADLESS` в этом режиме не применяется. Для реальной отправки в Telegram
заполните `TG_TOKEN`, `TG_CHAT_ID` и установите `DRY_RUN=0`.

CDP с обычным Chrome — основной способ обхода блокировки QRATOR. Опционально
можно запустить браузер Playwright с антидетектом (`STEALTH=1`): отключением
`AutomationControlled`, «человеческим» окружением и playwright-stealth.
Учтите, что QRATOR может блокировать и такой запуск — надёжнее использовать CDP.

## Переменные окружения

Значения читаются из окружения и из `.env` в корне проекта. Переменные
окружения имеют приоритет над `.env`.

| Переменная | Обязательна | По умолчанию | Описание |
|---|---|---|---|
| `TG_TOKEN` | нет | — | токен Telegram-бота; без него бот работает в режиме отладки |
| `TG_CHAT_ID` | нет | — | id чата/пользователя (можно несколько через запятую); без него бот работает в режиме отладки |
| `ADDRESS` | нет | `Москва` | адрес доставки; конкретный адрес (с улицей/домом) становится текущим, ищется в «Моих адресах» или добавляется через подсказки. Если задан только город и адрес уже выбран, он не меняется |
| `ADDRESS_FLAT` | нет | — | квартира/офис |
| `ADDRESS_ENTRANCE` | нет | — | подъезд |
| `ADDRESS_FLOOR` | нет | — | этаж |
| `ADDRESS_INTERCOM` | нет | — | домофон |
| `INTERVAL_SEC` | нет | `3600` | период проверки, секунды |
| `HEADLESS` | нет | `1` | `1` — headless Chromium, `0` — показывать окно; переопределяется `--headless`/`--no-headless` |
| `MIN_ITEMS` | нет | `3` | порог «слишком мало товаров»; при меньшем результате снимок не обновляется |
| `MIN_DROP_PCT` | нет | `0` | минимальное снижение цены в процентах для уведомления |
| `DRY_RUN` | нет | `0` | `1` — принудительно включить режим отладки (не отправлять в Telegram) |
| `CDP_URL` | нет | — | подключиться к уже запущенному Chrome по CDP вместо своего браузера |
| `STEALTH` | нет | `0` | `1` — антидетект для Playwright-браузера (AutomationControlled выкл., «человеческое» окружение, playwright-stealth) |
| `STATE_FILE` | нет | `state.json` | путь к storage_state Playwright |
| `ITEMS_FILE` | нет | `data/last_items.json` | путь к снимку последних товаров |

Относительные пути в `STATE_FILE` и `ITEMS_FILE` считаются от корня проекта.
Без `CDP_URL` требуется `state.json`; с `CDP_URL` он не используется.
Если `ADDRESS_FLAT`/`ADDRESS_ENTRANCE`/`ADDRESS_FLOOR`/`ADDRESS_INTERCOM`
пусты, при появлении в форме переключателя бот выбирает «Частный дом».

## Структура

```text
vkusvill-green-prices-bot/
├── README.md
├── docs/
│   ├── ARCHITECTURE.md
│   ├── SELECTORS.md
│   ├── STATE.md
│   ├── OPERATIONS.md
│   ├── TESTING.md
│   └── AGENT_BRIEF.md
├── src/
│   ├── bot.py
│   ├── parser.py
│   ├── state.py
│   ├── telegram.py
│   └── config.py
├── scripts/
│   ├── init_state.py
│   └── dump_modal.py
├── tests/
│   ├── fixtures/
│   │   ├── modal_green_prices.html
│   │   └── last_items.json
│   └── test_parser.py
├── requirements.txt
├── requirements-dev.txt
├── Dockerfile
├── .env.example
├── data/last_items.json       # runtime-снимок, не в git
└── state.json                 # runtime-сессия, не в git
```

## Документация

- [Архитектура](docs/ARCHITECTURE.md)
- [Селекторы и разметка](docs/SELECTORS.md)
- [Состояние и diff](docs/STATE.md)
- [Эксплуатация](docs/OPERATIONS.md)
- [Тестирование](docs/TESTING.md)
- [ТЗ для агентов](docs/AGENT_BRIEF.md)

## Ограничения

- Сайт может показать капчу при частых запусках.
- Сессия привязана к `state.json`; если он протух — пересоздать
  через `scripts/init_state.py`.
- Модалка «Зелёные ценники» доступна только при непустой корзине.
- Сравнение цен идёт по цене за единицу (`/шт` или `/кг`).
- Хранится только последний снимок; истории цен нет.
- QRATOR может блокировать Chromium, запущенный Playwright; тогда
  используйте CDP-режим с обычным Chrome.
