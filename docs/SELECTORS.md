# Селекторы и разметка vkusvill.ru

> Селекторы актуальны на 21.12.2026 (по дампам из исходного ТЗ).
> При смене вёрстки обновлять здесь и в `src/parser.py`.

## Шапка / состояние

| Назначение | Селектор | Примечание |
|---|---|---|
| Кнопка адреса | `button.js-delivery__shopselect--form-show` | — |
| Адрес НЕ выбран | класс `_no_delivery` на кнопке | `_no_address` тоже бывает |
| Текст адреса | `.js-header-address-text` | — |
| Корзина (пустая) | `a.js-delivery__basketHeader.DeliveryBasket__stateEmpty` | — |
| Корзина (не пустая) | `a.js-delivery__basketHeader:not(.DeliveryBasket__stateEmpty)` | — |
| Сумма | `.js-delivery__basket--totals_products-price .UniversMainIcBtn__TextPrice` | — |
| Cookie-баннер | `.js-cookie-warning-close` | закрывать перед кликами |
| Онбординг (fader) | `.VV25_OnboardingModal__Fader` | клик закрывает; закрывать раньше остальных попапов |
| Онбординг | `button.js-vv25-onboarding-closer` | закрывать перед кликами |
| Купон «−200 ₽ от 1000 ₽» | `#js-cart-yellow-promocode .VV_ModalCloser` | autoshow в корзине; закрывать до прокрутки и кликов |
| `body.modal-open` | ⚠️ НЕ использовать как маркер нужной модалки | ставится при любом попапе |

> Порядок закрытия попапов важен: если виден онбординг-fader, он
> перехватывает клики и по кнопке закрытия купона. Сначала закрываем fader,
> затем купон. Это делает `close_popups()` в `src/parser.py`.

## Адрес доставки

| Назначение | Селектор | Примечание |
|---|---|---|
| Окно «Мои адреса» | `#js-my-addresses` | подгружается AJAX после клика по кнопке адреса |
| Сохранённый адрес | `#js-my-addresses-addresses-list .js-saved-addr-item` | текст в `.VV_Radio__Title` |
| Подтвердить выбранный адрес | `#js-my-addresses .VV23_RWayModal__Footer button` с текстом `Выбрать` | кнопка вне `.VV23_RWayModal_Addresses__Form` |
| Добавить новый адрес | `.js-my-addresses-add-new-button` | — |
| Поле ввода адреса | `#js-my-addresses-address` | — |
| Подсказка адреса | `li.js-suggest` | берётся первая |
| Слоты доставки | `#js-delivery-slots-modal` | выбрать «Ближайшие 2 часа» |

> Бот сравнивает `ADDRESS` с текстом адреса в шапке по значимым словам:
> сокращения «ул.»/«улица», инициалы и номер дома учитываются. Конкретный
> адрес (с запятой или цифрой) становится текущим: если он уже сохранён,
> бот нажимает «Выбрать», иначе добавляет его через подсказки. Если в
> `ADDRESS` указан только город, уже выбранный адрес не меняется.
>
> Клики и ожидания в адресном окне сделаны через DOM и явные опросы:
> Playwright `click()`/`wait_for()` могут зависать, если окно Chrome
> свёрнуто и кадры не рисуются.

## Карточка товара (листинг / главная)

| Поле | Селектор |
|---|---|
| Карточка | `.ProductCard.js-product-v-tizer` |
| `id` | `[data-id]` на `.ProductCard` |
| Название (полное) | `a.ProductCard__link` → атрибут `title` |
| Ссылка | `a.ProductCard__link` → `href` |
| Цена (число) | `.js-datalayer-catalog-list-price` |
| Старая цена | `.js-datalayer-catalog-list-price-old` |
| Рейтинг | `.ProductCard__ratingText` (`4.8`) |
| Кнопка «В корзину» | `button.js-delivery__basket--add` |
| Штучный товар | `[data-step="1"]` |
| Весовой товар | `[data-step="0.1"]` |

## Модалка «Зелёные ценники»

| Назначение | Селектор |
|---|---|
| Контейнер модалки | `.VV_StandartModal__Inner` |
| Заголовок | `.VV_StandartModal__Title` → текст `Зелёные ценники (-40%)` |
| Тело (scroll) | `#js-modal-cart-prods-scroll` |
| Список | `#js-modal-cart-prods-items` |
| Один товар | `.js-modal-cart-prods__item` |
| Карточка | `.ProductCard[data-id]` |
| Маркер «зелёный» | `button[data-is-green="Y"]` |
| `data-price-type="5"` | признак зелёного ценника |
| `data-log-price-name` | `Green_Label,#9AE794` |
| Пустое состояние | `#js-Delivery__Order-green-state-empty` → «Зелёных ценников сейчас нет» |

> ⚠️ Класс заголовка `js-vv25-forgot-modal__title` **общий** с модалкой
> «Забытые товары». Всегда проверять текст: `"Зелёные ценники" in title`.
> Пустое состояние достоверно только после инициализации ленивой секции:
> блок `#js-Delivery__Order-green-state-empty` без класса `hidden`, а
> `#js-Delivery__Order-green-state-not-empty` при этом скрыт.

## Кнопка «Показать все» и три состояния секции

В корзине — кнопка `#js-Delivery__Order-green-show-all` рядом с блоком
«Зелёные ценники» (внутри неё текст `Показать все`). Пока секция не
загружена, у кнопки класс `_hidden` и `opacity: 0`, а карточки — скелетоны
`_lazyView`. В модалке — `.ProductCardFTTotal__Bottom .VV_Button`.

Секция ленивая, и её загрузчик (`initLazyGreenLabelsSlider`) по результату
AJAX-запроса `/ajax/index_page_lazy_load.php` решает:

1. `res.success != 'Y'` или пустой HTML → показывается
   `#js-Delivery__Order-green-state-empty` (ценников нет);
2. товаров **больше 4** → у `#js-Delivery__Order-green-show-all` снимается
   класс `_hidden`, нужна модалка;
3. товаров **4 или меньше** → кнопка «Показать все» **удаляется** из DOM,
   а товары уже лежат в слайдере `.js-order-form-green-labels`.

Бот вызывает загрузчик напрямую:

```python
page.evaluate(
    "initLazyGreenLabelsSlider(jQuery("
    "'.js-section-block-lazy[data-code=\"cart_green_labels\"]'))"
)
```

Функции нужен jQuery-объект, а не DOM-элемент. Если функции на сайте нет,
остаётся резервный путь — прокрутка колесом мыши.

> ⚠️ Прокрутка может заблокировать вызов на десятки секунд (рендерер занят
> инициализацией). Поэтому состояние проверяется до и после каждого шага,
> включая случай, когда дедлайн уже истёк во время прокрутки.

## Порядок открытия модалки

```python
page.goto("https://vkusvill.ru/cart/", wait_until="networkidle")
close_popups(page)          # cookie + онбординг + купон
ensure_address(page)        # _no_delivery / _no_address → ошибка
# Секция ленивая: вызываем штатный загрузчик (или резервно прокручиваем)
page.evaluate(
    "initLazyGreenLabelsSlider(jQuery("
    "'.js-section-block-lazy[data-code=\"cart_green_labels\"]'))"
)
# Состояния: empty | slider | modal (show-all без _hidden)
page.wait_for_selector(
    "#js-Delivery__Order-green-show-all:not(._hidden)", timeout=20_000
)
# Кнопка может быть с opacity: 0 — жмём через DOM, не дожидаясь анимации
page.evaluate(
    "document.querySelector('#js-Delivery__Order-green-show-all').click()"
)
page.wait_for_selector(".VV_StandartModal__Inner", state="visible", timeout=20_000)
title = (
    page.locator(".VV_StandartModal__Inner:visible .VV_StandartModal__Title")
    .first.inner_text()
)
assert "Зелёные ценники" in title
page.wait_for_selector(
    "#js-modal-cart-prods-items .js-modal-cart-prods__item", timeout=20_000
)
```

> ⚠️ После снятия `_hidden` кнопка может остаться с `opacity: 0`: CSS-переход
> не отрисовывается, если окно Chrome свёрнуто или кадры не рисуются. Обычный
> Playwright `click()` в этом случае зависает на «waiting for element to be
> visible, enabled and stable». Бот нажимает кнопку через DOM
> (`button.click()`), и штатный обработчик `js-prods-modal` открывает модалку.

## Пример карточки (сокращённо)

```html
<div class="ProductCard js-product-v-tizer" data-id="79018">
  <a class="ProductCard__link" title='Конфеты "Трюфель...", 200 г'
     href="/goods/konfety-tryufel-iz-belogo-shokolada-79018/">
    <span class="js-product-v-tizer__title-text">Конфеты "Трюфель..."</span>,
    <span class="js-product-v-tizer__title-weight">200 г</span>
  </a>
  <span class="js-datalayer-catalog-list-price hidden">175</span>
  <span class="js-datalayer-catalog-list-price-old hidden">292</span>
  <span class="Price Price--gray Price--label">175 ₽/шт</span>
  <button class="CartButton__content--add js-delivery__basket--add"
          data-is-green="Y" data-price-type="5" data-step="1" data-max="2">
    В корзину
  </button>
</div>
```

Полный пример из 4 карточек (включая весовые товары) — в
`tests/fixtures/modal_green_prices.html`.

## Что и как парсится

- `price` / `old_price` берутся из `data-layer`-спанов; пробелы удаляются:
  `"1 131" → "1131"`. Если спана цены нет, используется `.Price`.
- `unit` определяется по тексту `.Price`: `/шт` или `/кг`.
- `rating` — текст `.ProductCard__ratingText` (например, `4.8`).
- `name` — атрибут `title` ссылки; fallback — текст ссылки.
- `url` — относительный `href`, преобразованный в абсолютный через
  `urljoin("https://vkusvill.ru/", href)`.
- `max_qty` — `data-max` у кнопки с `data-is-green="Y"` (fallback —
  у кнопки добавления).
- Карточки без маркера `data-is-green="Y"` или без цены пропускаются;
  дубликаты `data-id` отбрасываются.

## Чек-лист при смене вёрстки

- [ ] Проверить `.VV_StandartModal__Inner` (модалка открылась?).
- [ ] Проверить `#js-modal-cart-prods-items` (список есть?).
- [ ] Проверить `.ProductCard[data-id]` (карточки парсятся?).
- [ ] Проверить `.js-datalayer-catalog-list-price` (цена — число?).
- [ ] Проверить `data-is-green="Y"` (фильтр зелёных работает?).
- [ ] Проверить `a.ProductCard__link[title]` (имя полное?).
- [ ] Проверить закрытие онбординга и купона корзины.
- [ ] Обновить этот документ и `src/parser.py`.
- [ ] Прогнать `pytest`.
