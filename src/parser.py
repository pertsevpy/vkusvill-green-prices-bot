"""Парсер модального окна «Зелёные ценники» на vkusvill.ru."""

from __future__ import annotations

import logging
import re
import shutil
import subprocess
import time
from contextlib import contextmanager
from html import unescape
from pathlib import Path
from typing import Iterator
from urllib.parse import urljoin

from playwright.sync_api import (
    BrowserContext,
    Locator,
    Page,
    TimeoutError as PlaywrightTimeoutError,
    sync_playwright,
)

from src import config

try:
    from playwright_stealth import Stealth
except ImportError:  # playwright-stealth не установлен — продолжаем без него
    Stealth = None

logger = logging.getLogger(__name__)

BASE_URL = "https://vkusvill.ru"
CART_URL = f"{BASE_URL}/cart/"

_CHROME_BINARIES = (
    "google-chrome",
    "google-chrome-stable",
    "chromium",
    "chromium-browser",
    "chrome",
)
_DEFAULT_CHROME_VERSION = "131.0.0.0"


def _find_chrome_binary() -> str | None:
    for name in _CHROME_BINARIES:
        path = shutil.which(name)
        if path:
            return path
    return None


def _chrome_version(binary: str) -> str | None:
    try:
        output = subprocess.run(
            [binary, "--version"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    match = re.search(r"\d+\.\d+\.\d+\.\d+", output)
    return match.group(0) if match else None


def _resolve_user_agent() -> str:
    """Взять версию системного Chrome и собрать из неё User-Agent."""
    binary = _find_chrome_binary()
    version = _chrome_version(binary) if binary else None
    if not version:
        version = _DEFAULT_CHROME_VERSION
    major = version.split(".")[0]
    return (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        f"(KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36"
    )


USER_AGENT = _resolve_user_agent()
DEFAULT_TIMEOUT_MS = 20_000
GREEN_WAIT_TIMEOUT_MS = 60_000
MODAL_CONTAINER = "#js-modal-cart-prods-items"
GREEN_TITLE = "Зелёные ценники"
GREEN_SHOW_ALL = "#js-Delivery__Order-green-show-all"
GREEN_EMPTY = "#js-Delivery__Order-green-state-empty"
GREEN_NOT_EMPTY = "#js-Delivery__Order-green-state-not-empty"
GREEN_CARDS = ".js-order-form-green-labels .ProductCard[data-id]"
GREEN_LAZY = ".js-section-block-lazy[data-code=\"cart_green_labels\"]"

POPUP_SELECTORS = (
    ".js-cookie-warning-close",
    ".VV25_OnboardingModal__Fader",
    "button.js-vv25-onboarding-closer",
    "#js-cart-yellow-promocode .VV_ModalCloser",
)

ADDRESS_BUTTON = "button.HeaderATDToggler__Link"
ADDRESS_INPUT = "#js-my-addresses-address"
ADDRESS_SUGGEST = "li.js-suggest"
PRIVATE_HOUSE_TEXT = "Частный дом"

_last_address: str = ""


class AddressNotSelectedError(RuntimeError):
    """Адрес доставки не выбран или сохранённая сессия устарела."""


class BrowserConnectionError(RuntimeError):
    """Не удалось подключиться к браузеру по CDP."""


def parse_price(value: object) -> float:
    """Преобразовать цену из строки/числа в float; нечисловое значение → 0.0."""
    if value is None:
        return 0.0

    text = re.sub(r"\s+", "", str(value)).replace(",", ".")
    match = re.search(r"\d+(?:\.\d+)?", text)
    return float(match.group()) if match else 0.0


def _normalize_price_text(raw: str) -> str:
    """Оставить от текста ценника число без пробелов: «1 131» → «1131»."""
    cleaned = re.sub(r"\s+", "", raw or "")
    match = re.search(r"\d+(?:[.,]\d+)?", cleaned)
    return match.group(0) if match else ""


@contextmanager
def browser_context(
    *,
    headless: bool | None = None,
    storage_state: Path | str | None = None,
    cdp_url: str | None = None,
) -> Iterator[tuple[BrowserContext, Page]]:
    """Вернуть (context, page): свой Chromium или подключение к Chrome по CDP."""
    if headless is None:
        headless = config.HEADLESS
    if cdp_url is None:
        cdp_url = config.CDP_URL

    with sync_playwright() as playwright:
        if cdp_url:
            try:
                browser = playwright.chromium.connect_over_cdp(cdp_url)
            except Exception as exc:
                raise BrowserConnectionError(
                    f"Не удалось подключиться к Chrome по CDP_URL={cdp_url!r}. "
                    "Проверьте, что Chrome запущен с --remote-debugging-port."
                ) from exc
            if browser.contexts:
                context = browser.contexts[0]
            else:
                context = browser.new_context(locale="ru-RU")
            page = context.new_page()
            page.set_default_timeout(DEFAULT_TIMEOUT_MS)
            page.bring_to_front()
            try:
                yield context, page
            finally:
                try:
                    page.close()
                except Exception:
                    logger.debug("Не удалось закрыть вкладку CDP", exc_info=True)
            # Внешний Chrome не закрываем: им может пользоваться человек.
            return

        launch_kwargs: dict = {"headless": headless}
        context_kwargs: dict = {
            "storage_state": str(storage_state) if storage_state else None,
            "locale": "ru-RU",
            "user_agent": USER_AGENT,
        }
        if config.STEALTH:
            launch_kwargs["args"] = ["--disable-blink-features=AutomationControlled"]
            context_kwargs.update(
                timezone_id="Europe/Moscow",
                viewport={"width": 1920, "height": 1080},
                extra_http_headers={
                    "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
                    "Referer": "https://vkusvill.ru/",
                },
            )
        else:
            context_kwargs["viewport"] = {"width": 1440, "height": 900}

        browser = playwright.chromium.launch(**launch_kwargs)
        try:
            context = browser.new_context(**context_kwargs)
            if config.STEALTH and Stealth is not None:
                Stealth(
                    navigator_languages_override=("ru-RU", "ru", "en-US", "en"),
                    navigator_platform_override="Linux x86_64",
                    navigator_user_agent_override=USER_AGENT,
                ).apply_stealth_sync(context)
            page = context.new_page()
            page.set_default_timeout(DEFAULT_TIMEOUT_MS)
            yield context, page
        finally:
            browser.close()


def _goto(page: Page, url: str) -> None:
    last_abort: Exception | None = None
    for _ in range(3):
        try:
            page.goto(url, wait_until="networkidle", timeout=DEFAULT_TIMEOUT_MS)
            return
        except PlaywrightTimeoutError:
            # Долгие фоновые запросы сайта не должны ронять проверку:
            # нужные элементы дальше ожидаются явно.
            logger.warning("Страница %s долго не достигает networkidle, продолжаем", url)
            return
        except Exception as exc:
            if "ERR_ABORTED" not in str(exc):
                raise
            last_abort = exc
            logger.debug("Навигация %s прервана, повторяю", url)
            page.wait_for_timeout(1500)
    if last_abort is not None:
        raise last_abort


def _text_content(locator: Locator) -> str:
    if locator.count() == 0:
        return ""
    return (locator.first.text_content() or "").strip()


def _click_first_visible(page: Page, selector: str) -> None:
    locator = page.locator(selector)
    for _ in range(3):
        if locator.count() == 0:
            return
        button = locator.first
        if not button.is_visible():
            return
        try:
            button.click(timeout=3000)
        except PlaywrightTimeoutError:
            logger.debug("Не удалось нажать на элемент %s", selector)
            return
        logger.debug("Закрыт попап: %s", selector)
        page.wait_for_timeout(150)


def close_popups(page: Page) -> None:
    """Закрыть cookie-баннер, онбординг и купон корзины, если они видны."""
    for selector in POPUP_SELECTORS:
        _click_first_visible(page, selector)


def _green_section_state(page: Page) -> dict:
    """Снимок состояния ленивой секции «Зелёные ценники» на странице корзины."""
    return page.evaluate(
        """() => {
            const q = (s) => document.querySelector(s);
            const empty = q('#js-Delivery__Order-green-state-empty');
            const notEmpty = q('#js-Delivery__Order-green-state-not-empty');
            const showAll = q('#js-Delivery__Order-green-show-all');
            return {
                empty: !!empty && !empty.classList.contains('hidden'),
                notEmpty: !!notEmpty && !notEmpty.classList.contains('hidden'),
                showAll: !!showAll && !showAll.classList.contains('_hidden'),
                showAllExists: !!showAll,
                cards: document.querySelectorAll(
                    '.js-order-form-green-labels .ProductCard[data-id]'
                ).length,
            };
        }"""
    )


def _trigger_green_lazy_load(page: Page) -> bool:
    """Запустить штатный загрузчик секции «Зелёные ценники» без прокрутки.

    Сайт грузит эту секцию функцией initLazyGreenLabelsSlider, которой нужен
    jQuery-объект ленивого блока. Вызываем её напрямую; если функции нет,
    возвращаем False — тогда caller прокрутит страницу как раньше.
    """
    try:
        return bool(
            page.evaluate(
                """(lazySelector) => {
                    const jq = window.jQuery;
                    if (!jq) return false;
                    const el = jq(lazySelector);
                    if (!el.length) return false;
                    if (typeof window.initLazyGreenLabelsSlider !== 'function') return false;
                    window.initLazyGreenLabelsSlider(el);
                    return true;
                }""",
                GREEN_LAZY,
            )
        )
    except Exception:
        logger.debug(
            "Не удалось напрямую запустить загрузчик зелёной секции", exc_info=True
        )
        return False


def _wait_for_green_section(page: Page) -> str:
    """Дождаться, пока сайт определит состояние зелёных ценников.

    Возвращает:
      "empty"  — зелёных ценников сейчас нет;
      "modal"  — активна кнопка «Показать все», нужна модалка;
      "slider" — товаров мало (<=4), кнопки нет, всё уже в слайдере.
    """
    deadline = time.monotonic() + GREEN_WAIT_TIMEOUT_MS / 1000
    triggered = False
    while True:
        # Купон или онбординг могут появиться не сразу и перехватить событие.
        close_popups(page)
        state = _green_section_state(page)

        if state["empty"] and not state["notEmpty"]:
            return "empty"
        if state["showAll"]:
            return "modal"
        if state["notEmpty"] and not state["showAllExists"] and state["cards"] > 0:
            return "slider"

        if time.monotonic() >= deadline:
            break

        if not triggered:
            triggered = _trigger_green_lazy_load(page)
        if not triggered:
            page.mouse.move(600, 400)
            page.mouse.wheel(0, 400)
        page.wait_for_timeout(1000)

    raise RuntimeError(
        "Не удалось определить состояние зелёных ценников в корзине. "
        "Проверьте, что корзина не пуста и селекторы актуальны."
    )


def address_is_selected(page: Page) -> bool:
    """Выбран ли адрес доставки (по классу кнопки в шапке)."""
    button = page.locator(ADDRESS_BUTTON).first
    if button.count() == 0:
        return True  # не можем определить — не блокируем дальнейшую работу
    classes = button.get_attribute("class") or ""
    return "_no_delivery" not in classes and "_no_address" not in classes


def _open_address_form(page: Page) -> None:
    button = page.locator(ADDRESS_BUTTON).first
    if button.count() == 0:
        raise AddressNotSelectedError("Кнопка выбора адреса не найдена")
    button.click()

    field = page.locator(ADDRESS_INPUT)
    try:
        field.wait_for(state="visible", timeout=3000)
        return  # форма добавления адреса уже открыта
    except PlaywrightTimeoutError:
        pass

    add_button = page.get_by_text("Добавить новый адрес", exact=False).first
    try:
        add_button.wait_for(state="visible", timeout=DEFAULT_TIMEOUT_MS)
        add_button.click()
    except PlaywrightTimeoutError:
        raise AddressNotSelectedError(
            "Не удалось открыть форму добавления адреса"
        )


def _fill_address_and_pick_first_suggest(page: Page, address: str) -> None:
    field = page.locator(ADDRESS_INPUT)
    try:
        field.wait_for(state="visible", timeout=DEFAULT_TIMEOUT_MS)
    except PlaywrightTimeoutError as exc:
        raise AddressNotSelectedError(
            "Не найдено поле ввода адреса на странице"
        ) from exc

    field.fill(address)
    page.wait_for_timeout(1500)

    suggestion = page.locator(ADDRESS_SUGGEST).first
    try:
        suggestion.wait_for(state="visible", timeout=DEFAULT_TIMEOUT_MS)
        suggestion.click()
    except PlaywrightTimeoutError as exc:
        raise AddressNotSelectedError(
            f"Не удалось выбрать первое совпадение для адреса {address!r}"
        ) from exc


def _click_save_address_button(page: Page) -> None:
    deadline = time.monotonic() + DEFAULT_TIMEOUT_MS / 1000
    while time.monotonic() < deadline:
        buttons = page.locator("#js-my-addresses button:visible")
        for index in range(buttons.count()):
            button = buttons.nth(index)
            try:
                text = button.inner_text().strip()
            except PlaywrightTimeoutError:
                continue
            if text in ("Сохранить", "Выбрать"):
                button.click()
                return
        page.wait_for_timeout(500)
    raise AddressNotSelectedError(
        "Не найдена кнопка «Сохранить»/«Выбрать» в окне адреса"
    )


def _fill_flat_field(page: Page, label_text: str, value: str) -> None:
    if not value:
        return
    col = page.locator(".VV_RWayAdressesAddModal__Col").filter(
        has_text=label_text
    ).first
    if col.count() == 0:
        return
    field = col.locator("input").first
    if field.count() > 0 and field.is_visible():
        field.fill(value)


def _check_private_house(page: Page) -> None:
    toggler = page.locator(".VV_TogglerItem").filter(
        has_text=PRIVATE_HOUSE_TEXT
    ).first
    if toggler.count() == 0:
        return
    checkbox = toggler.locator("input[type='checkbox']")
    if checkbox.count() > 0 and checkbox.is_checked():
        return
    label = toggler.locator("label").first
    if label.count() > 0:
        label.click()


def _fill_address_details(page: Page) -> None:
    flat_fields = {
        "Кв/Офис": config.ADDRESS_FLAT,
        "Подъезд": config.ADDRESS_ENTRANCE,
        "Этаж": config.ADDRESS_FLOOR,
        "Домофон": config.ADDRESS_INTERCOM,
    }
    has_flat = any(bool(value) for value in flat_fields.values())

    toggler = page.locator(".VV_TogglerItem").filter(
        has_text=PRIVATE_HOUSE_TEXT
    ).first
    try:
        toggler.wait_for(state="visible", timeout=3000)
    except PlaywrightTimeoutError:
        # Дополнительные поля не запрашиваются.
        if has_flat:
            for label_text, value in flat_fields.items():
                _fill_flat_field(page, label_text, value)
        return

    if has_flat:
        for label_text, value in flat_fields.items():
            _fill_flat_field(page, label_text, value)
    else:
        _check_private_house(page)


def _choose_delivery_slot(page: Page) -> None:
    slot = page.get_by_text("Ближайшие 2 часа", exact=False).first
    try:
        slot.wait_for(state="visible", timeout=DEFAULT_TIMEOUT_MS)
        slot.click()
    except PlaywrightTimeoutError:
        logger.warning("Не найден слот «Ближайшие 2 часа» — пропускаем выбор слота")


def select_address(page: Page, address: str | None = None) -> None:
    """Подставить адрес из окружения и выбрать первое совпадение из подсказок."""
    if address is None:
        address = config.ADDRESS

    if address_is_selected(page):
        return

    logger.info("Адрес не выбран — подставляю %s", address)
    _open_address_form(page)
    _fill_address_and_pick_first_suggest(page, address)
    _fill_address_details(page)
    _click_save_address_button(page)
    _choose_delivery_slot(page)


def _current_address_text(page: Page) -> str:
    el = page.locator(".js-header-address-text").first
    if el.count() == 0:
        return ""
    return el.inner_text().strip()
 
 
def _update_last_address(page: Page) -> None:
    global _last_address
    address = _current_address_text(page)
    if address:
        _last_address = address
 
 
def get_last_address() -> str:
    """Вернуть последний выбранный адрес (для уведомления о старте)."""
    return _last_address
 
 
def ensure_address(page: Page) -> None:
    """Убедиться, что адрес доставки выбран; при необходимости выбрать из env."""
    if address_is_selected(page):
        _update_last_address(page)
        return
    select_address(page, config.ADDRESS)
    _update_last_address(page)


def cart_is_empty(page: Page) -> bool:
    """Пуста ли корзина (по индикатору в шапке)."""
    empty_marker = page.locator(
        "a.js-delivery__basketHeader.DeliveryBasket__stateEmpty"
    )
    return empty_marker.count() > 0


def add_first_piece_product(page: Page) -> bool:
    """Добавить первый штучный товар с главной, если корзина пуста.

    Возвращает True, если товар был добавлен.
    """
    if not cart_is_empty(page):
        return False

    logger.info("Корзина пуста — добавляем первый штучный товар")
    close_popups(page)
    ensure_address(page)

    cards = page.locator(
        '.ProductCard[data-id]:has(button.js-delivery__basket--add[data-step="1"])'
    )
    # Карточки на главной ленивые: без прокрутки остаются скелетонами
    # с классом _lazyView и без data-id / кнопки «В корзину».
    try:
        page.locator(".ProductCard").first.wait_for(
            state="attached", timeout=DEFAULT_TIMEOUT_MS
        )
        page.locator(".ProductCard").first.scroll_into_view_if_needed()
    except PlaywrightTimeoutError as exc:
        raise RuntimeError("На главной не найдены карточки товаров") from exc

    try:
        cards.first.wait_for(state="visible", timeout=DEFAULT_TIMEOUT_MS)
    except PlaywrightTimeoutError as exc:
        raise RuntimeError("Не найдено ни одного штучного товара на главной") from exc

    card = cards.first
    card.scroll_into_view_if_needed()
    card.locator('button.js-delivery__basket--add[data-step="1"]').first.click()

    try:
        page.wait_for_selector(
            "a.js-delivery__basketHeader:not(.DeliveryBasket__stateEmpty)",
            timeout=10_000,
        )
    except PlaywrightTimeoutError:
        logger.warning("Корзина не обновилась после добавления товара")
    return True


def open_green_modal(page: Page) -> str:
    """Перейти в корзину и определить состояние зелёных ценников.

    Возвращает "empty" (ценников нет), "slider" (товаров <= 4, всё уже
    в слайдере, кнопки «Показать все» нет) или "modal" (модалка открыта).
    """
    _goto(page, CART_URL)
    try:
        page.wait_for_load_state("domcontentloaded", timeout=DEFAULT_TIMEOUT_MS)
    except PlaywrightTimeoutError:
        pass
    close_popups(page)
    ensure_address(page)
    # Небольшое ожидание, чтобы корзина и ленивая секция успели дорисоваться.
    page.wait_for_timeout(1000)

    # Секция «Зелёные ценники» в корзине ленивая: карточки и кнопка
    # «Показать все» появляются только после её инициализации.
    status = _wait_for_green_section(page)
    if status == "empty":
        logger.info("Зелёных ценников сейчас нет")
        return "empty"
    if status == "slider":
        logger.info("Зелёных ценников <= 4 — читаем их из слайдера корзины")
        return "slider"

    # Кнопка может остаться с opacity: 0 из-за незавершённой CSS-анимации
    # (например, если окно Chrome свёрнуто и кадры не рисуются). Обычный
    # Playwright click ждёт стабильности элемента и зависает, поэтому жмём
    # через DOM — обработчик сайта при этом срабатывает штатно.
    clicked = page.evaluate(
        """(selector) => {
            const button = document.querySelector(selector);
            if (!button) return false;
            button.click();
            return true;
        }""",
        GREEN_SHOW_ALL,
    )
    if not clicked:
        raise RuntimeError("Кнопка «Показать все» исчезла до нажатия.")

    try:
        page.wait_for_selector(
            ".VV_StandartModal__Inner:visible",
            state="visible",
            timeout=DEFAULT_TIMEOUT_MS,
        )
        title = (
            page.locator(".VV_StandartModal__Inner:visible .VV_StandartModal__Title")
            .first.inner_text()
            .strip()
        )
    except PlaywrightTimeoutError as exc:
        raise RuntimeError("Модальное окно не открылось") from exc

    if GREEN_TITLE not in title:
        raise RuntimeError(f"Открылась не та модалка: {title!r}")

    try:
        page.wait_for_selector(
            f"{MODAL_CONTAINER} .js-modal-cart-prods__item",
            state="attached",
            timeout=DEFAULT_TIMEOUT_MS,
        )
    except PlaywrightTimeoutError as exc:
        raise RuntimeError("В модалке «Зелёные ценники» не появились товары") from exc

    logger.info("Модалка открыта: %s", title)
    return "modal"


def _green_marker(card: Locator) -> Locator | None:
    marker = card.locator('button[data-is-green="Y"]')
    if marker.count() == 0:
        marker = card.locator('[data-is-green="Y"]')
    if marker.count() == 0:
        return None
    return marker.first


def _extract_unit(card: Locator) -> str:
    text = _text_content(card.locator(".Price"))
    if not text:
        text = card.text_content() or ""
    compact = re.sub(r"\s+", "", text)
    match = re.search(r"/(шт|кг)", compact)
    return match.group(1) if match else ""


def _parse_card(card: Locator, *, require_green: bool = True) -> dict | None:
    item_id = (card.get_attribute("data-id") or "").strip()
    if not item_id:
        return None

    marker = _green_marker(card)
    if marker is None and require_green:
        return None

    price = _normalize_price_text(
        _text_content(card.locator(".js-datalayer-catalog-list-price"))
    )
    if not price:
        price = _normalize_price_text(_text_content(card.locator(".Price")))
    if not price:
        logger.debug("Пропускаем карточку %s без цены", item_id)
        return None

    link = card.locator("a.ProductCard__link").first
    name = ""
    url = ""
    if link.count() > 0:
        name = (link.get_attribute("title") or "").strip()
        href = link.get_attribute("href") or ""
        if href:
            url = urljoin(f"{BASE_URL}/", href)
        if not name:
            name = re.sub(r"\s+", " ", link.text_content() or "").strip()
    if name:
        # Сайт местами отдаёт в title двойные сущности вида &amp;nbsp;.
        name = re.sub(r"\s+", " ", unescape(name)).strip()
    if not name:
        name = f"Товар {item_id}"

    old_price = _normalize_price_text(
        _text_content(card.locator(".js-datalayer-catalog-list-price-old"))
    )

    max_qty = ""
    if marker is not None:
        max_qty = (marker.get_attribute("data-max") or "").strip()
    if not max_qty:
        add_button = card.locator("button.js-delivery__basket--add[data-max]").first
        if add_button.count() > 0:
            max_qty = (add_button.get_attribute("data-max") or "").strip()

    return {
        "id": item_id,
        "name": name,
        "url": url,
        "price": price,
        "old_price": old_price,
        "unit": _extract_unit(card),
        "is_green": True,
        "max_qty": max_qty,
    }


def parse_green_prices(page: Page) -> list[dict]:
    """Распарсить карточки из контейнера модалки (или всей страницы для fixture)."""
    container = page.locator(MODAL_CONTAINER)
    root = container if container.count() > 0 else page
    cards = root.locator(".ProductCard[data-id]")

    items: list[dict] = []
    seen_ids: set[str] = set()
    for index in range(cards.count()):
        item = _parse_card(cards.nth(index))
        if item is None or item["id"] in seen_ids:
            continue
        seen_ids.add(item["id"])
        items.append(item)

    logger.info("Найдено зелёных товаров: %d", len(items))
    return items


def parse_green_slider(page: Page) -> list[dict]:
    """Распарсить карточки зелёных ценников прямо из слайдера корзины.

    Так бывает, когда сайт показывает <= 4 товаров и удаляет кнопку
    «Показать все»: модалка не нужна, товары уже на странице.
    """
    cards = page.locator(GREEN_CARDS)
    items: list[dict] = []
    seen_ids: set[str] = set()
    for index in range(cards.count()):
        item = _parse_card(cards.nth(index), require_green=False)
        if item is None or item["id"] in seen_ids:
            continue
        seen_ids.add(item["id"])
        items.append(item)

    logger.info("Найдено зелёных товаров в слайдере: %d", len(items))
    return items


def fetch_green_prices() -> list[dict]:
    """Полный цикл: сессия → адрес → корзина → модалка → список товаров."""
    if not config.CDP_URL and not config.STATE_FILE.exists():
        raise FileNotFoundError(
            f"Файл сессии не найден: {config.STATE_FILE}. "
            "Запустите python scripts/init_state.py"
        )

    storage_state = None if config.CDP_URL else config.STATE_FILE
    with browser_context(storage_state=storage_state) as (_context, page):
        _goto(page, f"{BASE_URL}/")
        close_popups(page)
        ensure_address(page)

        if cart_is_empty(page):
            add_first_piece_product(page)

        status = open_green_modal(page)
        if status == "empty":
            return []
        if status == "slider":
            return parse_green_slider(page)
        return parse_green_prices(page)
