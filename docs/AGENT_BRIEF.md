# Бриф для агентов (AI / автономные исполнители)

## Контекст

Проект: Telegram-бот, парсит «Зелёные ценники» vkusvill.ru через Playwright.
Язык: Python 3.11.
Инфраструктура: см. `README.md`, `docs/ARCHITECTURE.md`.
В headless-режиме Playwright использует полный Chromium (`channel="chromium"`),
а не headless shell. Если QRATOR всё же блокирует Playwright, используйте
`CDP_URL` (подключение к обычному Chrome). Для Playwright-режима нужен
`state.json`; если свежий Playwright получает 403, сессию экспортируют из
CDP Chrome через `scripts/export_state.py`. Если `TG_TOKEN`/`TG_CHAT_ID`
не заданы, бот автоматически работает в режиме отладки (печатает данные
парсинга и не обращается к `api.telegram.org`); принудительно включить
отладку можно `DRY_RUN=1`.
Флаги `--headless`/`--no-headless` переопределяют `HEADLESS`.

## Твоя зона ответственности

Выбери одну или несколько зон — по задаче.

### A. Parser Agent

- **Файлы:** `src/parser.py`, `docs/SELECTORS.md`.
- **Задача:** поддерживать `fetch_green_prices()` в рабочем состоянии.
- **Вход:** HTML-дампы модалки / главной / корзины.
- **Выход:** `list[dict]` с полями
  `id, name, url, price, old_price, unit, rating, is_green, max_qty`.
- **Критерии:**
  - `is_green == True` у всех элементов (карточки без маркера отбрасываются);
  - `url` абсолютный (`https://vkusvill.ru/goods/...`);
  - `price` — строка-число без пробелов;
  - при смене вёрстки обновить `docs/SELECTORS.md` и фикстуру.
- **Запрещено:** менять `diff_items`, `format_*`, `state.*`.

### B. Diff Agent

- **Файлы:** `src/state.py`, `docs/STATE.md`.
- **Задача:** `diff_items(current, previous) -> (new_items, price_drops)`.
- **Критерии:**
  - новый `id` → `new_items`;
  - тот же `id`, `price < prev.price` и `pct >= MIN_DROP_PCT` → `price_drops`
    с полями `price_changed_from`, `drop_pct`;
  - рост цены / равенство → ничего;
  - `parse_price` устойчив к `"1 131"`, `"175,50"`, `""`.
- **Запрещено:** трогать `src/parser.py`.

### C. Telegram Agent

- **Файлы:** `src/telegram.py`, `src/outbox.py`.
- **Задача:** форматирование, разбиение и доставка уведомлений; очередь
  недоставленных частей.
- **Критерии:**
  - `parse_mode="HTML"`, `disable_web_page_preview=True`;
  - ссылка **в имени товара**: `<a href="URL">NAME</a>`;
  - `html.escape` для имени и URL;
  - два блока: 🟢 новые, 🟡 снижение (со `<s>старая</s>` и `−X%`);
  - часть сообщения не превышает лимит Telegram 4096 с учётом тегов;
    заголовки блоков повторяются;
  - недоставленные временные ошибки сохраняются в `outbox.json` и
    повторяются, успешные и постоянные ошибки удаляются; FIFO на chat_id
    соблюдается.
- **Запрещено:** использовать MarkdownV2; терять часть уведомления при
  ошибке Telegram; дублировать очередь вне `outbox.py`.

### D. Ops Agent

- **Файлы:** `Dockerfile`, `docs/OPERATIONS.md`, systemd unit
  (описывается в `docs/OPERATIONS.md`).
- **Задача:** деплой, логи, healthcheck.
- **Критерии:**
  - `state.json` не в git;
  - `last_items.json` в persistent volume (`/app/data`);
  - graceful shutdown по `SIGTERM`;
  - лог `=== Проверка ===` раз в `INTERVAL_SEC`.

### E. QA Agent

- **Файлы:** `tests/`, `docs/TESTING.md`.
- **Задача:** unit + fixture + smoke.
- **Критерии:**
  - `pytest tests/` зелёный;
  - покрыты: `parse_price`, `diff_items` (4 кейса), `format_updates`
    (экранирование), разбиение сообщений и очередь;
  - fixture-тест на `modal_green_prices.html`.

### F. Menu Agent

- **Файлы:** `src/menu.py`, `src/settings.py`, `src/runtime.py`,
  `docs/ARCHITECTURE.md`, `docs/STATE.md`, `docs/OPERATIONS.md`.
- **Задача:** команды и инлайн-меню Telegram, настройки, тихие часы и статус.
- **Критерии:**
  - доступ к меню только для chat_id из `TG_CHAT_ID`;
  - тихие часы и пауза останавливают проверки (запросы к сайту);
  - выключение уведомлений останавливает только сообщения;
  - настройки хранятся в `data/settings.json`, файл не в git;
  - ошибки меню не должны ронять основной цикл проверок.

## Общие правила для всех агентов

1. **Не менять контракты** между модулями без обновления документации.
2. **Селекторы** — только в `parser.py`; при изменении синхронно
   `docs/SELECTORS.md`.
3. **Состояние** — снимок только через `state.py`, очередь только через
   `outbox.py`; не писать в `last_items.json` и `outbox.json` напрямую.
4. **Настройки меню** — только через `settings.py`; не менять `.env`
   из кода.
5. **HTML в Telegram** — только `html.escape`; никаких f-строк с сырыми
   именами.
6. **Пустой список** — не сохранять снимок (защита от шума).
7. **Тесты** — при любом изменении `diff_items`/`parse_price`/`format_*`/
   `split_message`/`outbox` добавить или обновить unit-тест.
8. **Коммиты** — атомарные, Conventional Commits с зоной:
   `feat(parser): ...`, `fix(state): ...`, `test: ...`, `docs: ...`.
   Зоны: `parser`, `state` (diff), `telegram`, `outbox`, `bot`, `config`,
   `scripts`, `tests`, `docs`, `build`.

## Definition of Done (для любой задачи)

- [ ] Код в `src/` соответствует контракту модуля.
- [ ] `pytest tests/` зелёный.
- [ ] Документ в `docs/` обновлён (если менялись селекторы/формат/поведение).
- [ ] Нет секретов в коде и в git (`state.json`, `.env`).
- [ ] Логи не содержат `ERROR` на штатном прогоне.

## Как агенту проверить себя

```bash
# 1. unit
pytest tests/ -q

# 2. парсер на фикстуре
pytest tests/test_parser.py::test_parse_modal_fixture -q

# 3. dry-run парсера (без Telegram)
python -c "from src.parser import fetch_green_prices; \
           items = fetch_green_prices(); \
           print(len(items), items[0] if items else None)"

# 4. diff на синтетике
python -c "from src.state import diff_items; \
           print(diff_items([{'id':'1','price':'50','name':'A','url':'u','unit':'шт'}], \
                            {'1':{'id':'1','price':100}}))"
```

## Эскалация

Если:

- селектор не находится после 3 попыток → приложить `inner_html()` контейнера;
- `state.json` протух → запросить у человека `scripts/init_state.py`;
- капча → остановить цикл, уведомить, увеличить `INTERVAL_SEC`.

## Контакты / артефакты

- Репозиторий: <https://github.com/pertsevpy/vkusvill-green-prices-bot>
- Дампы: `docs/dumps/` (не в git, по запросу).
- Секреты: `.env` (в секрет-хранилище).
