# Эксплуатация

## Деплой

### Вариант A — systemd

Проект должен быть установлен в `/opt/vv-green-bot` вместе с `.venv`,
зависимостями и установленным Chromium. Сессию `state.json` удобно
создать заранее на машине с графическим окружением.

```bash
sudo useradd --system --home-dir /opt/vv-green-bot \
  --shell /usr/sbin/nologin vgbot
sudo chown -R vgbot:vgbot /opt/vv-green-bot
```

```ini
# /etc/systemd/system/vv-green-bot.service
[Unit]
Description=VkusVill green prices bot
After=network-online.target

[Service]
WorkingDirectory=/opt/vv-green-bot
EnvironmentFile=/opt/vv-green-bot/.env
Environment=PYTHONUNBUFFERED=1
ExecStart=/opt/vv-green-bot/.venv/bin/python -m src.bot
Restart=always
RestartSec=30
User=vgbot

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now vv-green-bot
systemctl status vv-green-bot
```

Права `vgbot` должны позволять чтение `state.json` и запись в `data/`;
в Playwright-режиме также запись `state.json` (бот обновляет сессию).

### Вариант B — Docker

```bash
mkdir -p session
docker build -t vv-green-bot .
docker run -d --name vv-green \
  --restart unless-stopped \
  --env-file .env \
  -e CDP_URL= \
  -e STATE_FILE=/app/session/state.json \
  -v "$PWD/session:/app/session" \
  -v "$PWD/data:/app/data" \
  vv-green-bot
```

Каталог `session/` монтируется read-write: бот сохраняет туда обновлённые
cookies/localStorage после успешных проверок. Перед первым запуском положите
в него `state.json` (например, `cp state.json session/state.json`).

`-e CDP_URL=` явно очищает `CDP_URL` из env-файла: в контейнере нет
запущенного Chrome, поэтому нужен Playwright-режим. Если же вы хотите
использовать CDP и в контейнере, Chrome должен работать внутри него или
рядом, а `CDP_URL` должен указывать на доступный адрес.

`last_items.json` пишется в `data/` (в контейнере это
`/app/data/last_items.json` — значение по умолчанию для `ITEMS_FILE`).
Перед запуском контейнера файл `session/state.json` должен уже существовать.
Если файл сессии создан свежим Playwright-браузером и сайт вернул 403
(например, в файле остался только `qrator_jsr`), экспортируйте сессию из
работающего CDP Chrome на хосте сразу в каталог `session/`:

```bash
python scripts/export_state.py --output session/state.json
```

Скрипт использует `CDP_URL` и сохраняет `state.json` (или путь из
`--output`). Затем этот файл монтируется в контейнер как обычно.
Настройки меню (`settings.json`) и очередь недоставленных уведомлений
(`outbox.json`) также лежат в `data/` и сохраняются благодаря volume
`-v "$PWD/data:/app/data"`. Без этого volume очередь будет теряться при
пересоздании контейнера.
Тихие часы считаются по локальному времени контейнера; если оно отличается
от нужного, добавьте при запуске `-e TZ=Europe/Moscow`.

## Логи

Формат: `%(asctime)s %(levelname)s %(message)s`.

Ключевые события:

- `=== Проверка ===` — начало итерации;
- `Проверка пропущена: пауза` / `тихие часы` — запросы к сайту не выполнялись;
- `Запуск меню Telegram` — поток команд и кнопок запущен;
- `Применён адрес из настроек меню` — адрес из `settings.json` применён при старте;
- `Модалка открыта: ...` — модалка найдена;
- `Новых: N, снижений: M` — результат diff;
- `Парсинг упал` — исключение в парсере (с traceback);
- `Сайт вернул HTTP 401/403 ...` — QRATOR или протухшая сессия;
  проверка остановлена, traceback не печатается;
- `Сайт вернул HTTP 429/5xx ...` — rate limit или временная недоступность
  сайта; проверка остановлена без traceback;
- `Сообщение отправлено в Telegram` — доставка части одному чату;
- `В очередь Telegram добавлено сообщений: N` — части новых уведомлений
  сохранены в `outbox.json`;
- `Очередь Telegram: доставлено N, ошибок M, удалено K, осталось P` —
  итог попытки разобрать очередь;
- `Сетевая ошибка Telegram ... повтор через N с` — временный сбой связи
  или API, отправка повторится (всего до 3 попыток на часть);
- `Не удалось отправить в Telegram ... после 3 попыток` — сетевая ошибка;
  в основном цикле часть остаётся в очереди, а снимок при этом всё равно
  обновляется;
- `Очередь Telegram: сообщение не доставлено ... попытка N, повтор через N с` —
  часть сохранена для следующего повтора;
- `Очередь Telegram: постоянная ошибка ... сообщение удалено` — Telegram
  отклонил часть навсегда (например, 400) или chat_id больше не настроен;
- `Список зелёных ценников пуст ...` — снимок не обновлён;
- `Товаров N < MIN_ITEMS=...` — предупреждение о возможно неполном
  парсинге; снимок всё равно обновляется.

```bash
journalctl -u vv-green-bot -f
# Для Docker:
docker logs -f vv-green
```

Ошибки Playwright, не связанные с HTTP-статусом, логируются с `log.exception`
— stack trace сохраняется. HTTP-ошибки обрабатываются отдельно как WARNING.

## Мониторинг

| Что | Как |
|---|---|
| Бот жив | `systemctl is-active vv-green-bot` / `docker inspect -f '{{.State.Running}}' vv-green` |
| Проверки идут | `=== Проверка ===` в логе раз в `INTERVAL_SEC` (кроме паузы и тихих часов) |
| Нет спама ошибок | счётчик `ERROR` в логе |
| Telegram доставляет | лог `Сообщение отправлено в Telegram`, ответ API 200 |
| Недоставленных нет | `/status` → «Очередь уведомлений: пусто»; файл `data/outbox.json` пуст или отсутствует |
| Меню отвечает | `/status` в Telegram; в логе нет ошибок `getUpdates` |
| Настройки меню | `/status` → пауза/тихие часы/уведомления; файл `data/settings.json` |

Проверить последнюю проверку:

```bash
# systemd
journalctl -u vv-green-bot -o cat --since "-2 hours" \
  | grep "=== Проверка ===" | tail -1

# Docker
docker logs --since 2h vv-green 2>&1 \
  | grep "=== Проверка ===" | tail -1
```

## Управление из Telegram

При заданных `TG_TOKEN`, `TG_CHAT_ID` и `DRY_RUN=0` бот запускает поток
long polling и принимает команды `/menu`, `/status`, `/address`,
`/notifications`, `/help`. Меню доступно только chat_id из `TG_CHAT_ID`.

- **Пауза** и **тихие часы** останавливают сами проверки — запросов
  к VkusVill в это время нет.
- Выключение **уведомлений** останавливает только сообщения, проверки
  продолжаются. Уже накопленная очередь при этом не удаляется: она
  отправится после включения уведомлений.
- **Пауза** и **тихие часы** откладывают и повтор недоставленных уведомлений:
  цикл проверки пропускается целиком.
- Адрес, заданный через меню, сохраняется в `data/settings.json` и
  применяется при следующей проверке.
- Тихие часы по умолчанию выключены; начало и конец задаются с точностью
  до часа, окно может переходить через полночь.

## Типичные проблемы

| Симптом | Причина | Лечение |
|---|---|---|
| Сайт отвечает `401`/`403` в окне Playwright (`QRATOR`) | антибот не принимает браузер/UA | проверить, что headless запускает полный Playwright Chromium (`channel="chromium"`); если блокировка остаётся — использовать CDP-режим (см. ниже) |
| Купон «−200 ₽» или онбординг перекрывают корзину | autoshow-попапы VkusVill | `close_popups()` закрывает их автоматически; при смене вёрстки проверить `#js-cart-yellow-promocode .VV_ModalCloser` |
| `Файл сессии ... не найден` | нет `state.json` | `python scripts/init_state.py` |
| `Адрес доставки не выбран` | `state.json` протух | пересоздать сессию |
| В корзине нет блока «Зелёные ценники» | корзина пуста / изменилась вёрстка | проверить `cart_is_empty()`, снять дамп |
| Открылась не та модалка | открылись «Забытые товары» | проверить текст заголовка и селекторы |
| `Bad Request: can't parse entities` | неэкранированный `&`, `<`, `>` | `html.escape()` в `format_*` |
| Капча | частые запуски или смена сети | увеличить `INTERVAL_SEC`, сменить IP; обхода капчи нет |
| Chromium не стартует | нет зависимостей | `playwright install --with-deps chromium` |
| Снимок не обновляется | пустой список или исключение парсинга | проверить дамп; `MIN_ITEMS` теперь только предупреждение и снимок не блокирует |
| `state.json` в git | утечка сессии | он в `.gitignore`; удалить из индекса и пересоздать сессию |
| Ночью нет проверок | включены тихие часы или пауза | проверить `/status` и `/notifications` |
| Тихие часы не действуют | начало и конец совпадают или часы выключены | выбрать разные часы и включить тихие часы |
| Меню не отвечает | нет `TG_TOKEN`/`TG_CHAT_ID`, `DRY_RUN=1`, другой экземпляр бота с тем же токеном | проверить `.env`, остановить второй экземпляр |
| В логе `getUpdates` ошибка | вебхук/конфликт другого polling | удалить вебхук или остановить второй экземпляр; бот использует long polling |
| Бот сразу завершился | нет `state.json` (без `CDP_URL`) | см. сообщение в логе; создать сессию через `scripts/init_state.py` |
| `state.json` маленький, сайт отвечает 403 | свежий Playwright-браузер заблокирован QRATOR | экспортировать сессию из рабочего CDP Chrome: `python scripts/export_state.py` |
| После нескольких успешных проверок сайт отвечает 403 | истекли короткоживущие QRATOR-куки | Playwright-режим сохраняет state после успешных проверок; при необходимости обновить сессию из CDP Chrome: `python scripts/export_state.py` |
| Уведомления не приходят, в `/status` очередь растёт | Telegram недоступен, неверный токен или сеть | проверить `data/outbox.json`, лог ошибок Telegram, `TG_TOKEN`; очередь повторится автоматически |
| Часть уведомлений пропала навсегда | постоянная ошибка Telegram (например, 400) или chat_id удалён из `TG_CHAT_ID` | искать в логе `постоянная ошибка ... удалено`; исправить сообщение/настройки |

## CDP-режим (существующий Chrome)

CDP-режим полезен на домашнем сервере, когда бот должен работать с уже
запущенным Chrome и его профилем. Он не использует `state.json` и
не зависит от `HEADLESS`. Откройте обычный Chrome с remote debugging:

```bash
google-chrome --remote-debugging-port=9222 \
  --user-data-dir="$HOME/.local/share/vv-green-chrome" \
  --no-first-run --no-default-browser-check \
  https://vkusvill.ru/
```

На Wayland порт `9222` может не открыться: добавьте
`--ozone-platform=x11 --disable-gpu`. При ошибке sandbox — `--no-sandbox`
(осознанно, это снижает изоляцию браузера).

Выберите адрес доставки в этом окне и оставьте Chrome запущенным. В `.env`:

```env
CDP_URL=http://127.0.0.1:9222
DRY_RUN=1
```

Бот будет открывать новую вкладку в этом Chrome, выполнять проверку
и закрывать вкладку; само окно Chrome не закрывается. `state.json`
в этом режиме не нужен, `HEADLESS` не применяется. Для реальной отправки
заполните `TG_TOKEN`/`TG_CHAT_ID` и установите `DRY_RUN=0`.
Если `TG_TOKEN`/`TG_CHAT_ID` не заданы, бот автоматически работает в режиме
отладки и печатает данные парсинга в консоль без запросов к `api.telegram.org`.

CDP-порт должен быть доступен только с localhost: не публикуйте его
во внешнюю сеть.

## Playwright-режим (без CDP)

Если `CDP_URL` пуст, бот сам запускает полный Playwright Chromium. При
`HEADLESS=1` используется `channel="chromium"`, а не headless shell:
headless shell не проходит сценарий выбора адреса. Нужен `state.json`
(`STATE_FILE`). Для Docker этот режим предпочтителен; в примере выше он
включается через `-e CDP_URL=`.

После успешной проверки бот сохраняет обновлённые cookies/localStorage
обратно в `STATE_FILE`. QRATOR-куки короткоживущие; если сессия всё равно
истекает, обновляйте её из работающего CDP Chrome
(`scripts/export_state.py`, например по таймеру).

Если `scripts/init_state.py` получает 403 от QRATOR, используйте экспорт
из рабочего CDP Chrome: `python scripts/export_state.py`.

`STEALTH=1` включает дополнительную маскировку (`AutomationControlled`,
«человеческое» окружение и `playwright-stealth`), но для работы с сайтом
достаточно полного Chromium.

## Обновление селекторов

1. Запустить `python scripts/dump_modal.py --headless 0`.
2. Сравнить вывод и сохранённый HTML (`docs/dumps/`) с `docs/SELECTORS.md`.
3. Обновить селекторы в `src/parser.py` и документ `docs/SELECTORS.md`.
4. Прогнать `pytest`.
5. При необходимости обновить фикстуру
   `tests/fixtures/modal_green_prices.html`.

## Бэкапы

- `data/last_items.json` — не критично: восстановится за один прогон.
- `data/outbox.json` — желательно сохранять при бэкапе, если есть
  недоставленные уведомления; после потери файла они не восстановятся.
- `state.json` — критично: без него нужен ручной `scripts/init_state.py`
  или экспорт из CDP Chrome (`scripts/export_state.py`).
- `.env` — хранить в секретах, не в git.

## Ротация

- `state.json` — бот обновляет его после успешных проверок; при 403/истечении
  QRATOR-куков экспортировать из работающего CDP Chrome
  (`scripts/export_state.py`).
- `data/last_items.json` — не растёт (перезапись), чистить не нужно.
- `data/outbox.json` — уменьшается по мере доставки; удалять вручную можно
  только осознанно, это отбросит недоставленные уведомления.
- `docs/dumps/` — диагностические дампы, в git не попадают; можно
  периодически удалять.
