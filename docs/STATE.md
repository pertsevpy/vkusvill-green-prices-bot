# Состояние и diff

## Файлы

| Файл | Формат | Назначение | Переопределяется |
|---|---|---|---|
| `state.json` | Playwright storage_state | сессия + адрес доставки | `STATE_FILE` |
| `data/last_items.json` | JSON dict `id -> item` | последний снимок зелёных | `ITEMS_FILE` |
| `data/settings.json` | JSON dict | настройки меню: адрес, уведомления, пауза, тихие часы | `SETTINGS_FILE` |

Все три файла не попадают в git. `state.json` создаётся через
`scripts/init_state.py` (адрес из `ADDRESS`, по умолчанию «Москва»,
делается текущим); если свежий Playwright-браузер получает 403 от QRATOR,
сессию экспортируют из работающего CDP Chrome через
`scripts/export_state.py`. После успешной проверки в Playwright-режиме бот
атомарно сохраняет обновлённые cookies/localStorage обратно в `state.json`
(права `600`); файл должен быть доступен на запись. Снимок — ботом.

В CDP-режиме (`CDP_URL`) `state.json` не используется: сессия и адрес
доставки живут в профиле обычного Chrome, к которому подключается бот.

## Схема `data/settings.json`

```json
{
  "address": "",
  "notifications": {
    "enabled": true,
    "new_items": true,
    "price_drops": true
  },
  "pause_until": null,
  "quiet_hours": {
    "enabled": false,
    "start": "22:00",
    "end": "08:00"
  }
}
```

- `address` — переопределение адреса из меню; пустая строка означает
  использовать `ADDRESS` из `.env`.
- `pause_until` — Unix-время окончания паузы проверок или `null`.
- `quiet_hours` — окно, когда проверки не выполняются; может переходить
  через полночь. При `start == end` окно не действует.
- Выключение уведомлений не останавливает проверки; пауза и тихие часы
  останавливают сами проверки.
- Настройки общие для всех chat_id из `TG_CHAT_ID`.

## Схема `data/last_items.json`

```json
{
  "79018": {
    "id": "79018",
    "name": "Конфеты \"Трюфель из белого шоколада\", 200 г",
    "url": "https://vkusvill.ru/goods/konfety-tryufel-iz-belogo-shokolada-79018/",
    "price": 175.0,
    "old_price": 292.0,
    "unit": "шт",
    "rating": "4.8",
    "is_green": true,
    "max_qty": "2"
  }
}
```

- Ключ — строка `id` (в JSON всегда string).
- `price` / `old_price` в снимке — числа (`float`).
- В парсере `price` приходит строкой и нормализуется `parse_price()`.
- `save_last()` сам приводит `price` и `old_price` к числам, даже если
  получил строки.

## Алгоритм `diff_items`

```python
new_items = []
price_drops = []

for it in current:
    key = str(it["id"])
    cur = parse_price(it["price"])
    if key not in previous:
        new_items.append(it)
        continue
    prev = parse_price(previous[key]["price"])
    if cur and prev and cur < prev:
        pct = (prev - cur) / prev * 100
        if pct >= min_drop_pct:          # по умолчанию config.MIN_DROP_PCT
            item = dict(it)
            item["price_changed_from"] = prev
            item["drop_pct"] = round(pct, 1)
            price_drops.append(item)
```

Порог можно передать третьим аргументом `diff_items(..., min_drop_pct=5)`;
если не передан, используется `MIN_DROP_PCT` из конфигурации.

## Матрица событий

| Событие | `new_items` | `price_drops` | Сообщение |
|---|---|---|---|
| Новый `id` | ✅ | — | 🟢 |
| Тот же `id`, цена ↓ ≥ порога | — | ✅ | 🟡 |
| Тот же `id`, цена ↓ < порога | — | — | молчит |
| Тот же `id`, цена ↑ | — | — | молчит |
| Тот же `id`, цена = | — | — | молчит |
| `id` пропал | — | — | молчит (снимок перезаписан) |
| Список пуст | — | — | молчит, снимок не трогаем |
| Список < `MIN_ITEMS` | — | — | молчит, снимок не трогаем |

## Миграция старого формата

Если `last_items.json` — список (старый формат):

```python
if isinstance(data, list):
    return {str(x["id"]): x for x in data if isinstance(x, dict) and "id" in x}
```

`load_last()` поддерживает оба формата, а `diff_items()` дополнительно
принимает список как предыдущий снимок.

## Правила

- `save_last()` вызывается всегда, когда список валиден
  (не пуст и ≥ `MIN_ITEMS`), даже если изменений нет.
- `save_last()` не вызывается при исключении парсинга, пустом списке
  или списке меньше `MIN_ITEMS`.
- Запись атомарна: временный `*.tmp` и `os.replace`. При сбое временный
  файл удаляется.
- Снимок можно безопасно удалить: следующий прогон придёт как первый
  и пришлёт все товары как новые.
- При первом запуске (файла нет) все товары — «новые».
- `MIN_DROP_PCT = 0` → уведомлять о любом снижении.
- Если Telegram не доставил сообщение, это логируется; снимок всё равно
  обновляется в соответствии с правилом выше.
