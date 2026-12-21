"""Unit-тесты парсера, состояния, Telegram-форматирования и цикла бота."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src import bot, config, telegram
from src.parser import parse_green_prices, parse_price
from src.state import diff_items, load_last, save_last
from src.telegram import format_new_items, format_updates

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
    monkeypatch.setattr(telegram.requests, "post", fake_post)

    assert telegram.send_telegram("<b>hi</b>") is True
    assert calls["url"] == "https://api.telegram.org/bottoken/sendMessage"
    assert calls["json"]["chat_id"] == "42"
    assert calls["json"]["parse_mode"] == "HTML"
    assert calls["json"]["disable_web_page_preview"] is True


def test_send_telegram_requires_credentials(monkeypatch):
    monkeypatch.setattr(config, "TG_TOKEN", "")
    monkeypatch.setattr(config, "TG_CHAT_ID", "")
    with pytest.raises(RuntimeError):
        telegram.send_telegram("<b>hi</b>")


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
    assert first["url"] == (
        "https://vkusvill.ru/goods/konfety-tryufel-iz-belogo-shokolada-79018/"
    )

    by_id = {item["id"]: item for item in items}
    assert by_id["79020"]["unit"] == "кг"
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
