"""Unit-тесты парсера, состояния, Telegram-форматирования и цикла бота."""

from __future__ import annotations

import json
from contextlib import contextmanager
from pathlib import Path

import pytest
import requests

from src import bot, config, parser, telegram
from src.parser import parse_green_prices, parse_green_slider, parse_price
from src.state import diff_items, load_last, save_last
from src.telegram import format_new_items, format_startup_message, format_updates

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"


# ---------------------------------------------------------------------------
# parse_price
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("175", 175.0),
        ("1 131", 1131.0),
        ("1\u2009131", 1131.0),
        ("175,50", 175.5),
        ("", 0.0),
        ("abc", 0.0),
        ("1 131,50 ₽/кг", 1131.5),
    ],
)
def test_parse_price(raw, expected):
    assert parse_price(raw) == expected


# ---------------------------------------------------------------------------
# diff_items
# ---------------------------------------------------------------------------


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


def test_diff_price_increase_ignored():
    prev = {"1": {"id": "1", "price": 100}}
    cur = [{"id": "1", "price": "120", "name": "A", "url": "u", "unit": "шт"}]
    new, drops = diff_items(cur, prev)
    assert new == [] and drops == []


def test_diff_same_price_ignored():
    prev = {"1": {"id": "1", "price": 100}}
    cur = [{"id": "1", "price": "100", "name": "A", "url": "u", "unit": "шт"}]
    new, drops = diff_items(cur, prev)
    assert new == [] and drops == []


def test_diff_min_drop_pct_threshold():
    prev = {"1": {"id": "1", "price": 100}}
    cur = [{"id": "1", "price": "95", "name": "A", "url": "u", "unit": "шт"}]
    new, drops = diff_items(cur, prev, min_drop_pct=10)
    assert new == [] and drops == []
    new, drops = diff_items(cur, prev, min_drop_pct=5)
    assert [x["id"] for x in drops] == ["1"]
    assert drops[0]["drop_pct"] == 5.0


def test_diff_accepts_legacy_list_snapshot():
    cur = [{"id": "1", "price": "90", "name": "A", "url": "u", "unit": "шт"}]
    new, drops = diff_items(cur, [{"id": "1", "price": 100}])
    assert new == []
    assert [x["id"] for x in drops] == ["1"]


# ---------------------------------------------------------------------------
# state.py
# ---------------------------------------------------------------------------


def test_save_and_load_snapshot(tmp_path):
    path = tmp_path / "last_items.json"
    save_last(
        [
            {
                "id": 1,
                "name": "Товар",
                "url": "https://vkusvill.ru/goods/1/",
                "price": "1 131",
                "old_price": "1 885",
                "unit": "кг",
                "rating": "4.8",
                "is_green": True,
                "max_qty": "3",
            }
        ],
        path,
    )

    data = json.loads(path.read_text(encoding="utf-8"))
    assert list(data) == ["1"]
    assert data["1"]["id"] == "1"
    assert data["1"]["price"] == 1131.0
    assert data["1"]["old_price"] == 1885.0
    assert data["1"]["rating"] == "4.8"
    assert not (tmp_path / "last_items.json.tmp").exists()
    assert load_last(path) == data


def test_load_missing_snapshot_returns_empty(tmp_path):
    assert load_last(tmp_path / "missing.json") == {}


def test_load_legacy_list_snapshot(tmp_path):
    path = tmp_path / "last_items.json"
    path.write_text(
        json.dumps([{"id": "1", "price": 100}, {"price": 50}]), encoding="utf-8"
    )
    assert load_last(path) == {"1": {"id": "1", "price": 100}}


def test_load_fixture_snapshot():
    data = load_last(FIXTURES_DIR / "last_items.json")
    assert set(data) == {"79018", "79019"}
    assert data["79018"]["price"] == 175


# ---------------------------------------------------------------------------
# telegram.py
# ---------------------------------------------------------------------------


def test_format_link_in_name():
    items = [
        {
            "id": "1",
            "name": 'Товар "А" & Б',
            "url": "https://vkusvill.ru/goods/1/",
            "price": "50",
            "old_price": "100",
            "unit": "шт",
        }
    ]
    msg = format_updates(items, [])
    assert '<a href="https://vkusvill.ru/goods/1/">' in msg
    assert "&quot;А&quot;" in msg
    assert "&amp;" in msg
    assert "🟢" in msg


def test_format_drop_block():
    drops = [
        {
            "id": "2",
            "name": "Товар B",
            "url": "https://vkusvill.ru/goods/2/",
            "price": "150",
            "unit": "шт",
            "price_changed_from": 200.0,
            "drop_pct": 25.0,
        }
    ]
    msg = format_updates([], drops)
    assert "🟡" in msg
    assert "🟢" not in msg
    assert "<s>200 ₽</s>" in msg
    assert "−25.0%" in msg


def test_format_includes_rating_in_new_and_drop_lines():
    new = [
        {
            "id": "731",
            "name": "Бананы",
            "url": "https://vkusvill.ru/goods/banany-731/",
            "price": "103",
            "old_price": "172",
            "unit": "кг",
            "rating": "4.8",
        }
    ]
    drops = [
        {
            "id": "731",
            "name": "Бананы",
            "url": "https://vkusvill.ru/goods/banany-731/",
            "price": "90",
            "unit": "кг",
            "rating": "4.8",
            "price_changed_from": 172.0,
            "drop_pct": 47.7,
        }
    ]

    new_msg = format_updates(new, [])
    drop_msg = format_updates([], drops)

    assert (
        '• <a href="https://vkusvill.ru/goods/banany-731/">Бананы</a> '
        "(★ 4.8) — 103 ₽/кг (было <s>172 ₽</s>)"
    ) in new_msg
    assert (
        '• <a href="https://vkusvill.ru/goods/banany-731/">Бананы</a> '
        "(★ 4.8) — 90 ₽/кг <s>172 ₽</s> (−47.7%)"
    ) in drop_msg


def test_format_omits_rating_when_absent():
    items = [
        {
            "id": "1",
            "name": "Товар",
            "url": "https://vkusvill.ru/goods/1/",
            "price": "50",
            "unit": "шт",
        }
    ]
    msg = format_updates(items, [])
    assert "(★" not in msg


def test_format_empty_updates_returns_empty_string():
    assert format_updates([], []) == ""
    assert format_new_items([]) == ""


def test_format_escapes_url():
    items = [
        {
            "id": "1",
            "name": "A",
            "url": "https://vkusvill.ru/goods/?a=1&b=2",
            "price": "50",
            "unit": "шт",
        }
    ]
    msg = format_updates(items, [])
    assert 'href="https://vkusvill.ru/goods/?a=1&amp;b=2"' in msg


def test_format_legacy_new_items():
    item = {
        "id": "1",
        "name": "A",
        "url": "https://vkusvill.ru/goods/1/",
        "price": "50",
        "unit": "шт",
    }
    assert format_new_items([item]) == format_updates([item], [])


def test_format_startup_message():
    msg = format_startup_message("Тестоград, улица Примерная, 1")
    assert "Бот запущен" in msg
    assert "Тестоград" in msg


def test_send_telegram_payload(monkeypatch):
    class DummyResponse:
        ok = True
        status_code = 200
        text = ""

        def json(self):
            return {"ok": True}

    calls = {}

    def fake_post(url, json, timeout):
        calls["url"] = url
        calls["json"] = json
        calls["timeout"] = timeout
        return DummyResponse()

    monkeypatch.setattr(config, "TG_TOKEN", "token")
    monkeypatch.setattr(config, "TG_CHAT_ID", "42")
    monkeypatch.setattr(config, "DRY_RUN", False)
    monkeypatch.setattr(telegram.requests, "post", fake_post)

    assert telegram.send_telegram("<b>hi</b>") is True
    assert calls["url"] == "https://api.telegram.org/bottoken/sendMessage"
    assert calls["json"]["chat_id"] == "42"
    assert calls["json"]["parse_mode"] == "HTML"
    assert calls["json"]["disable_web_page_preview"] is True


def test_send_telegram_multiple_chat_ids(monkeypatch):
    class DummyResponse:
        ok = True
        status_code = 200
        text = ""

        def json(self):
            return {"ok": True}

    calls = []

    def fake_post(url, json, timeout):
        calls.append((json["chat_id"], json["parse_mode"]))
        return DummyResponse()

    monkeypatch.setattr(config, "TG_TOKEN", "token")
    monkeypatch.setattr(config, "TG_CHAT_ID", "42, 43")
    monkeypatch.setattr(config, "DRY_RUN", False)
    monkeypatch.setattr(telegram.requests, "post", fake_post)

    assert telegram.send_telegram("<b>hi</b>") is True
    assert [chat_id for chat_id, _ in calls] == ["42", "43"]
    assert all(parse_mode == "HTML" for _, parse_mode in calls)


def test_send_telegram_retries_after_network_error(monkeypatch, caplog):
    class DummyResponse:
        ok = True
        status_code = 200
        text = ""

        def json(self):
            return {"ok": True}

    calls = []

    def fake_post(url, json, timeout):
        calls.append(json["chat_id"])
        if len(calls) < 3:
            raise requests.exceptions.ConnectionError(
                "('Connection aborted.', ConnectionResetError(104, "
                "'Connection reset by peer'))"
            )
        return DummyResponse()

    monkeypatch.setattr(config, "TG_TOKEN", "token")
    monkeypatch.setattr(config, "TG_CHAT_ID", "42")
    monkeypatch.setattr(config, "DRY_RUN", False)
    monkeypatch.setattr(telegram.requests, "post", fake_post)
    monkeypatch.setattr(telegram.time, "sleep", lambda _delay: None)

    with caplog.at_level("WARNING"):
        assert telegram.send_telegram("<b>hi</b>") is True

    assert calls == ["42", "42", "42"]
    assert "повтор" in caplog.text
    assert "Traceback" not in caplog.text


def test_send_telegram_gives_up_after_network_retries(monkeypatch, caplog):
    calls = []

    def fake_post(url, json, timeout):
        calls.append(json["chat_id"])
        raise requests.exceptions.ConnectionError("Connection reset by peer")

    monkeypatch.setattr(config, "TG_TOKEN", "token")
    monkeypatch.setattr(config, "TG_CHAT_ID", "42")
    monkeypatch.setattr(config, "DRY_RUN", False)
    monkeypatch.setattr(telegram.requests, "post", fake_post)
    monkeypatch.setattr(telegram.time, "sleep", lambda _delay: None)

    with caplog.at_level("WARNING"):
        assert telegram.send_telegram("<b>hi</b>") is False

    assert len(calls) == telegram.TELEGRAM_MAX_ATTEMPTS
    assert "после" in caplog.text
    assert "Traceback" not in caplog.text


def test_send_telegram_continues_with_other_chat_after_failure(monkeypatch):
    class DummyResponse:
        ok = True
        status_code = 200
        text = ""

        def json(self):
            return {"ok": True}

    calls = []

    def fake_post(url, json, timeout):
        calls.append(json["chat_id"])
        if json["chat_id"] == "42":
            raise requests.exceptions.ConnectionError("Connection reset by peer")
        return DummyResponse()

    monkeypatch.setattr(config, "TG_TOKEN", "token")
    monkeypatch.setattr(config, "TG_CHAT_ID", "42, 43")
    monkeypatch.setattr(config, "DRY_RUN", False)
    monkeypatch.setattr(telegram.requests, "post", fake_post)
    monkeypatch.setattr(telegram.time, "sleep", lambda _delay: None)

    assert telegram.send_telegram("<b>hi</b>") is False
    assert calls.count("42") == telegram.TELEGRAM_MAX_ATTEMPTS
    assert calls.count("43") == 1


def test_tg_chat_ids_parses_comma_separated(monkeypatch):
    monkeypatch.setattr(config, "TG_CHAT_ID", " 42 , 43 ,, ")
    assert config.tg_chat_ids() == ["42", "43"]


def test_send_telegram_without_credentials_does_not_call_api(monkeypatch, caplog):
    def fail_post(*args, **kwargs):
        raise AssertionError("requests.post не должен вызываться без credentials")

    monkeypatch.setattr(config, "TG_TOKEN", "")
    monkeypatch.setattr(config, "TG_CHAT_ID", "")
    monkeypatch.setattr(config, "DRY_RUN", False)
    monkeypatch.setattr(telegram.requests, "post", fail_post)

    with caplog.at_level("INFO"):
        assert telegram.send_telegram("<b>hi</b>") is True
    assert "Отладка" in caplog.text
    assert "<b>hi</b>" in caplog.text


def test_send_telegram_dry_run_does_not_call_api(monkeypatch, caplog):
    def fail_post(*args, **kwargs):
        raise AssertionError("requests.post не должен вызываться в DRY_RUN")

    monkeypatch.setattr(config, "TG_TOKEN", "")
    monkeypatch.setattr(config, "TG_CHAT_ID", "")
    monkeypatch.setattr(config, "DRY_RUN", True)
    monkeypatch.setattr(telegram.requests, "post", fail_post)

    with caplog.at_level("INFO"):
        assert telegram.send_telegram("<b>demo</b>") is True
    assert "Отладка" in caplog.text
    assert "<b>demo</b>" in caplog.text


# ---------------------------------------------------------------------------
# Парсер на фикстуре HTML
# ---------------------------------------------------------------------------


def test_parse_modal_fixture(page):
    html = (FIXTURES_DIR / "modal_green_prices.html").read_text(encoding="utf-8")
    page.set_content(f"<html><body>{html}</body></html>")
    items = parse_green_prices(page)

    assert len(items) >= 3
    assert all(x["is_green"] for x in items)

    first = items[0]
    assert first["id"] == "79018"
    assert first["name"] == 'Конфеты "Трюфель из белого шоколада", 200 г'
    assert first["price"] == "175"
    assert first["old_price"] == "292"
    assert first["unit"] == "шт"
    assert first["max_qty"] == "2"
    assert first["rating"] == "4.8"
    assert first["url"] == (
        "https://vkusvill.ru/goods/konfety-tryufel-iz-belogo-shokolada-79018/"
    )

    by_id = {item["id"]: item for item in items}
    assert by_id["79020"]["unit"] == "кг"
    assert by_id["79019"]["rating"] == ""
    assert by_id["79021"]["price"] == "1131"
    assert by_id["79021"]["old_price"] == "1885"
    assert by_id["79021"]["unit"] == "кг"
    assert len({item["id"] for item in items}) == len(items)


def test_parse_modal_filters_non_green(page):
    page.set_content(
        """
        <html><body>
          <div id="js-modal-cart-prods-items">
            <div class="js-modal-cart-prods__item">
              <div class="ProductCard" data-id="1">
                <a class="ProductCard__link" title="Зелёный товар"
                   href="/goods/green-1/">Зелёный</a>
                <span class="js-datalayer-catalog-list-price">10</span>
                <span class="Price">10 ₽/шт</span>
                <button class="js-delivery__basket--add"
                        data-is-green="Y" data-max="1">В корзину</button>
              </div>
            </div>
            <div class="js-modal-cart-prods__item">
              <div class="ProductCard" data-id="2">
                <a class="ProductCard__link" title="Обычный товар"
                   href="/goods/regular-2/">Обычный</a>
                <span class="js-datalayer-catalog-list-price">20</span>
                <span class="Price">20 ₽/шт</span>
                <button class="js-delivery__basket--add" data-max="1">В корзину</button>
              </div>
            </div>
          </div>
        </body></html>
        """
    )
    items = parse_green_prices(page)
    assert [item["id"] for item in items] == ["1"]
    assert items[0]["url"] == "https://vkusvill.ru/goods/green-1/"


def test_parse_rating_normalizes_comma(page):
    page.set_content(
        """
        <html><body>
          <div id="js-modal-cart-prods-items">
            <div class="ProductCard" data-id="1">
              <a class="ProductCard__link" title="Товар" href="/goods/1/"></a>
              <span class="js-datalayer-catalog-list-price">10</span>
              <span class="Price">10 ₽/шт</span>
              <div class="ProductCard__ratingText">4,8</div>
              <button class="js-delivery__basket--add"
                      data-is-green="Y" data-max="1">В корзину</button>
            </div>
          </div>
        </body></html>
        """
    )
    items = parse_green_prices(page)
    assert items[0]["rating"] == "4.8"


def test_parse_unescapes_entities_in_name(page):
    page.set_content(
        """
        <html><body>
          <div id="js-modal-cart-prods-items">
            <div class="ProductCard" data-id="1">
              <a class="ProductCard__link" title="Лаваш &amp;nbsp; тандырный, 150&amp;nbsp;г"
                 href="/goods/lavash-1/">Лаваш</a>
              <span class="js-datalayer-catalog-list-price">46</span>
              <span class="js-datalayer-catalog-list-price-old">76</span>
              <span class="Price">46 ₽/шт</span>
              <button class="js-delivery__basket--add"
                      data-is-green="Y" data-max="2">В корзину</button>
            </div>
          </div>
        </body></html>
        """
    )
    items = parse_green_prices(page)
    assert items[0]["name"] == "Лаваш тандырный, 150 г"


def test_close_popups_closes_coupon_and_onboarding(page):
    page.set_content(
        """
        <html><body>
          <div class="VV25_OnboardingModal__Fader js-vv25-onboarding-closer"
               style="width: 100px; height: 100px; background: black"
               onclick="this.style.display='none'"></div>
          <div id="js-cart-yellow-promocode">
            <button class="VV_ModalCloser" type="button"
                    onclick="document.getElementById('js-cart-yellow-promocode').style.display='none'">
              Close
            </button>
          </div>
        </body></html>
        """
    )

    parser.close_popups(page)

    assert not page.locator(".VV25_OnboardingModal__Fader").is_visible()
    assert not page.locator("#js-cart-yellow-promocode").is_visible()


def test_address_is_selected(page):
    page.set_content(
        '<button class="HeaderATDToggler__Link _no_delivery">x</button>'
    )
    assert parser.address_is_selected(page) is False

    page.set_content('<button class="HeaderATDToggler__Link">x</button>')
    assert parser.address_is_selected(page) is True


def test_select_address_uses_env_and_first_suggest(page, monkeypatch):
    page.set_content(
        """
        <html><body>
          <button id="addr" class="HeaderATDToggler__Link _no_delivery">
            Выберите способ
          </button>
          <div id="js-my-addresses" style="display: none">
            <textarea id="js-my-addresses-address"></textarea>
            <ul id="sugg-list" style="display: none">
              <li class="js-suggest">Тестоград, улица Примерная, 1</li>
              <li class="js-suggest">Тестоград, улица Примерная, 2</li>
            </ul>
            <button id="choose" type="button">Выбрать</button>
          </div>
          <div id="slot" style="display: none">Ближайшие 2 часа</div>
          <script>
            document.querySelector("#addr").addEventListener("click", () => {
              document.querySelector("#js-my-addresses").style.display = "block";
            });
            document
              .querySelector("#js-my-addresses-address")
              .addEventListener("input", () => {
                document.querySelector("#sugg-list").style.display = "block";
              });
            document.querySelector("#choose").addEventListener("click", () => {
              document.querySelector("#addr").className = "HeaderATDToggler__Link";
              document.querySelector("#slot").style.display = "block";
            });
          </script>
        </body></html>
        """
    )
    monkeypatch.setattr(config, "ADDRESS", "Тестоград, улица Примерная, 1")

    parser.select_address(page)

    assert (
        page.locator("#js-my-addresses-address").input_value()
        == "Тестоград, улица Примерная, 1"
    )
    assert parser.address_is_selected(page) is True


def test_get_last_address_from_header(page):
    page.set_content(
        '<div class="js-header-address-text">Тестоград, улица Примерная, 1</div>'
    )
    parser._update_last_address(page)
    assert parser.get_last_address() == "Тестоград, улица Примерная, 1"


def test_addresses_match_handles_abbreviations_and_numbers():
    assert parser._addresses_match(
        "Тестоград, улица А.Г. Примерная, 58",
        "Тестоград, ул. Примерная, 58",
    )
    assert not parser._addresses_match(
        "Тестоград, улица Примерная, 58",
        "Тестоград, улица Примерная, 5",
    )
    assert not parser._addresses_match(
        "Тестоград, улица Примерная, 58",
        "Тестоград, площадь Примерная, 58",
    )
    assert parser._addresses_match(
        "Тестоград, улица Примерная, 58",
        "улица Примерная, 58",
    )


def test_ensure_address_switches_to_saved_matching_address(page, monkeypatch):
    page.set_content(
        """
        <html><body>
          <button id="addr" class="HeaderATDToggler__Link">Адрес</button>
          <span class="js-header-address-text">Тестоград, улица Соседняя, 7</span>
          <div id="js-my-addresses" style="display: none">
            <ul id="js-my-addresses-addresses-list">
              <li class="js-saved-addr-item" data-id="1">
                <label>
                  <input type="radio" name="ADDRESS_SAVED">
                  <div class="VV_Radio__Title">Тестоград, улица Примерная, 1</div>
                </label>
              </li>
            </ul>
            <div class="VV23_RWayModal__Footer">
              <button id="choose-saved" type="button">Выбрать</button>
            </div>
          </div>
          <div id="slot">Ближайшие 2 часа</div>
          <script>
            const modal = document.querySelector("#js-my-addresses");
            document.querySelector("#addr").addEventListener("click", () => {
              modal.style.display = "block";
            });
            document.querySelector("#choose-saved").addEventListener("click", () => {
              document.querySelector(".js-header-address-text").textContent =
                "Тестоград, улица Примерная, 1";
              modal.style.display = "none";
            });
          </script>
        </body></html>
        """
    )
    monkeypatch.setattr(config, "ADDRESS", "Тестоград, улица Примерная, 1")
    parser._last_address = ""

    parser.ensure_address(page)

    assert (
        parser._current_address_text(page)
        == "Тестоград, улица Примерная, 1"
    )
    assert page.locator("input[type='radio']").is_checked() is True
    assert parser.get_last_address() == "Тестоград, улица Примерная, 1"


def test_ensure_address_does_not_switch_when_address_matches(page, monkeypatch):
    page.set_content(
        """
        <button class="HeaderATDToggler__Link">Адрес</button>
        <span class="js-header-address-text">Тестоград, улица Примерная, 1</span>
        """
    )
    monkeypatch.setattr(config, "ADDRESS", "Тестоград, улица Примерная, 1")

    def fail(target_page):
        raise AssertionError("адрес не должен переключаться")

    monkeypatch.setattr(parser, "_open_address_modal", fail)
    parser.ensure_address(page)

    assert (
        parser._current_address_text(page)
        == "Тестоград, улица Примерная, 1"
    )


def test_ensure_address_keeps_city_only_address(page, monkeypatch):
    page.set_content(
        """
        <button class="HeaderATDToggler__Link">Адрес</button>
        <span class="js-header-address-text">Тестоград, улица Соседняя, 7</span>
        """
    )
    monkeypatch.setattr(config, "ADDRESS", "Тестоград")

    def fail(target_page):
        raise AssertionError("город без улицы не должен менять адрес")

    monkeypatch.setattr(parser, "_open_address_modal", fail)
    parser.ensure_address(page)

    assert (
        parser._current_address_text(page)
        == "Тестоград, улица Соседняя, 7"
    )


def test_fill_address_details_checks_private_house_when_empty(page, monkeypatch):
    page.set_content(
        """
        <html><body>
          <div class="VV_TogglerItem">
            <label class="VV_TogglerItem__Label">
              <div class="VV_TogglerItem__Title">Частный дом</div>
              <div class="VV_Toggler">
                <input class="VV_Toggler__Input" type="checkbox">
              </div>
            </label>
          </div>
          <div class="VV_RWayAdressesAddModal__Col">
            <label>Кв/Офис</label><input type="text">
          </div>
        </body></html>
        """
    )
    monkeypatch.setattr(config, "ADDRESS_FLAT", "")
    monkeypatch.setattr(config, "ADDRESS_ENTRANCE", "")
    monkeypatch.setattr(config, "ADDRESS_FLOOR", "")
    monkeypatch.setattr(config, "ADDRESS_INTERCOM", "")

    parser._fill_address_details(page)

    assert page.locator("input[type='checkbox']").is_checked() is True


def test_fill_address_details_fills_flat_fields_when_set(page, monkeypatch):
    page.set_content(
        """
        <html><body>
          <div class="VV_TogglerItem">
            <label class="VV_TogglerItem__Label">
              <div class="VV_TogglerItem__Title">Частный дом</div>
              <div class="VV_Toggler">
                <input class="VV_Toggler__Input" type="checkbox">
              </div>
            </label>
          </div>
          <div class="VV_RWayAdressesAddModal__Col">
            <label>Кв/Офис</label><input type="text">
          </div>
          <div class="VV_RWayAdressesAddModal__Col">
            <label>Подъезд</label><input type="text">
          </div>
          <div class="VV_RWayAdressesAddModal__Col">
            <label>Этаж</label><input type="text">
          </div>
          <div class="VV_RWayAdressesAddModal__Col">
            <label>Домофон</label><input type="text">
          </div>
        </body></html>
        """
    )
    monkeypatch.setattr(config, "ADDRESS_FLAT", "12")
    monkeypatch.setattr(config, "ADDRESS_ENTRANCE", "3")
    monkeypatch.setattr(config, "ADDRESS_FLOOR", "5")
    monkeypatch.setattr(config, "ADDRESS_INTERCOM", "777")

    parser._fill_address_details(page)

    assert page.locator("input[type='checkbox']").is_checked() is False
    inputs = page.locator(".VV_RWayAdressesAddModal__Col input")
    assert [inputs.nth(i).input_value() for i in range(inputs.count())] == [
        "12",
        "3",
        "5",
        "777",
    ]


def test_open_green_modal_checks_title_and_clicks_show_all(page, monkeypatch):
    page.set_content(
        """
        <html><body>
          <button id="js-Delivery__Order-green-show-all">Показать все</button>
          <div class="VV_StandartModal__Inner" style="display: none">
            <div class="VV_StandartModal__Title">Зелёные ценники (-40%)</div>
            <div id="js-modal-cart-prods-items">
              <div class="js-modal-cart-prods__item"></div>
            </div>
          </div>
          <script>
            document
              .querySelector("#js-Delivery__Order-green-show-all")
              .addEventListener("click", () => {
                document.querySelector(".VV_StandartModal__Inner").style.display = "block";
              });
          </script>
        </body></html>
        """
    )
    monkeypatch.setattr(parser, "_goto", lambda target_page, url: None)
    monkeypatch.setattr(parser, "close_popups", lambda target_page: None)
    monkeypatch.setattr(parser, "ensure_address", lambda target_page: None)

    assert parser.open_green_modal(page) == "modal"

    assert page.locator(".VV_StandartModal__Inner").is_visible()


def test_open_green_modal_returns_empty_when_no_green(page, monkeypatch):
    page.set_content(
        '<div id="js-Delivery__Order-green-state-empty" style="display:block">'
        "Зелёных ценников сейчас нет"
        "</div>"
    )
    monkeypatch.setattr(parser, "_goto", lambda target_page, url: None)
    monkeypatch.setattr(parser, "close_popups", lambda target_page: None)
    monkeypatch.setattr(parser, "ensure_address", lambda target_page: None)

    assert parser.open_green_modal(page) == "empty"


def test_open_green_modal_clicks_hidden_opacity_show_all_via_dom(page, monkeypatch):
    """Кнопка может остаться с opacity: 0, если окно Chrome не рисует кадры."""
    page.set_content(
        """
        <html><body>
          <div style="height: 2500px"></div>
          <button id="js-Delivery__Order-green-show-all" style="opacity: 0">
            Показать все
          </button>
          <div class="VV_StandartModal__Inner" style="display: none">
            <div class="VV_StandartModal__Title">Зелёные ценники (-40%)</div>
            <div id="js-modal-cart-prods-items">
              <div class="js-modal-cart-prods__item"></div>
            </div>
          </div>
          <script>
            document
              .querySelector("#js-Delivery__Order-green-show-all")
              .addEventListener("click", () => {
                document.querySelector(".VV_StandartModal__Inner").style.display = "block";
              });
          </script>
        </body></html>
        """
    )
    monkeypatch.setattr(parser, "_goto", lambda target_page, url: None)
    monkeypatch.setattr(parser, "close_popups", lambda target_page: None)
    monkeypatch.setattr(parser, "ensure_address", lambda target_page: None)

    assert parser.open_green_modal(page) == "modal"
    assert page.locator(".VV_StandartModal__Inner").is_visible()


def test_open_green_modal_returns_slider_without_show_all(page, monkeypatch):
    page.set_content(
        """
        <div id="js-Delivery__Order-green-state-not-empty">
          <div class="js-order-form-green-labels">
            <div class="ProductCard" data-id="101">
              <a class="ProductCard__link" title="Товар из слайдера" href="/goods/101/"></a>
              <div class="Price">99 ₽</div>
            </div>
          </div>
        </div>
        """
    )
    monkeypatch.setattr(parser, "_goto", lambda target_page, url: None)
    monkeypatch.setattr(parser, "close_popups", lambda target_page: None)
    monkeypatch.setattr(parser, "ensure_address", lambda target_page: None)

    assert parser.open_green_modal(page) == "slider"


def test_parse_green_slider_accepts_cards_without_green_marker(page):
    page.set_content(
        """
        <div class="js-order-form-green-labels">
          <div class="ProductCard" data-id="102">
            <a class="ProductCard__link" title="Товар без маркера" href="/goods/102/"></a>
            <div class="Price">49 ₽</div>
          </div>
        </div>
        """
    )

    items = parse_green_slider(page)

    assert [item["id"] for item in items] == ["102"]
    assert items[0]["price"] == "49"


# ---------------------------------------------------------------------------
# CDP-режим
# ---------------------------------------------------------------------------


def test_fetch_green_prices_cdp_skips_state_file(monkeypatch, tmp_path):
    seen = {}

    @contextmanager
    def fake_browser_context(**kwargs):
        seen["storage_state"] = kwargs.get("storage_state")
        yield None, object()

    monkeypatch.setattr(config, "CDP_URL", "http://127.0.0.1:9222")
    monkeypatch.setattr(config, "STATE_FILE", tmp_path / "missing.json")
    monkeypatch.setattr(parser, "browser_context", fake_browser_context)
    monkeypatch.setattr(parser, "_goto", lambda page, url: None)
    monkeypatch.setattr(parser, "close_popups", lambda page: None)
    monkeypatch.setattr(parser, "ensure_address", lambda page: None)
    monkeypatch.setattr(parser, "cart_is_empty", lambda page: False)
    monkeypatch.setattr(parser, "open_green_modal", lambda page: "modal")
    monkeypatch.setattr(parser, "parse_green_prices", lambda page: [{"id": "1"}])

    assert parser.fetch_green_prices() == [{"id": "1"}]
    assert seen["storage_state"] is None


def test_fetch_green_prices_requires_state_without_cdp(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "CDP_URL", "")
    monkeypatch.setattr(config, "STATE_FILE", tmp_path / "missing.json")

    with pytest.raises(FileNotFoundError):
        parser.fetch_green_prices()


# ---------------------------------------------------------------------------
# bot.check_once
# ---------------------------------------------------------------------------


def test_check_once_skips_empty_result(monkeypatch):
    saved = []
    sent = []
    monkeypatch.setattr(bot, "fetch_green_prices", lambda: [])
    monkeypatch.setattr(bot, "save_last", lambda items: saved.append(items))
    monkeypatch.setattr(bot, "send_telegram", lambda text: sent.append(text))

    bot.check_once()

    assert saved == []
    assert sent == []


def test_check_once_skips_too_few_items(monkeypatch):
    saved = []
    sent = []
    monkeypatch.setattr(config, "MIN_ITEMS", 3)
    monkeypatch.setattr(bot, "fetch_green_prices", lambda: [{"id": "1"}])
    monkeypatch.setattr(bot, "save_last", lambda items: saved.append(items))
    monkeypatch.setattr(bot, "send_telegram", lambda text: sent.append(text))

    bot.check_once()

    assert saved == []
    assert sent == []


def test_check_once_sends_and_saves(monkeypatch):
    items = [
        {"id": "1", "name": "A", "url": "u", "price": "50", "unit": "шт"},
        {"id": "2", "name": "B", "url": "u", "price": "60", "unit": "шт"},
        {"id": "3", "name": "C", "url": "u", "price": "70", "unit": "шт"},
    ]
    saved = []
    sent = []
    monkeypatch.setattr(config, "TG_TOKEN", "token")
    monkeypatch.setattr(config, "TG_CHAT_ID", "42")
    monkeypatch.setattr(config, "DRY_RUN", False)
    monkeypatch.setattr(config, "MIN_ITEMS", 3)
    monkeypatch.setattr(bot, "fetch_green_prices", lambda: items)
    monkeypatch.setattr(bot, "load_last", lambda: {})
    monkeypatch.setattr(bot, "diff_items", lambda current, previous: (current, []))
    monkeypatch.setattr(bot, "format_updates", lambda new, drops: "message")
    monkeypatch.setattr(bot, "send_telegram", lambda text: sent.append(text) or True)
    monkeypatch.setattr(bot, "save_last", lambda value: saved.append(value))

    bot.check_once()

    assert sent == ["message"]
    assert saved == [items]


def test_check_once_logs_parse_error_and_does_not_save(monkeypatch, caplog):
    saved = []

    def broken_fetch():
        raise RuntimeError("boom")

    monkeypatch.setattr(bot, "fetch_green_prices", broken_fetch)
    monkeypatch.setattr(bot, "save_last", lambda items: saved.append(items))

    with caplog.at_level("ERROR"):
        bot.check_once()

    assert saved == []
    assert "Парсинг упал" in caplog.text


def test_check_once_warns_on_browser_connection_error(monkeypatch, caplog):
    def broken_fetch():
        raise parser.BrowserConnectionError("Chrome недоступен")

    monkeypatch.setattr(bot, "fetch_green_prices", broken_fetch)

    with caplog.at_level("WARNING"):
        bot.check_once()

    assert "Chrome недоступен" in caplog.text
    assert "Парсинг упал" not in caplog.text


def test_check_once_debug_prints_parsed_data_without_sending(monkeypatch, capsys):
    items = [
        {"id": "1", "name": "Товар A", "url": "https://vkusvill.ru/goods/1/",
         "price": "50", "unit": "шт"},
        {"id": "2", "name": "Товар B", "url": "https://vkusvill.ru/goods/2/",
         "price": "60", "unit": "шт"},
        {"id": "3", "name": "Товар C", "url": "https://vkusvill.ru/goods/3/",
         "price": "70", "unit": "шт"},
    ]
    saved = []
    sent = []

    monkeypatch.setattr(config, "TG_TOKEN", "")
    monkeypatch.setattr(config, "TG_CHAT_ID", "")
    monkeypatch.setattr(config, "DRY_RUN", False)
    monkeypatch.setattr(config, "MIN_ITEMS", 3)
    monkeypatch.setattr(bot, "fetch_green_prices", lambda: items)
    monkeypatch.setattr(bot, "load_last", lambda: {})
    monkeypatch.setattr(bot, "diff_items", lambda current, previous: (current, []))
    monkeypatch.setattr(bot, "send_telegram", lambda text: sent.append(text) or True)
    monkeypatch.setattr(bot, "save_last", lambda value: saved.append(value))

    bot.check_once()

    captured = capsys.readouterr()
    assert sent == []
    assert saved == [items]
    assert "Отладка: данные парсинга" in captured.out
    assert "Всего товаров в модалке: 3" in captured.out
    assert "Товар A" in captured.out


def test_parse_args_headless_flags():
    assert bot.parse_args([]).headless is None
    assert bot.parse_args(["--headless"]).headless is True
    assert bot.parse_args(["--no-headless"]).headless is False
