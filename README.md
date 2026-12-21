# VkusVill Green Prices Bot

Telegram-бот, который раз в час парсит модальное окно «Зелёные ценники (−40%)»
на сайте [vkusvill.ru](https://vkusvill.ru) и присылает новые товары и снижения
цены.

## Что делает

1. Открывает `https://vkusvill.ru` через Playwright (headless Chromium).
2. Проверяет, что адрес доставки выбран (сессия из `state.json`).
3. Если корзина пуста — добавляет первый штучный товар с главной.
4. Переходит в `/cart/`, открывает модалку «Зелёные ценники» → «Показать все».
5. Парсит карточки: `id`, название, ссылка, цена, старая цена, единица.
6. Сравнивает с прошлым снимком (`data/last_items.json`):
   - новый `id` → 🟢 «Новый зелёный ценник»;
   - тот же `id`, цена снизилась → 🟡 «Цена снизилась»;
   - остальное → молчит.
7. Отправляет одно сообщение в Telegram (HTML, ссылка в имени товара).
8. Повторяет раз в час.

## Требования

- Python 3.11+
- Playwright + Chromium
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

## Первый запуск (один раз, вручную)

```bash
python scripts/init_state.py
```

Откроется браузер. Выберите адрес доставки, закройте попапы, вернитесь
в терминал и нажмите Enter. Скрипт сохранит сессию в `state.json`
(файл в git не попадает).

## Запуск

```bash
python -m src.bot
```

Первый прогон выполняется сразу. Если снимка ещё нет, все найденные товары
придут как новые. Снимок сохраняется в `data/last_items.json` (каталог
создаётся автоматически).

Остановка — `Ctrl+C` или `SIGTERM`: бот завершает текущую итерацию
и выходит, не дожидаясь конца интервала.

## Переменные окружения

Значения читаются из окружения и из `.env` в корне проекта. Переменные
окружения имеют приоритет над `.env`.

| Переменная | Обязательна | По умолчанию | Описание |
|---|---|---|---|
| `TG_TOKEN` | да | — | токен Telegram-бота |
| `TG_CHAT_ID` | да | — | id чата/пользователя |
| `INTERVAL_SEC` | нет | `3600` | период проверки, секунды |
| `HEADLESS` | нет | `1` | `1` — headless Chromium, `0` — показывать окно |
| `MIN_ITEMS` | нет | `3` | порог «слишком мало товаров»; при меньшем результате снимок не обновляется |
| `MIN_DROP_PCT` | нет | `0` | минимальное снижение цены в процентах для уведомления |
| `STATE_FILE` | нет | `state.json` | путь к storage_state Playwright |
| `ITEMS_FILE` | нет | `data/last_items.json` | путь к снимку последних товаров |

Относительные пути в `STATE_FILE` и `ITEMS_FILE` считаются от корня проекта.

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
