# Тестирование

## Уровни

| Уровень | Что | Где |
|---|---|---|
| Unit | `parse_price`, `diff_items`, `format_*`, `split_message`, `outbox`, `load_last`/`save_last`, `check_once` | `tests/test_parser.py` |
| Fixture | парсер на сохранённом HTML модалки | `tests/fixtures/modal_green_prices.html` |
| Smoke | реальный запуск `fetch_green_prices()` | вручную / по расписанию вне репозитория |

## Подготовка

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
playwright install chromium
pytest
```

Если установить браузер Playwright нельзя, можно использовать системный
Chrome:

```bash
pytest --browser-channel chrome
```

Unit- и fixture-тесты не обращаются к сети и не используют Telegram.
Те же тесты запускаются в CI (`.github/workflows/tests.yml`) на каждый push
в `main` и pull request.

## Unit-тесты (пример)

```python
# tests/test_parser.py
import pytest
from src.parser import parse_price
from src.state import diff_items
from src.telegram import format_updates

@pytest.mark.parametrize("raw,expected", [
    ("175", 175.0),
    ("1 131", 1131.0),
    ("1\u2009131", 1131.0),
    ("175,50", 175.5),
    ("", 0.0),
    ("abc", 0.0),
])
def test_parse_price(raw, expected):
    assert parse_price(raw) == expected


def test_diff_new_and_drop():
    prev = {"1": {"id": "1", "price": 100}, "2": {"id": "2", "price": 200}}
    cur = [
        {"id": "1", "price": "100", "name": "A", "url": "u1", "unit": "шт"},
        {"id": "2", "price": "150", "name": "B", "url": "u2", "unit": "шт"},
        {"id": "3", "price": "50", "name": "C", "url": "u3", "unit": "шт"},
    ]
    new, drops = diff_items(cur, prev)
    assert [x["id"] for x in new] == ["3"]
    assert [x["id"] for x in drops] == ["2"]
    assert drops[0]["price_changed_from"] == 200.0
    assert drops[0]["drop_pct"] == 25.0
```

Фактический набор тестов шире:

- `parse_price`: пробелы, `\u2009`, запятая, валюта, пустая строка,
  нечисловой мусор;
- `diff_items`: новый товар, снижение, рост, равенство, порог
  `min_drop_pct`, старый формат-список;
- `state`: атомарная запись, нормализация цен в числа, миграция списка,
  отсутствующий снимок, фикстура снимка;
- `telegram`: ссылка в имени, экранирование кавычек и `&`, URL,
  блок 🟡 со `<s>` и процентом, payload `sendMessage`, отсутствие
  credentials, payload `sendMessage`/`getUpdates`/`setMyCommands`,
  `editMessageText` при ответе «message is not modified»;
- `telegram`/разбиение: части уведомления не превышают лимит 4096
  (включая теги), заголовки повторяются, длинное сообщение делится по
  строкам; payload `sendMessage` для каждой части; временные (сеть, 429,
  5xx) и постоянные (400) ошибки различаются; `retry_after` для 429
  учитывается;
- `outbox`: атомарная запись, запись на пару «часть × chat_id», FIFO и
  блокировка следующих частей чата после ошибки, успешное удаление,
  экспоненциальная задержка повтора, удаление постоянных ошибок и
  неактуальных chat_id, повреждённый файл;
- `settings`: значения по умолчанию, слияние частичного JSON, тихие часы
  через полночь, пустое окно, пауза;
- `menu`: главное меню из 4 разделов, статус, переключение уведомлений,
  пауза, выбор тихих часов, смена адреса текстом, сброс на `.env`,
  неавторизованный чат;
- `parser`: фильтрация незелёных карточек, HTML-сущности в имени,
  закрытие купона и онбординга, три состояния зелёной секции
  (`empty` / `slider` / `modal`), открытие модалки по актуальной кнопке
  «Показать все» с проверкой заголовка, парсинг слайдера без маркера
  `data-is-green`, сравнение адресов и переключение на сохранённый
  адрес из «Моих адресов», извлечение рейтинга;
- `browser_context`: headless Playwright запускает полный Chromium
  (`channel="chromium"`), headful не добавляет channel, CDP-режим не
  запускает Playwright-браузер;
- `fetch_green_prices`/сессия: в Playwright-режиме после успешного
  `open_green_modal` сохраняется `storage_state`, в CDP-режиме не
  сохраняется; запись атомарная, права `600`;
- `_goto`/HTTP: 401/403 QRATOR, 429/5xx, 401 с рабочей страницей, задержка
  появления HTTP-ошибки и таймаут networkidle; `check_once` логирует
  HTTP-ошибку без traceback;
- `check_once`: пустой результат не сохраняется, короткий непустой
  результат сохраняется с WARNING, валидный результат сохраняется
  и отправляется, исключение парсера логируется;
  при ошибке Telegram снимок обновляется, а часть остаётся в очереди;
  при ошибке записи очереди снимок не обновляется; в режиме отладки
  данные парсинга печатаются в консоль без вызова API; выключенные
  уведомления и отдельные типы событий фильтруются; стартовое сообщение
  также проходит через очередь;
  `_skip_check()` учитывает паузу и тихие часы.
- `init_state`: HTTP 403 и закрытие браузера обрабатываются сообщением
  без traceback;
- `DRY_RUN`/отладка: сообщение не уходит в API; CDP-режим не требует
  `state.json`; флаги `--headless`/`--no-headless` разбираются.

## Fixture-тест парсера

```python
def test_parse_modal_fixture(page):
    html = Path("tests/fixtures/modal_green_prices.html").read_text(encoding="utf-8")
    page.set_content(f"<html><body>{html}</body></html>")
    items = parse_green_prices(page)
    assert len(items) >= 3
    assert all(x["is_green"] for x in items)
    first = items[0]
    assert first["id"] == "79018"
    assert first["price"] == "175"
    assert first["old_price"] == "292"
    assert first["url"].startswith("https://vkusvill.ru/goods/")
```

В фикстуре 4 карточки: штучные и весовые товары, цена `1 131`
с пробелом. Отдельный тест проверяет фильтрацию карточек без маркера
`data-is-green="Y"`.

## Smoke-тест (вручную)

```bash
# 1. Проверить, что модалка открывается и парсится
python scripts/dump_modal.py --headless 0

# 2. Проверить diff: два запуска подряд
python -c "from src.parser import fetch_green_prices; \
           items = fetch_green_prices(); \
           print(len(items), items[0] if items else None)"
# → N товаров; запустить ещё раз → те же N, new=0 при том же снимке
```

Для второго запуска можно сравнить снимок до/после:

```bash
python -c "from src.state import load_last; print(len(load_last()))"
```

## Чек-лист приёмки

- [ ] `pytest tests/` — зелёный.
- [ ] `python scripts/init_state.py` создаёт `state.json`.
- [ ] Первый запуск не падает, `data/last_items.json` создан.
- [ ] Второй запуск через 1 мин → «Изменений нет» (новых/снижений 0).
- [ ] Ручное удаление товара из `last_items.json` → он приходит как новый.
- [ ] Ручное изменение `price` в `last_items.json` (вверх) → приходит как снижение.
- [ ] Пустой список (эмуляция) → снимок не перезаписан.
- [ ] Короткий непустой список (< `MIN_ITEMS`) → снимок обновлён, в логе WARNING.
- [ ] Telegram-сообщение: ссылка в имени, HTML не ломается на кавычках.
