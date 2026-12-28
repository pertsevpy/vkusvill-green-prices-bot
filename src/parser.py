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
    Error as PlaywrightError,
    Locator,
    Page,
    Response,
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
PRODUCT_RATING = ".ProductCard__ratingText"

POPUP_SELECTORS = (
    ".js-cookie-warning-close",
    ".VV25_OnboardingModal__Fader",
    "button.js-vv25-onboarding-closer",
    "#js-cart-yellow-promocode .VV_ModalCloser",
)

ADDRESS_BUTTON = "button.HeaderATDToggler__Link"
ADDRESS_INPUT = "#js-my-addresses-address"
ADDRESS_SUGGEST = "li.js-suggest"
ADDRESS_MODAL = "#js-my-addresses"
ADDRESS_SAVED_ITEM = (
    "#js-my-addresses-addresses-list .js-saved-addr-item"
)
ADDRESS_ADD_NEW = ".js-my-addresses-add-new-button"
PRIVATE_HOUSE_TEXT = "Частный дом"

_last_address: str = ""

_ADDRESS_WORD_EQUIVALENTS = {
    "ул": "улица",
    "пл": "площадь",
    "пр": "проспект",
    "просп": "проспект",
    "пер": "переулок",
    "бульв": "бульвар",
    "наб": "набережная",
    "шос": "шоссе",
    "г": "",
    "гор": "",
    "д": "",
    "к": "",
    "кв": "",
    "корп": "",
    "стр": "",
    "оф": "",
}
_ADDRESS_SKIP_WORDS = frozenset(
    {
        "город",
        "дом",
        "квартира",
        "корпус",
        "строение",
        "офис",
        "помещение",
        "россия",
    }
)
_ADDRESS_NUMBER_RE = re.compile(r"\d+[a-zа-я]?", re.IGNORECASE)


class AddressNotSelectedError(RuntimeError):
    """Адрес доставки не выбран или сохранённая сессия устарела."""


class BrowserConnectionError(RuntimeError):
    """Не удалось подключиться к браузеру по CDP."""


class SiteHttpError(RuntimeError):
    """Сайт вернул HTTP-ошибку (QRATOR/403, 429, 5xx)."""

    def __init__(self, status: int, url: str, hint: str = "") -> None:
        self.status = status
        self.url = url
        message = f"Сайт вернул HTTP {status} для {url}"
        if hint:
            message += f": {hint}"
        super().__init__(message)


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


def _normalize_rating(raw: str) -> str:
    """Оставить от текста рейтинга число: «4,8» → «4.8»."""
    match = re.search(r"\d+(?:[.,]\d+)?", raw or "")
    return match.group(0).replace(",", ".") if match else ""


@contextmanager
def browser_context(
    *,
    headless: bool | None = None,
    storage_state: Path | str | None = None,
    cdp_url: str | None = None,
) -> Iterator[tuple[BrowserContext, Page]]:
    """Вернуть (context, page): свой Chromium или подключение к Chrome по CDP.

    В Playwright-режиме headless запускается полный Chromium, а не headless
    shell: последний сайт обрабатывает иначе и не проходит выбор адреса.
    """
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
        if headless:
            launch_kwargs["channel"] = "chromium"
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
            try:
                browser.close()
            except PlaywrightError:
                logger.debug("Не удалось закрыть браузер", exc_info=True)


def _save_storage_state(
    context: BrowserContext, path: Path | str | None = None
) -> None:
    """Атомарно сохранить обновлённый storage_state после успешной проверки."""
    target = Path(path) if path is not None else config.STATE_FILE
    tmp = target.with_name(target.name + ".tmp")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        context.storage_state(path=str(tmp))
        tmp.chmod(0o600)
        tmp.replace(target)
    except Exception:
        tmp.unlink(missing_ok=True)
        logger.warning(
            "Не удалось сохранить обновлённую сессию %s", target, exc_info=True
        )


def _http_error_status(page: Page, response: Response | None) -> int | None:
    """Определить HTTP-ошибку по ответу или странице (QRATOR отдаёт 401/403)."""
    title = page.title().strip()
    match = re.match(r"HTTP\s+(\d{3})\b", title)
    if match:
        return int(match.group(1))

    status = response.status if response is not None else None
    if status is None:
        body = page.evaluate("document.body ? document.body.innerText : ''")
        if "Доступ к сайту" in body or "403 Error" in body:
            return 403
        return None
    if status == 401:
        # Сайт иногда отдаёт 401 на промежуточный запрос, но сама страница
        # при этом рабочая. Ошибкой считаем только явную страницу блокировки.
        body = page.evaluate("document.body ? document.body.innerText : ''")
        if (
            "Доступ к сайту" in body
            or "403 Error" in body
            or not (title or body.strip())
        ):
            return status
        return None
    if status >= 400:
        return status
    return None


def _raise_for_http_error(
    page: Page, response: Response | None, url: str
) -> None:
    status = _http_error_status(page, response)
    if status is None:
        return
    if status in (401, 403):
        hint = (
            "QRATOR/блокировка или протухшая сессия; обновите state.json "
            "из CDP Chrome или используйте CDP-режим"
        )
    elif status == 429:
        hint = "слишком много запросов; увеличьте INTERVAL_SEC"
    elif status >= 500:
        hint = "сайт временно недоступен; повторите позже"
    else:
        hint = "проверьте доступность сайта"
    raise SiteHttpError(status, url, hint)


def _wait_for_page_content(page: Page, timeout_ms: int = 2_000) -> None:
    """QRATOR иногда заполняет страницу 403 через несколько сотен мс."""
    deadline = time.monotonic() + timeout_ms / 1000
    while time.monotonic() < deadline:
        if page.title().strip():
            return
        if page.evaluate(
            "document.body ? document.body.innerText : ''"
        ).strip():
            return
        page.wait_for_timeout(100)


def _goto(page: Page, url: str) -> None:
    last_abort: Exception | None = None
    for _ in range(3):
        try:
            response = page.goto(
                url, wait_until="networkidle", timeout=DEFAULT_TIMEOUT_MS
            )
        except PlaywrightTimeoutError:
            # Долгие фоновые запросы сайта не должны ронять проверку:
            # нужные элементы дальше ожидаются явно.
            logger.warning("Страница %s долго не достигает networkidle, продолжаем", url)
            _wait_for_page_content(page)
            _raise_for_http_error(page, None, url)
            return
        except Exception as exc:
            if "ERR_ABORTED" not in str(exc):
                raise
            last_abort = exc
            logger.debug("Навигация %s прервана, повторяю", url)
            page.wait_for_timeout(1500)
        else:
            if response is None or response.status == 401:
                _wait_for_page_content(page)
            _raise_for_http_error(page, response, url)
            return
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


def _js_click(locator: Locator) -> bool:
    """Нажать элемент через DOM, не дожидаясь анимаций и стабильности.

    Обычный Playwright click может зависнуть, если окно браузера свёрнуто
    и кадры не рисуются; такие клики делаем напрямую через DOM.
    """
    try:
        locator.evaluate("element => element.click()")
        return True
    except Exception:
        logger.debug("DOM-клик по элементу не удался", exc_info=True)
        return False


def _is_navigation_error(exc: Exception) -> bool:
    """Похожа ли ошибка Playwright на разрушение контекста при навигации."""
    message = str(exc).lower()
    return (
        "execution context was destroyed" in message
        or "cannot find context" in message
        or "frame was detached" in message
    )


def _wait_after_possible_navigation(page: Page) -> None:
    """Дождаться DOM, если действие запустило навигацию."""
    try:
        page.wait_for_load_state(
            "domcontentloaded", timeout=DEFAULT_TIMEOUT_MS
        )
    except PlaywrightTimeoutError:
        pass


def _wait_visible_js(page: Page, selector: str, timeout_ms: int) -> bool:
    """Ждать появления видимого элемента через DOM, без wait_for Playwright."""
    deadline = time.monotonic() + timeout_ms / 1000
    while time.monotonic() < deadline:
        try:
            if page.evaluate(
                """(selector) => {
                    const element = document.querySelector(selector);
                    return !!element && !!(
                        element.offsetWidth ||
                        element.offsetHeight ||
                        element.getClientRects().length
                    );
                }""",
                selector,
            ):
                return True
        except PlaywrightError as exc:
            if not _is_navigation_error(exc):
                raise
            logger.debug(
                "Навигация во время ожидания %s — жду загрузку", selector
            )
            _wait_after_possible_navigation(page)
            continue
        page.wait_for_timeout(200)
    return False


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


def _address_parts(address: str) -> tuple[str, frozenset[str]]:
    """Разобрать адрес на номер дома и значимые слова для сравнения."""
    raw = (address or "").lower().replace("ё", "е")
    raw = (
        raw.replace("пр-т", "проспект")
        .replace("пр-д", "проезд")
        .replace("б-р", "бульвар")
    )
    tokens = re.findall(r"[a-zа-я0-9]+", raw)
    mapped: list[str] = []
    for token in tokens:
        token = _ADDRESS_WORD_EQUIVALENTS.get(token, token)
        if token:
            mapped.append(token)

    numbers = [token for token in mapped if _ADDRESS_NUMBER_RE.fullmatch(token)]
    words = frozenset(
        token
        for token in mapped
        if len(token) > 1
        and not _ADDRESS_NUMBER_RE.fullmatch(token)
        and token not in _ADDRESS_SKIP_WORDS
    )
    return (numbers[-1] if numbers else "", words)


def _is_specific_address(address: str) -> bool:
    """Похож ли ADDRESS на конкретный адрес, а не только на город."""
    return bool(re.search(r"\d", address or "")) or "," in (address or "")


def _addresses_match(first: str, second: str) -> bool:
    """Сравнить адреса устойчиво к сокращениям и инициалам."""
    first_number, first_words = _address_parts(first)
    second_number, second_words = _address_parts(second)

    if first_number and second_number and first_number != second_number:
        return False
    if not first_words or not second_words:
        return False
    return first_words <= second_words or second_words <= first_words


def _open_address_modal(page: Page) -> None:
    """Открыть окно «Мои адреса» (без перехода к добавлению нового)."""
    for attempt in range(2):
        try:
            if page.evaluate(
                """(selector) => {
                    const element = document.querySelector(selector);
                    return !!element && !!(element.offsetWidth || element.offsetHeight);
                }""",
                ADDRESS_MODAL,
            ):
                return
            break
        except PlaywrightError as exc:
            if not _is_navigation_error(exc) or attempt == 1:
                raise
            _wait_after_possible_navigation(page)

    button = page.locator(ADDRESS_BUTTON).first
    if button.count() == 0:
        raise AddressNotSelectedError("Кнопка выбора адреса не найдена")
    if not _js_click(button):
        raise AddressNotSelectedError("Не удалось нажать кнопку выбора адреса")

    _wait_after_possible_navigation(page)
    if not _wait_visible_js(page, ADDRESS_MODAL, DEFAULT_TIMEOUT_MS):
        raise AddressNotSelectedError("Не удалось открыть окно выбора адреса")


def _open_address_form(page: Page) -> None:
    """Открыть форму добавления нового адреса."""
    _open_address_modal(page)

    field = page.locator(ADDRESS_INPUT)
    if field.count() > 0 and field.first.is_visible():
        return

    add_button = page.locator(ADDRESS_ADD_NEW).first
    if add_button.count() == 0:
        add_button = page.get_by_text("Добавить новый адрес", exact=False).first
    if add_button.count() == 0:
        raise AddressNotSelectedError("Не найдена кнопка «Добавить новый адрес»")

    _js_click(add_button)
    _wait_after_possible_navigation(page)
    if not _wait_visible_js(page, ADDRESS_INPUT, DEFAULT_TIMEOUT_MS):
        raise AddressNotSelectedError(
            "Не удалось открыть форму добавления адреса"
        )


def _fill_address_and_pick_first_suggest(page: Page, address: str) -> None:
    field = page.locator(ADDRESS_INPUT)
    if not _wait_visible_js(page, ADDRESS_INPUT, DEFAULT_TIMEOUT_MS):
        raise AddressNotSelectedError(
            "Не найдено поле ввода адреса на странице"
        )

    field.fill(address)
    page.wait_for_timeout(1500)

    suggestion = page.locator(ADDRESS_SUGGEST).first
    if not _wait_visible_js(page, ADDRESS_SUGGEST, DEFAULT_TIMEOUT_MS):
        raise AddressNotSelectedError(
            "Не удалось выбрать первое совпадение для адреса из ADDRESS"
        )
    if not _js_click(suggestion):
        raise AddressNotSelectedError(
            "Не удалось выбрать первое совпадение для адреса из ADDRESS"
        )
    _wait_after_possible_navigation(page)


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
                if _js_click(button):
                    _wait_after_possible_navigation(page)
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
        _js_click(label)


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
    deadline = time.monotonic() + 3
    toggler_visible = False
    while time.monotonic() < deadline:
        if toggler.count() > 0 and toggler.is_visible():
            toggler_visible = True
            break
        page.wait_for_timeout(200)
    if not toggler_visible:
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
    deadline = time.monotonic() + DEFAULT_TIMEOUT_MS / 1000
    while time.monotonic() < deadline:
        if slot.count() > 0 and slot.is_visible():
            break
        page.wait_for_timeout(200)
    else:
        logger.warning("Не найден слот «Ближайшие 2 часа» — пропускаем выбор слота")
        return
    slot.evaluate("element => (element.closest('label') || element).click()")
    _wait_after_possible_navigation(page)
    page.wait_for_timeout(300)


def _find_saved_address(page: Page, address: str) -> Locator | None:
    """Найти сохранённый адрес, совпадающий с адресом из ADDRESS."""
    if not _is_specific_address(address):
        return None
    items = page.locator(ADDRESS_SAVED_ITEM)
    for index in range(items.count()):
        item = items.nth(index)
        title_locator = item.locator(".VV_Radio__Title").first
        if title_locator.count() == 0:
            continue
        title = re.sub(
            r"\s+", " ", unescape(_text_content(title_locator))
        ).strip()
        if _addresses_match(title, address):
            return item
    return None


def _select_saved_address(
    page: Page, item: Locator, address: str
) -> None:
    """Выбрать подходящий сохранённый адрес и подтвердить его."""
    radio = item.locator("input[type='radio']").first
    if radio.count() > 0 and not radio.is_checked():
        label = item.locator("label").first
        if label.count() > 0:
            _js_click(label)
        else:
            _js_click(radio)

    deadline = time.monotonic() + DEFAULT_TIMEOUT_MS / 1000
    while time.monotonic() < deadline:
        try:
            clicked = page.evaluate(
                """() => {
                    const buttons = [
                        ...document.querySelectorAll(
                            '#js-my-addresses .VV23_RWayModal__Footer button'
                        )
                    ];
                    const button = buttons.find(
                        (item) =>
                            !item.closest('.VV23_RWayModal_Addresses__Form') &&
                            (item.innerText || '').trim() === 'Выбрать' &&
                            !item.classList.contains('_disabled') &&
                            (item.offsetWidth || item.offsetHeight)
                    );
                    if (!button) return false;
                    button.click();
                    return true;
                }"""
            )
        except PlaywrightError as exc:
            if not _is_navigation_error(exc):
                raise
            _wait_after_possible_navigation(page)
            continue
        if clicked:
            _wait_after_possible_navigation(page)
            break
        page.wait_for_timeout(200)
    else:
        raise AddressNotSelectedError(
            "Не найдена кнопка «Выбрать» в окне адреса"
        )

    _choose_delivery_slot(page)
    _wait_address_applied(page, address)


def _wait_address_applied(page: Page, address: str) -> None:
    """Дождаться, пока адрес в шапке станет равен адресу из ADDRESS."""
    deadline = time.monotonic() + DEFAULT_TIMEOUT_MS / 1000
    while time.monotonic() < deadline:
        try:
            current = _current_address_text(page)
            selected = address_is_selected(page)
        except PlaywrightError as exc:
            if not _is_navigation_error(exc):
                raise
            _wait_after_possible_navigation(page)
            continue
        if selected and _addresses_match(current, address):
            return
        page.wait_for_timeout(300)
    raise AddressNotSelectedError(
        "Адрес доставки не изменился на заданный в ADDRESS"
    )


def select_address(page: Page, address: str | None = None) -> None:
    """Сделать адрес из ADDRESS текущим адресом доставки."""
    if address is None:
        address = config.ADDRESS

    selected = address_is_selected(page)
    if logger.isEnabledFor(logging.DEBUG):
        logger.debug(
            "select_address: url=%s title=%r selected=%s",
            page.url,
            page.title(),
            selected,
        )
    if selected:
        current = _current_address_text(page)
        if _addresses_match(current, address) or not _is_specific_address(address):
            return
        logger.info("Адрес доставки не совпадает с ADDRESS — переключаю")
    else:
        logger.info("Адрес доставки не выбран — подставляю адрес из ADDRESS")

    _open_address_modal(page)
    saved = _find_saved_address(page, address)
    if saved is not None:
        _select_saved_address(page, saved, address)
        return

    _open_address_form(page)
    _fill_address_and_pick_first_suggest(page, address)
    _fill_address_details(page)
    _click_save_address_button(page)
    _choose_delivery_slot(page)
    _wait_address_applied(page, address)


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
    """Сделать текущим адрес из ADDRESS (или оставить уже выбранный)."""
    if page.locator(ADDRESS_BUTTON).count() == 0:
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
    rating = _normalize_rating(
        _text_content(card.locator(PRODUCT_RATING))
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
        "rating": rating,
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
    with browser_context(storage_state=storage_state) as (context, page):
        _goto(page, f"{BASE_URL}/")
        close_popups(page)
        ensure_address(page)

        if cart_is_empty(page):
            add_first_piece_product(page)

        status = open_green_modal(page)
        if not config.CDP_URL:
            _save_storage_state(context)
        if status == "empty":
            return []
        if status == "slider":
            items = parse_green_slider(page)
        else:
            items = parse_green_prices(page)
        if not items:
            raise RuntimeError(
                "Секция «Зелёные ценники» найдена, но товары не распарсены — "
                "проверьте селекторы"
            )
        return items
