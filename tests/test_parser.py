"""Unit-тесты парсера, состояния, Telegram-форматирования и цикла бота."""

from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import requests

from scripts import init_state
from src import (
    bot,
    config,
    menu,
    outbox,
    parser,
    runtime,
    settings,
    telegram,
)
from src.parser import parse_green_prices, parse_green_slider, parse_price
from src.state import diff_items, load_last, save_last
from src.telegram import (
    format_new_items,
    format_startup_message,
    format_update_messages,
    format_updates,
    split_message,
)

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"


def _text_units(value: str) -> int:
    return len(value.encode("utf-16-le")) // 2


@pytest.fixture(autouse=True)
def _isolate_menu_settings(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "SETTINGS_FILE", tmp_path / "settings.json")
    monkeypatch.setattr(config, "OUTBOX_FILE", tmp_path / "outbox.json")
    monkeypatch.setattr(config, "ADDRESS_ENV", "Тестоград, улица Примерная, 1")
    monkeypatch.setattr(config, "ADDRESS", "Тестоград, улица Примерная, 1")
    monkeypatch.setattr(config, "TG_TOKEN", "")
    monkeypatch.setattr(config, "TG_CHAT_ID", "")
    monkeypatch.setattr(parser, "_last_address", "")
    runtime.reset()
    menu.reset_state()
    yield
    runtime.reset()
    menu.reset_state()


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
# settings.py
# ---------------------------------------------------------------------------


def test_settings_defaults_and_merge(tmp_path):
    path = tmp_path / "settings.json"
    assert settings.load_settings(path) == settings.DEFAULT_SETTINGS

    settings.save_settings(
        {
            "address": "Тестоград, улица Примерная, 1",
            "notifications": {"enabled": False, "new_items": False},
        },
        path,
    )
    loaded = settings.load_settings(path)

    assert loaded["address"] == "Тестоград, улица Примерная, 1"
    assert settings.notifications_enabled(loaded) is False
    assert settings.notify_new_items(loaded) is False
    assert settings.notify_price_drops(loaded) is True
    assert loaded["quiet_hours"]["enabled"] is False
    assert loaded["quiet_hours"]["start"] == "22:00"
    assert loaded["quiet_hours"]["end"] == "08:00"


def test_quiet_hours_cross_midnight():
    data = {
        "quiet_hours": {
            "enabled": True,
            "start": "22:00",
            "end": "08:00",
        }
    }

    assert settings.is_quiet_now(data, datetime(2026, 12, 22, 21, 59)) is False
    assert settings.is_quiet_now(data, datetime(2026, 12, 22, 22, 0)) is True
    assert settings.is_quiet_now(data, datetime(2026, 12, 23, 2, 0)) is True
    assert settings.is_quiet_now(data, datetime(2026, 12, 23, 7, 59)) is True
    assert settings.is_quiet_now(data, datetime(2026, 12, 23, 8, 0)) is False
    assert (
        settings.seconds_until_quiet_end(
            data, datetime(2026, 12, 22, 23, 0)
        )
        == 9 * 3600
    )
    assert (
        settings.seconds_until_quiet_end(
            data, datetime(2026, 12, 23, 2, 0)
        )
        == 6 * 3600
    )


def test_quiet_hours_empty_window_is_disabled():
    data = {
        "quiet_hours": {
            "enabled": True,
            "start": "22:00",
            "end": "22:00",
        }
    }
    assert settings.quiet_hours_window(data) is None
    assert settings.is_quiet_now(data, datetime(2026, 12, 22, 23, 0)) is False


def test_pause_helpers():
    now_ts = 1_000_000.0
    data = {"pause_until": now_ts + 3600}
    assert settings.is_paused(data, now_ts) is True
    assert settings.seconds_until_pause_end(data, now_ts) == 3600
    assert settings.is_paused(data, now_ts + 7200) is False
    assert settings.is_paused({"pause_until": None}, now_ts) is False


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


def test_format_update_messages_splits_with_repeated_headers():
    new_items = [
        {
            "id": str(index),
            "name": f"Товар {index} " + "с длинным названием " * 3,
            "url": f"https://vkusvill.ru/goods/{index}/",
            "price": "100",
            "old_price": "150",
            "unit": "шт",
            "rating": "4.8",
        }
        for index in range(60)
    ]
    drops = [
        {
            "id": f"d{index}",
            "name": f"Сниженный товар {index}",
            "url": f"https://vkusvill.ru/goods/d{index}/",
            "price": "80",
            "unit": "кг",
            "price_changed_from": 120.0,
            "drop_pct": 33.3,
        }
        for index in range(20)
    ]

    parts = format_update_messages(new_items, drops)

    assert len(parts) > 1
    assert all(
        _text_units(part) <= telegram.TELEGRAM_MESSAGE_LIMIT
        for part in parts
    )
    assert sum(part.count("• <a") for part in parts) == 80
    assert all(
        "Новые зелёные ценники" in part or "Цена снизилась" in part
        for part in parts
    )
    combined = "\n".join(parts)
    assert combined.count("🟢 <b>Новые зелёные ценники</b>") > 1
    assert "(продолжение)" in combined


def test_split_message_by_lines_and_long_line():
    text = "\n".join(
        f"<b>Строка {index}</b> " + "x" * 40 for index in range(30)
    )
    parts = split_message(text, limit=200)

    assert len(parts) > 1
    assert all(_text_units(part) <= 200 for part in parts)
    assert "\n".join(parts) == text

    long_line = "я" * 250
    long_parts = split_message(f"<b>{long_line}</b>", limit=100)
    assert all(_text_units(part) <= 100 for part in long_parts)
    assert "".join(long_parts) == long_line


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


def test_send_telegram_to_chat_marks_400_as_permanent(monkeypatch):
    class BadResponse:
        ok = False
        status_code = 400
        text = ""

        def json(self):
            return {
                "ok": False,
                "description": "Bad Request: message is too long",
            }

    calls = []

    def fake_post(url, json, timeout):
        calls.append(json["text"])
        return BadResponse()

    monkeypatch.setattr(config, "TG_TOKEN", "token")
    monkeypatch.setattr(config, "TG_CHAT_ID", "42")
    monkeypatch.setattr(config, "DRY_RUN", False)
    monkeypatch.setattr(telegram.requests, "post", fake_post)

    result = telegram.send_telegram_to_chat("hi", "42")

    assert result.ok is False
    assert result.retryable is False
    assert "message is too long" in result.error
    assert calls == ["hi"]


def test_send_telegram_to_chat_marks_network_error_retryable(monkeypatch):
    calls = []

    def fake_post(url, json, timeout):
        calls.append(json["chat_id"])
        raise requests.exceptions.ConnectionError("Connection reset by peer")

    monkeypatch.setattr(config, "TG_TOKEN", "token")
    monkeypatch.setattr(config, "TG_CHAT_ID", "42")
    monkeypatch.setattr(config, "DRY_RUN", False)
    monkeypatch.setattr(telegram.requests, "post", fake_post)
    monkeypatch.setattr(telegram.time, "sleep", lambda _delay: None)

    result = telegram.send_telegram_to_chat("hi", "42")

    assert result.ok is False
    assert result.retryable is True
    assert "Сетевая ошибка" in result.error
    assert len(calls) == telegram.TELEGRAM_MAX_ATTEMPTS


def test_post_message_respects_retry_after(monkeypatch):
    class LimitedResponse:
        ok = False
        status_code = 429
        text = ""

        def json(self):
            return {
                "ok": False,
                "description": "Too Many Requests",
                "parameters": {"retry_after": 7},
            }

    class OkResponse:
        ok = True
        status_code = 200
        text = ""

        def json(self):
            return {"ok": True}

    responses = iter([LimitedResponse(), LimitedResponse(), OkResponse()])
    sleeps = []

    def fake_post(url, json, timeout):
        return next(responses)

    monkeypatch.setattr(config, "TG_TOKEN", "token")
    monkeypatch.setattr(config, "TG_CHAT_ID", "42")
    monkeypatch.setattr(config, "DRY_RUN", False)
    monkeypatch.setattr(telegram.requests, "post", fake_post)
    monkeypatch.setattr(telegram.time, "sleep", sleeps.append)

    result = telegram.send_telegram_to_chat("hi", "42")

    assert result.ok is True
    assert sleeps == [7.0, 7.0]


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
# telegram.py: API меню
# ---------------------------------------------------------------------------


class _JsonResponse:
    def __init__(self, data):
        self._data = data
        self.ok = True
        self.status_code = 200
        self.text = ""

    def json(self):
        return self._data


def test_send_telegram_sends_long_message_in_parts(monkeypatch):
    payloads = []

    def fake_post(url, json, timeout):
        payloads.append(json)
        return _JsonResponse({"ok": True})

    monkeypatch.setattr(config, "TG_TOKEN", "token")
    monkeypatch.setattr(config, "TG_CHAT_ID", "42")
    monkeypatch.setattr(config, "DRY_RUN", False)
    monkeypatch.setattr(telegram.requests, "post", fake_post)

    text = "\n".join(
        f"<b>Строка {index}</b> " + "x" * 100 for index in range(100)
    )

    assert telegram.send_telegram(text) is True
    assert len(payloads) > 1
    assert all(
        _text_units(payload["text"]) <= telegram.TELEGRAM_MESSAGE_LIMIT
        for payload in payloads
    )


def test_send_chat_message_payload(monkeypatch):
    calls = []

    def fake_post(url, json, timeout):
        calls.append((url, json, timeout))
        return _JsonResponse({"ok": True})

    monkeypatch.setattr(config, "TG_TOKEN", "token")
    monkeypatch.setattr(telegram.requests, "post", fake_post)

    assert telegram.send_chat_message(
        "42", "<b>hi</b>", {"inline_keyboard": []}
    ) is True

    url, payload, _timeout = calls[0]
    assert url.endswith("/sendMessage")
    assert payload["chat_id"] == "42"
    assert payload["parse_mode"] == "HTML"
    assert payload["reply_markup"] == {"inline_keyboard": []}


def test_edit_chat_message_ignores_not_modified(monkeypatch):
    def fake_post(url, json, timeout):
        return _JsonResponse(
            {"ok": False, "description": "Bad Request: message is not modified"}
        )

    monkeypatch.setattr(config, "TG_TOKEN", "token")
    monkeypatch.setattr(telegram.requests, "post", fake_post)

    assert telegram.edit_chat_message("42", 10, "same") is True


def test_fetch_updates_payload(monkeypatch):
    calls = []

    def fake_post(url, json, timeout):
        calls.append((url, json, timeout))
        return _JsonResponse({"ok": True, "result": [{"update_id": 7}]})

    monkeypatch.setattr(config, "TG_TOKEN", "token")
    monkeypatch.setattr(telegram.requests, "post", fake_post)

    assert telegram.fetch_updates(offset=5, timeout=20) == [{"update_id": 7}]
    _url, payload, _timeout = calls[0]
    assert payload["offset"] == 5
    assert payload["timeout"] == 20
    assert set(payload["allowed_updates"]) == {"message", "callback_query"}


def test_set_telegram_commands_payload(monkeypatch):
    calls = []

    def fake_post(url, json, timeout):
        calls.append(json)
        return _JsonResponse({"ok": True})

    monkeypatch.setattr(config, "TG_TOKEN", "token")
    monkeypatch.setattr(telegram.requests, "post", fake_post)

    commands = [{"command": "menu", "description": "Открыть меню"}]
    assert telegram.set_telegram_commands(commands) is True
    assert calls[0]["commands"] == commands


# ---------------------------------------------------------------------------
# outbox.py
# ---------------------------------------------------------------------------


def test_outbox_enqueue_messages_persists_per_chat(tmp_path):
    path = tmp_path / "outbox.json"

    created = outbox.enqueue_messages(
        ["part 1", "part 2"], ["42", "43"], path=path, now=1000.0
    )

    loaded = outbox.load_outbox(path)
    assert len(created) == 4
    assert [(entry["chat_id"], entry["text"]) for entry in loaded] == [
        ("42", "part 1"),
        ("43", "part 1"),
        ("42", "part 2"),
        ("43", "part 2"),
    ]
    assert all(entry["created_at"] == 1000.0 for entry in loaded)
    assert all(entry["attempts"] == 0 for entry in loaded)
    assert all(entry["next_attempt_at"] == 0.0 for entry in loaded)
    assert len({entry["id"] for entry in loaded}) == 4
    assert not (tmp_path / "outbox.json.tmp").exists()


def test_outbox_flush_delivers_and_clears_queue(tmp_path):
    path = tmp_path / "outbox.json"
    outbox.enqueue_messages(
        ["part 1", "part 2"], ["42", "43"], path=path, now=1000.0
    )
    calls = []

    def sender(text, chat_id):
        calls.append((text, chat_id))
        return telegram.TelegramDeliveryResult(True)

    report = outbox.flush_pending(
        path=path,
        now=1001.0,
        chat_ids=["42", "43"],
        sender=sender,
    )

    assert report.delivered == 4
    assert report.failed == 0
    assert report.dropped == 0
    assert report.pending == 0
    assert calls == [
        ("part 1", "42"),
        ("part 1", "43"),
        ("part 2", "42"),
        ("part 2", "43"),
    ]
    assert outbox.load_outbox(path) == []
    assert outbox.status(path).pending == 0


def test_outbox_retries_failed_message_and_keeps_chat_order(tmp_path):
    path = tmp_path / "outbox.json"
    outbox.enqueue_messages(
        ["part 1", "part 2"], ["42", "43"], path=path, now=1000.0
    )
    calls = []
    failed_once = False

    def sender(text, chat_id):
        nonlocal failed_once
        calls.append((text, chat_id))
        if not failed_once and text == "part 1" and chat_id == "42":
            failed_once = True
            return telegram.TelegramDeliveryResult(
                False, True, "network"
            )
        return telegram.TelegramDeliveryResult(True)

    first = outbox.flush_pending(
        path=path,
        now=1001.0,
        chat_ids=["42", "43"],
        sender=sender,
    )

    assert first.delivered == 2
    assert first.failed == 1
    assert first.dropped == 0
    assert first.pending == 2
    assert first.last_error == "network"
    assert calls == [
        ("part 1", "42"),
        ("part 1", "43"),
        ("part 2", "43"),
    ]
    remaining = outbox.load_outbox(path)
    assert [(item["text"], item["attempts"]) for item in remaining] == [
        ("part 1", 1),
        ("part 2", 0),
    ]

    calls_before = list(calls)
    second = outbox.flush_pending(
        path=path,
        now=1031.0,
        chat_ids=["42", "43"],
        sender=sender,
    )
    assert calls == calls_before
    assert second.pending == 2
    assert second.failed == 0

    third = outbox.flush_pending(
        path=path,
        now=1061.0,
        chat_ids=["42", "43"],
        sender=sender,
    )
    assert calls == calls_before + [
        ("part 1", "42"),
        ("part 2", "42"),
    ]
    assert third.delivered == 2
    assert third.pending == 0


def test_outbox_drops_stale_chats_and_permanent_errors(tmp_path):
    path = tmp_path / "outbox.json"
    outbox.enqueue_messages(["bad", "next"], ["42"], path=path, now=1000.0)
    outbox.enqueue_messages(["stale"], ["99"], path=path, now=1000.0)
    calls = []
    fail = True

    def sender(text, chat_id):
        calls.append((text, chat_id))
        if fail:
            return telegram.TelegramDeliveryResult(
                False, False, "HTTP 400"
            )
        return telegram.TelegramDeliveryResult(True)

    first = outbox.flush_pending(
        path=path,
        now=1001.0,
        chat_ids=["42"],
        sender=sender,
    )

    assert calls == [("bad", "42")]
    assert first.dropped == 2
    assert first.pending == 1

    fail = False
    second = outbox.flush_pending(
        path=path,
        now=1002.0,
        chat_ids=["42"],
        sender=sender,
    )

    assert second.delivered == 1
    assert second.pending == 0
    assert calls[-1] == ("next", "42")


def test_outbox_load_corrupt_file_returns_empty(tmp_path, caplog):
    path = tmp_path / "outbox.json"
    path.write_text("{broken", encoding="utf-8")

    with caplog.at_level("WARNING"):
        assert outbox.load_outbox(path) == []

    assert outbox.status(path).pending == 0


# ---------------------------------------------------------------------------
# menu.py
# ---------------------------------------------------------------------------


def _callback_update(data, chat_id=42, message_id=10, callback_id="cb1"):
    return {
        "update_id": 1,
        "callback_query": {
            "id": callback_id,
            "from": {"id": chat_id},
            "message": {
                "message_id": message_id,
                "chat": {"id": chat_id},
            },
            "data": data,
        },
    }


def _message_update(text, chat_id=42, chat_type="private"):
    return {
        "update_id": 2,
        "message": {
            "chat": {"id": chat_id, "type": chat_type},
            "text": text,
        },
    }


@pytest.fixture
def menu_capture(monkeypatch):
    monkeypatch.setattr(config, "TG_CHAT_ID", "42")
    sends = []
    edits = []
    answers = []

    def fake_send(chat_id, text, reply_markup=None):
        sends.append((str(chat_id), text, reply_markup))
        return True

    def fake_edit(chat_id, message_id, text, reply_markup=None):
        edits.append((str(chat_id), message_id, text, reply_markup))
        return True

    def fake_answer(callback_id, text=None):
        answers.append((callback_id, text))
        return True

    monkeypatch.setattr(telegram, "send_chat_message", fake_send)
    monkeypatch.setattr(telegram, "edit_chat_message", fake_edit)
    monkeypatch.setattr(telegram, "answer_callback", fake_answer)
    return sends, edits, answers


def test_menu_main_buttons(menu_capture):
    _sends, edits, answers = menu_capture
    menu.handle_update(_callback_update("menu:main"))

    assert len(edits) == 1
    text, keyboard = edits[0][2], edits[0][3]
    assert "Зелёные ценники" in text
    labels = [
        button["text"]
        for row in keyboard["inline_keyboard"]
        for button in row
    ]
    assert any("Статус" in label for label in labels)
    assert any("Адрес" in label for label in labels)
    assert any("Уведомления" in label for label in labels)
    assert any("Помощь" in label for label in labels)
    assert answers and answers[0][0] == "cb1"


def test_menu_status_shows_runtime(menu_capture, monkeypatch):
    _sends, edits, _answers = menu_capture
    monkeypatch.setattr(parser, "_last_address", "Тестоград, улица Примерная, 1")
    runtime.update(
        last_check_at=1_700_000_000.0,
        last_check_ok=True,
        items_count=5,
        new_count=1,
        drop_count=2,
    )

    menu.handle_update(_callback_update("menu:status"))

    text = edits[-1][2]
    assert "Статус" in text
    assert "успешно" in text
    assert "Товаров: 5" in text
    assert "Новых: 1" in text
    assert "снижений: 2" in text
    assert "Тестоград" in text


def test_menu_status_shows_pending_notifications(menu_capture):
    _sends, edits, _answers = menu_capture
    outbox.enqueue_messages(["part"], ["42"])
    outbox.flush_pending(
        chat_ids=["42"],
        sender=lambda text, chat_id: telegram.TelegramDeliveryResult(
            False, True, "network"
        ),
    )

    menu.handle_update(_callback_update("menu:status"))

    text = edits[-1][2]
    assert "Очередь уведомлений" in text
    assert "ждут повторной отправки" in text
    assert "network" in text


def test_menu_notifications_toggles_and_pause(menu_capture):
    _sends, _edits, _answers = menu_capture

    menu.handle_update(_callback_update("notify:toggle"))
    assert settings.notifications_enabled(settings.load_settings()) is False

    menu.handle_update(_callback_update("notify:new"))
    assert settings.notify_new_items(settings.load_settings()) is False

    menu.handle_update(_callback_update("notify:drops"))
    assert settings.notify_price_drops(settings.load_settings()) is False

    menu.handle_update(_callback_update("notify:pause:1"))
    assert settings.is_paused(settings.load_settings()) is True

    menu.handle_update(_callback_update("notify:pause:0"))
    assert settings.is_paused(settings.load_settings()) is False


def test_menu_quiet_hours_settings(menu_capture):
    _sends, edits, _answers = menu_capture

    menu.handle_update(_callback_update("quiet:toggle"))
    assert settings.load_settings()["quiet_hours"]["enabled"] is True

    menu.handle_update(_callback_update("q:s:23"))
    menu.handle_update(_callback_update("q:e:07"))

    data = settings.load_settings()
    assert data["quiet_hours"]["start"] == "23:00"
    assert data["quiet_hours"]["end"] == "07:00"
    assert "23:00–07:00" in edits[-1][2]


def test_menu_quiet_hour_picker_has_hours(menu_capture):
    _sends, edits, _answers = menu_capture

    menu.handle_update(_callback_update("quiet:start"))

    keyboard = edits[-1][3]
    labels = [
        button["text"]
        for row in keyboard["inline_keyboard"]
        for button in row
    ]
    assert "00" in labels
    assert "23" in labels


def test_menu_address_change_via_message(menu_capture):
    _sends, edits, _answers = menu_capture

    menu.handle_update(_callback_update("address:edit"))
    assert "Отправьте адрес" in edits[-1][2]

    menu.handle_update(_message_update("Тестоград, улица Новая, 2"))

    data = settings.load_settings()
    assert data["address"] == "Тестоград, улица Новая, 2"
    assert config.ADDRESS == "Тестоград, улица Новая, 2"
    assert "✅ Адрес сохранён" in edits[-1][2]
    assert menu._get_pending(42) is None


def test_menu_address_reset_uses_env(menu_capture, monkeypatch):
    _sends, edits, _answers = menu_capture
    monkeypatch.setattr(config, "ADDRESS", "Тестоград, улица Новая, 2")
    settings.save_settings({"address": "Тестоград, улица Новая, 2"})

    menu.handle_update(_callback_update("address:reset"))

    assert settings.get_address_override(settings.load_settings()) == ""
    assert config.ADDRESS == config.ADDRESS_ENV
    assert "Используется адрес из .env" in edits[-1][2]


def test_menu_requires_authorized_chat(menu_capture):
    sends, edits, answers = menu_capture

    menu.handle_update(_callback_update("menu:main", chat_id=99))
    assert edits == []
    assert answers == [("cb1", "Нет доступа")]

    menu.handle_update(_message_update("/menu", chat_id=99))
    assert sends == []


def test_menu_commands_and_plain_text(menu_capture):
    sends, _edits, _answers = menu_capture

    menu.handle_update(_message_update("/menu"))
    assert "Зелёные ценники" in sends[-1][1]

    menu.handle_update(_message_update("/help"))
    assert "Помощь" in sends[-1][1]

    menu.handle_update(_message_update("просто текст"))
    assert "Выберите раздел" in sends[-1][1]

    count = len(sends)
    menu.handle_update(_message_update("текст в группе", chat_type="group"))
    assert len(sends) == count


def test_menu_polling_processes_update(monkeypatch, menu_capture):
    sends, _edits, _answers = menu_capture
    stop_event = threading.Event()
    batches = [
        [
            {
                "update_id": 1,
                "message": {
                    "chat": {"id": 42, "type": "private"},
                    "text": "/menu",
                },
            }
        ]
    ]

    def fake_fetch(offset=None, timeout=20):
        if batches:
            return batches.pop(0)
        stop_event.set()
        return []

    monkeypatch.setattr(telegram, "set_telegram_commands", lambda commands: True)
    monkeypatch.setattr(telegram, "fetch_updates", fake_fetch)

    thread = menu.start_polling(stop_event)
    thread.join(timeout=3)

    assert not thread.is_alive()
    assert sends
    assert "Зелёные ценники" in sends[-1][1]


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


def test_wait_visible_js_retries_after_navigation():
    class FakePage:
        def __init__(self):
            self.calls = 0
            self.load_waited = False

        def evaluate(self, *args, **kwargs):
            self.calls += 1
            if self.calls == 1:
                raise parser.PlaywrightError(
                    "Execution context was destroyed, most likely because of a navigation"
                )
            return True

        def wait_for_load_state(self, *args, **kwargs):
            self.load_waited = True

        def wait_for_timeout(self, ms):
            pass

    fake_page = FakePage()

    assert parser._wait_visible_js(fake_page, "#js-my-addresses", 1000) is True
    assert fake_page.calls == 2
    assert fake_page.load_waited is True


def test_wait_address_applied_requires_selected_class(page, monkeypatch):
    page.set_content(
        """
        <button class="HeaderATDToggler__Link _no_delivery">Адрес</button>
        <span class="js-header-address-text">
          Тестоград, улица Примерная, 1
        </span>
        """
    )
    monkeypatch.setattr(parser, "DEFAULT_TIMEOUT_MS", 300)

    with pytest.raises(parser.AddressNotSelectedError):
        parser._wait_address_applied(page, "Тестоград, улица Примерная, 1")


def test_select_address_uses_env_and_first_suggest(page, monkeypatch):
    page.set_content(
        """
        <html><body>
          <button id="addr" class="HeaderATDToggler__Link _no_delivery">
            Выберите способ
          </button>
          <span class="js-header-address-text"></span>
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
              document.querySelector(".js-header-address-text").textContent =
                "Тестоград, улица Примерная, 1";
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


def test_add_first_piece_product_does_not_recheck_address(page, monkeypatch):
    monkeypatch.setattr(parser, "DEFAULT_TIMEOUT_MS", 100)
    monkeypatch.setattr(parser, "cart_is_empty", lambda target_page: True)
    monkeypatch.setattr(parser, "close_popups", lambda target_page: None)

    def fail(target_page):
        raise AssertionError("ensure_address не должен вызываться повторно")

    monkeypatch.setattr(parser, "ensure_address", fail)

    with pytest.raises(RuntimeError, match="карточки товаров"):
        parser.add_first_piece_product(page)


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
    saved = []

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
    monkeypatch.setattr(
        parser,
        "_save_storage_state",
        lambda context, path=None: saved.append(context),
    )

    assert parser.fetch_green_prices() == [{"id": "1"}]
    assert seen["storage_state"] is None
    assert saved == []


def test_fetch_green_prices_raises_if_slider_has_no_items(monkeypatch):
    @contextmanager
    def fake_browser_context(**kwargs):
        yield None, object()

    monkeypatch.setattr(config, "CDP_URL", "http://127.0.0.1:9222")
    monkeypatch.setattr(parser, "browser_context", fake_browser_context)
    monkeypatch.setattr(parser, "_goto", lambda page, url: None)
    monkeypatch.setattr(parser, "close_popups", lambda page: None)
    monkeypatch.setattr(parser, "ensure_address", lambda page: None)
    monkeypatch.setattr(parser, "cart_is_empty", lambda page: False)
    monkeypatch.setattr(parser, "open_green_modal", lambda page: "slider")
    monkeypatch.setattr(parser, "parse_green_slider", lambda page: [])

    with pytest.raises(RuntimeError, match="товары не распарсены"):
        parser.fetch_green_prices()


def test_fetch_green_prices_explicit_empty_returns_empty(monkeypatch):
    @contextmanager
    def fake_browser_context(**kwargs):
        yield None, object()

    monkeypatch.setattr(config, "CDP_URL", "http://127.0.0.1:9222")
    monkeypatch.setattr(parser, "browser_context", fake_browser_context)
    monkeypatch.setattr(parser, "_goto", lambda page, url: None)
    monkeypatch.setattr(parser, "close_popups", lambda page: None)
    monkeypatch.setattr(parser, "ensure_address", lambda page: None)
    monkeypatch.setattr(parser, "cart_is_empty", lambda page: False)
    monkeypatch.setattr(parser, "open_green_modal", lambda page: "empty")

    assert parser.fetch_green_prices() == []


def test_fetch_green_prices_requires_state_without_cdp(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "CDP_URL", "")
    monkeypatch.setattr(config, "STATE_FILE", tmp_path / "missing.json")

    with pytest.raises(FileNotFoundError):
        parser.fetch_green_prices()


def test_save_storage_state_writes_private_atomic_file(tmp_path):
    class FakeContext:
        def storage_state(self, *, path):
            Path(path).write_text('{"cookies": []}', encoding="utf-8")

    target = tmp_path / "state.json"
    parser._save_storage_state(FakeContext(), target)

    assert target.read_text(encoding="utf-8") == '{"cookies": []}'
    assert target.stat().st_mode & 0o777 == 0o600
    assert not (tmp_path / "state.json.tmp").exists()


def test_fetch_green_prices_saves_session_without_cdp(monkeypatch, tmp_path):
    saved = []

    @contextmanager
    def fake_browser_context(**kwargs):
        yield object(), object()

    monkeypatch.setattr(config, "CDP_URL", "")
    monkeypatch.setattr(config, "STATE_FILE", tmp_path / "state.json")
    (tmp_path / "state.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(parser, "browser_context", fake_browser_context)
    monkeypatch.setattr(parser, "_goto", lambda page, url: None)
    monkeypatch.setattr(parser, "close_popups", lambda page: None)
    monkeypatch.setattr(parser, "ensure_address", lambda page: None)
    monkeypatch.setattr(parser, "cart_is_empty", lambda page: False)
    monkeypatch.setattr(parser, "open_green_modal", lambda page: "modal")
    monkeypatch.setattr(parser, "parse_green_prices", lambda page: [{"id": "1"}])
    monkeypatch.setattr(
        parser,
        "_save_storage_state",
        lambda context, path=None: saved.append(context),
    )

    assert parser.fetch_green_prices() == [{"id": "1"}]
    assert len(saved) == 1
    assert saved[0] is not None


def test_goto_raises_site_http_error_on_qrator_page():
    response = SimpleNamespace(status=401)
    page = SimpleNamespace(
        goto=lambda *args, **kwargs: response,
        title=lambda: "HTTP 403",
        evaluate=lambda script: (
            "403 Error\nForbidden\n\nДоступ к сайту vkusvill.ru запрещен."
        ),
        wait_for_timeout=lambda ms: None,
    )

    with pytest.raises(parser.SiteHttpError) as exc_info:
        parser._goto(page, "https://vkusvill.ru/")

    assert exc_info.value.status == 403
    assert "QRATOR" in str(exc_info.value)


def test_goto_allows_401_on_loaded_site_page():
    response = SimpleNamespace(status=401)
    page = SimpleNamespace(
        goto=lambda *args, **kwargs: response,
        title=lambda: "ВкусВилл — интернет-магазин продуктов",
        evaluate=lambda script: "Каталог",
        wait_for_timeout=lambda ms: None,
    )

    parser._goto(page, "https://vkusvill.ru/")


@pytest.mark.parametrize("status", [403, 429, 500])
def test_goto_raises_site_http_error_for_bad_status(status):
    response = SimpleNamespace(status=status)
    page = SimpleNamespace(
        goto=lambda *args, **kwargs: response,
        title=lambda: "ВкусВилл — интернет-магазин продуктов",
        evaluate=lambda script: "Каталог",
        wait_for_timeout=lambda ms: None,
    )

    with pytest.raises(parser.SiteHttpError) as exc_info:
        parser._goto(page, "https://vkusvill.ru/")

    assert exc_info.value.status == status


def test_goto_detects_http_error_after_timeout():
    def failing_goto(*args, **kwargs):
        raise parser.PlaywrightTimeoutError("networkidle timeout")

    page = SimpleNamespace(
        goto=failing_goto,
        title=lambda: "HTTP 403",
        evaluate=lambda script: "Доступ к сайту vkusvill.ru запрещен.",
        wait_for_timeout=lambda ms: None,
    )

    with pytest.raises(parser.SiteHttpError) as exc_info:
        parser._goto(page, "https://vkusvill.ru/")

    assert exc_info.value.status == 403


def test_goto_waits_for_delayed_qrator_page():
    response = SimpleNamespace(status=401)
    titles = iter(["", "", "HTTP 403"])
    page = SimpleNamespace(
        goto=lambda *args, **kwargs: response,
        title=lambda: next(titles, "HTTP 403"),
        evaluate=lambda script: "",
        wait_for_timeout=lambda ms: None,
    )

    with pytest.raises(parser.SiteHttpError) as exc_info:
        parser._goto(page, "https://vkusvill.ru/")

    assert exc_info.value.status == 403


def test_goto_allows_delayed_401_on_loaded_site_page():
    response = SimpleNamespace(status=401)
    titles = iter(["", "ВкусВилл — интернет-магазин продуктов"])
    page = SimpleNamespace(
        goto=lambda *args, **kwargs: response,
        title=lambda: next(titles, "ВкусВилл — интернет-магазин продуктов"),
        evaluate=lambda script: "Каталог",
        wait_for_timeout=lambda ms: None,
    )

    parser._goto(page, "https://vkusvill.ru/")


# ---------------------------------------------------------------------------
# Playwright-режим: выбор браузера
# ---------------------------------------------------------------------------


def _fake_playwright(monkeypatch):
    playwright = MagicMock()
    browser = MagicMock()
    context = MagicMock()
    page = MagicMock()
    playwright.chromium.launch.return_value = browser
    playwright.chromium.connect_over_cdp.return_value = browser
    browser.new_context.return_value = context
    browser.contexts = [context]
    context.new_page.return_value = page

    @contextmanager
    def fake_sync_playwright():
        yield playwright

    monkeypatch.setattr(parser, "sync_playwright", fake_sync_playwright)
    return playwright, browser, context, page


def test_browser_context_playwright_headless_uses_full_chromium(monkeypatch):
    monkeypatch.setattr(config, "STEALTH", False)
    playwright, browser, context, page = _fake_playwright(monkeypatch)

    with parser.browser_context(headless=True, cdp_url="") as (
        actual_context,
        actual_page,
    ):
        assert actual_context is context
        assert actual_page is page

    playwright.chromium.launch.assert_called_once_with(
        headless=True,
        channel="chromium",
    )
    playwright.chromium.connect_over_cdp.assert_not_called()
    browser.close.assert_called_once()


def test_browser_context_playwright_headful_keeps_channel_default(monkeypatch):
    monkeypatch.setattr(config, "STEALTH", False)
    playwright, browser, context, page = _fake_playwright(monkeypatch)

    with parser.browser_context(headless=False, cdp_url=""):
        pass

    playwright.chromium.launch.assert_called_once_with(headless=False)
    playwright.chromium.connect_over_cdp.assert_not_called()
    browser.close.assert_called_once()


def test_browser_context_cdp_does_not_launch_playwright_browser(monkeypatch):
    playwright, browser, context, page = _fake_playwright(monkeypatch)

    with parser.browser_context(
        headless=True, cdp_url="http://127.0.0.1:9222"
    ) as (actual_context, actual_page):
        assert actual_context is context
        assert actual_page is page

    playwright.chromium.connect_over_cdp.assert_called_once_with(
        "http://127.0.0.1:9222"
    )
    playwright.chromium.launch.assert_not_called()
    browser.close.assert_not_called()


def test_browser_context_stealth_keeps_full_chromium_and_args(monkeypatch):
    monkeypatch.setattr(config, "STEALTH", True)
    monkeypatch.setattr(parser, "Stealth", None)
    playwright, browser, context, page = _fake_playwright(monkeypatch)

    with parser.browser_context(headless=True, cdp_url=""):
        pass

    playwright.chromium.launch.assert_called_once_with(
        headless=True,
        channel="chromium",
        args=["--disable-blink-features=AutomationControlled"],
    )
    browser.close.assert_called_once()


def test_browser_context_ignores_browser_close_error(monkeypatch):
    monkeypatch.setattr(config, "STEALTH", False)
    playwright, browser, context, page = _fake_playwright(monkeypatch)
    browser.close.side_effect = parser.PlaywrightError("Target closed")

    with parser.browser_context(headless=True, cdp_url=""):
        pass

    browser.close.assert_called_once()


# ---------------------------------------------------------------------------
# bot.check_once
# ---------------------------------------------------------------------------


def _patch_telegram_delivery(monkeypatch, result=None):
    """Подменить сетевую отправку Telegram и записать вызовы."""
    calls = []

    def fake_send(text, chat_id):
        calls.append((text, chat_id))
        if result is None:
            return telegram.TelegramDeliveryResult(True)
        if callable(result):
            return result(text, chat_id)
        return result

    monkeypatch.setattr(telegram, "send_telegram_to_chat", fake_send)
    return calls


def test_check_once_skips_empty_result(monkeypatch):
    saved = []
    monkeypatch.setattr(bot, "fetch_green_prices", lambda: [])
    monkeypatch.setattr(bot, "save_last", lambda items: saved.append(items))

    bot.check_once()

    assert saved == []
    assert outbox.status().pending == 0


def test_check_once_accepts_too_few_items(monkeypatch, caplog):
    saved = []
    items = [{"id": "1"}]
    monkeypatch.setattr(config, "MIN_ITEMS", 3)
    monkeypatch.setattr(bot, "fetch_green_prices", lambda: items)
    monkeypatch.setattr(bot, "load_last", lambda: {})
    monkeypatch.setattr(bot, "save_last", lambda items: saved.append(items))

    with caplog.at_level("WARNING"):
        bot.check_once()

    assert saved == [items]
    assert "MIN_ITEMS" in caplog.text
    assert outbox.status().pending == 0


def test_check_once_sends_and_saves(monkeypatch):
    items = [
        {"id": "1", "name": "A", "url": "u", "price": "50", "unit": "шт"},
        {"id": "2", "name": "B", "url": "u", "price": "60", "unit": "шт"},
        {"id": "3", "name": "C", "url": "u", "price": "70", "unit": "шт"},
    ]
    saved = []
    monkeypatch.setattr(config, "TG_TOKEN", "token")
    monkeypatch.setattr(config, "TG_CHAT_ID", "42")
    monkeypatch.setattr(config, "DRY_RUN", False)
    monkeypatch.setattr(config, "MIN_ITEMS", 3)
    monkeypatch.setattr(bot, "fetch_green_prices", lambda: items)
    monkeypatch.setattr(bot, "load_last", lambda: {})
    monkeypatch.setattr(bot, "diff_items", lambda current, previous: (current, []))
    monkeypatch.setattr(
        bot, "format_update_messages", lambda new, drops: ["message"]
    )
    monkeypatch.setattr(bot, "save_last", lambda value: saved.append(value))
    sent = _patch_telegram_delivery(monkeypatch)

    bot.check_once()

    assert sent == [("message", "42")]
    assert saved == [items]
    assert outbox.status().pending == 0


def test_skip_check_recognizes_pause_and_quiet():
    now = datetime.now()
    reason, remaining = bot._skip_check(
        {"pause_until": now.timestamp() + 3600}
    )
    assert reason == "пауза"
    assert 0 < remaining <= 3600

    start = (now - timedelta(hours=1)).strftime("%H:%M")
    end = (now + timedelta(hours=1)).strftime("%H:%M")
    reason, remaining = bot._skip_check(
        {"quiet_hours": {"enabled": True, "start": start, "end": end}}
    )
    assert reason == "тихие часы"
    assert remaining > 0

    assert bot._skip_check({}) == (None, 0.0)


def test_main_skips_check_during_quiet_hours(monkeypatch):
    instances = []

    class FakeEvent:
        def __init__(self):
            self.waits = []
            self._set = False
            instances.append(self)

        def is_set(self):
            return self._set

        def set(self):
            self._set = True

        def wait(self, timeout=None):
            self.waits.append(timeout)
            self._set = True
            return True

    checks = []
    monkeypatch.setattr(bot, "check_once", lambda: checks.append(1))
    monkeypatch.setattr(bot.threading, "Event", FakeEvent)
    monkeypatch.setattr(bot.signal, "signal", lambda *args, **kwargs: None)
    monkeypatch.setattr(config, "CDP_URL", "http://127.0.0.1:9222")
    monkeypatch.setattr(config, "TG_TOKEN", "")
    monkeypatch.setattr(config, "TG_CHAT_ID", "")
    monkeypatch.setattr(config, "INTERVAL_SEC", 3600)
    monkeypatch.setattr(bot.settings, "is_quiet_now", lambda data: True)
    monkeypatch.setattr(
        bot.settings, "seconds_until_quiet_end", lambda data: 600.0
    )

    bot.main([])

    assert checks == []
    assert instances[0].waits == [600.0]


def test_main_queues_startup_notification(monkeypatch):
    class FakeEvent:
        def __init__(self):
            self._set = False

        def is_set(self):
            return self._set

        def set(self):
            self._set = True

        def wait(self, timeout=None):
            self._set = True
            return True

    checks = []
    monkeypatch.setattr(bot, "check_once", lambda: checks.append(1))
    monkeypatch.setattr(
        bot,
        "get_last_address",
        lambda: "Тестоград, улица Примерная, 1",
    )
    monkeypatch.setattr(bot, "_skip_check", lambda data: (None, 0.0))
    monkeypatch.setattr(bot.threading, "Event", FakeEvent)
    monkeypatch.setattr(bot.signal, "signal", lambda *args, **kwargs: None)
    monkeypatch.setattr(bot.menu, "start_polling", lambda event: None)
    monkeypatch.setattr(config, "CDP_URL", "http://127.0.0.1:9222")
    monkeypatch.setattr(config, "TG_TOKEN", "token")
    monkeypatch.setattr(config, "TG_CHAT_ID", "42")
    monkeypatch.setattr(config, "DRY_RUN", False)
    monkeypatch.setattr(config, "INTERVAL_SEC", 3600)
    sent = _patch_telegram_delivery(monkeypatch)

    bot.main([])

    assert checks == [1]
    assert len(sent) == 1
    assert sent[0][1] == "42"
    assert "Бот запущен" in sent[0][0]
    assert "Тестоград" in sent[0][0]
    assert outbox.status().pending == 0


def test_check_once_respects_disabled_notifications(monkeypatch):
    items = [
        {"id": "1", "name": "A", "url": "u", "price": "50", "unit": "шт"},
        {"id": "2", "name": "B", "url": "u", "price": "60", "unit": "шт"},
        {"id": "3", "name": "C", "url": "u", "price": "70", "unit": "шт"},
    ]
    saved = []
    monkeypatch.setattr(config, "TG_TOKEN", "token")
    monkeypatch.setattr(config, "TG_CHAT_ID", "42")
    monkeypatch.setattr(config, "DRY_RUN", False)
    monkeypatch.setattr(config, "MIN_ITEMS", 3)
    monkeypatch.setattr(bot, "fetch_green_prices", lambda: items)
    monkeypatch.setattr(bot, "load_last", lambda: {})
    monkeypatch.setattr(bot, "diff_items", lambda current, previous: (current, []))
    monkeypatch.setattr(bot, "save_last", lambda value: saved.append(value))
    sent = _patch_telegram_delivery(monkeypatch)
    settings.save_settings({"notifications": {"enabled": False}})
    outbox.enqueue_messages(["pending"], ["42"])

    bot.check_once()

    assert sent == []
    assert outbox.status().pending == 1
    assert saved == [items]
    status = runtime.snapshot()
    assert status["last_check_ok"] is True
    assert status["items_count"] == 3


def test_check_once_filters_notification_types(monkeypatch):
    items = [
        {"id": "1", "name": "A", "url": "u", "price": "150", "unit": "шт"},
        {"id": "2", "name": "B", "url": "u", "price": "60", "unit": "шт"},
        {"id": "3", "name": "C", "url": "u", "price": "70", "unit": "шт"},
    ]
    previous = {"1": {"id": "1", "price": 200}}
    saved = []
    monkeypatch.setattr(config, "TG_TOKEN", "token")
    monkeypatch.setattr(config, "TG_CHAT_ID", "42")
    monkeypatch.setattr(config, "DRY_RUN", False)
    monkeypatch.setattr(config, "MIN_ITEMS", 3)
    monkeypatch.setattr(bot, "fetch_green_prices", lambda: items)
    monkeypatch.setattr(bot, "load_last", lambda: previous)
    monkeypatch.setattr(bot, "save_last", lambda value: saved.append(value))
    sent = _patch_telegram_delivery(monkeypatch)
    settings.save_settings(
        {"notifications": {"new_items": False, "price_drops": True}}
    )

    bot.check_once()

    assert saved == [items]
    assert len(sent) == 1
    assert "Цена снизилась" in sent[0][0]
    assert "Новые зелёные ценники" not in sent[0][0]
    assert outbox.status().pending == 0


def test_check_once_keeps_undelivered_in_queue_and_saves(monkeypatch):
    items = [
        {"id": "1", "name": "A", "url": "u", "price": "50", "unit": "шт"},
        {"id": "2", "name": "B", "url": "u", "price": "60", "unit": "шт"},
        {"id": "3", "name": "C", "url": "u", "price": "70", "unit": "шт"},
    ]
    saved = []
    monkeypatch.setattr(config, "TG_TOKEN", "token")
    monkeypatch.setattr(config, "TG_CHAT_ID", "42")
    monkeypatch.setattr(config, "DRY_RUN", False)
    monkeypatch.setattr(config, "MIN_ITEMS", 3)
    monkeypatch.setattr(bot, "fetch_green_prices", lambda: items)
    monkeypatch.setattr(bot, "load_last", lambda: {})
    monkeypatch.setattr(bot, "diff_items", lambda current, previous: (current, []))
    monkeypatch.setattr(
        bot, "format_update_messages", lambda new, drops: ["part"]
    )
    monkeypatch.setattr(bot, "save_last", lambda value: saved.append(value))
    sent = _patch_telegram_delivery(
        monkeypatch,
        telegram.TelegramDeliveryResult(False, True, "network"),
    )

    bot.check_once()

    assert saved == [items]
    assert sent == [("part", "42")]
    queue_status = outbox.status()
    assert queue_status.pending == 1
    assert queue_status.last_error == "network"
    entry = outbox.load_outbox()[0]
    assert entry["attempts"] == 1
    assert runtime.snapshot()["last_check_ok"] is True


def test_check_once_does_not_save_when_outbox_cannot_be_saved(monkeypatch):
    items = [
        {"id": "1", "name": "A", "url": "u", "price": "50", "unit": "шт"},
        {"id": "2", "name": "B", "url": "u", "price": "60", "unit": "шт"},
        {"id": "3", "name": "C", "url": "u", "price": "70", "unit": "шт"},
    ]
    saved = []
    monkeypatch.setattr(config, "TG_TOKEN", "token")
    monkeypatch.setattr(config, "TG_CHAT_ID", "42")
    monkeypatch.setattr(config, "DRY_RUN", False)
    monkeypatch.setattr(config, "MIN_ITEMS", 3)
    monkeypatch.setattr(bot, "fetch_green_prices", lambda: items)
    monkeypatch.setattr(bot, "load_last", lambda: {})
    monkeypatch.setattr(bot, "diff_items", lambda current, previous: (current, []))
    monkeypatch.setattr(
        bot, "format_update_messages", lambda new, drops: ["part"]
    )
    monkeypatch.setattr(bot, "save_last", lambda value: saved.append(value))
    _patch_telegram_delivery(monkeypatch)

    def fail_enqueue(texts):
        raise OSError("disk full")

    monkeypatch.setattr(outbox, "enqueue_messages", fail_enqueue)

    bot.check_once()

    assert saved == []
    status = runtime.snapshot()
    assert status["last_check_ok"] is False
    assert status["last_error"] == "Не удалось сохранить очередь уведомлений"


def test_check_once_retries_queue_even_if_parsing_fails(monkeypatch, caplog):
    saved = []
    outbox.enqueue_messages(["pending"], ["42"], now=1000.0)
    monkeypatch.setattr(config, "TG_TOKEN", "token")
    monkeypatch.setattr(config, "TG_CHAT_ID", "42")
    monkeypatch.setattr(config, "DRY_RUN", False)
    sent = _patch_telegram_delivery(monkeypatch)
    monkeypatch.setattr(bot, "save_last", lambda value: saved.append(value))

    def broken_fetch():
        raise RuntimeError("boom")

    monkeypatch.setattr(bot, "fetch_green_prices", broken_fetch)

    with caplog.at_level("ERROR"):
        bot.check_once()

    assert sent == [("pending", "42")]
    assert outbox.status().pending == 0
    assert saved == []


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


def test_check_once_warns_on_site_http_error(monkeypatch, caplog):
    def broken_fetch():
        raise parser.SiteHttpError(403, "https://vkusvill.ru/", "QRATOR")

    monkeypatch.setattr(bot, "fetch_green_prices", broken_fetch)

    with caplog.at_level("WARNING"):
        bot.check_once()

    assert "HTTP 403" in caplog.text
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

    monkeypatch.setattr(config, "TG_TOKEN", "")
    monkeypatch.setattr(config, "TG_CHAT_ID", "")
    monkeypatch.setattr(config, "DRY_RUN", False)
    monkeypatch.setattr(config, "MIN_ITEMS", 3)
    monkeypatch.setattr(bot, "fetch_green_prices", lambda: items)
    monkeypatch.setattr(bot, "load_last", lambda: {})
    monkeypatch.setattr(bot, "diff_items", lambda current, previous: (current, []))
    monkeypatch.setattr(bot, "save_last", lambda value: saved.append(value))

    bot.check_once()

    captured = capsys.readouterr()
    assert outbox.status().pending == 0
    assert saved == [items]
    assert "Отладка: данные парсинга" in captured.out
    assert "Всего товаров в модалке: 3" in captured.out
    assert "Товар A" in captured.out


def test_parse_args_headless_flags():
    assert bot.parse_args([]).headless is None
    assert bot.parse_args(["--headless"]).headless is True
    assert bot.parse_args(["--no-headless"]).headless is False


def test_init_state_handles_http_403(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(config, "STATE_FILE", tmp_path / "state.json")

    @contextmanager
    def fake_browser_context(**kwargs):
        yield object(), SimpleNamespace(goto=lambda *args, **kwargs: None)

    def raise_403(page, response, url):
        raise parser.SiteHttpError(403, url, "QRATOR")

    monkeypatch.setattr(init_state, "browser_context", fake_browser_context)
    monkeypatch.setattr(init_state, "close_popups", lambda page: None)
    monkeypatch.setattr(init_state, "_wait_for_page_content", lambda page: None)
    monkeypatch.setattr(init_state, "_raise_for_http_error", raise_403)

    rc = init_state.main()
    captured = capsys.readouterr()

    assert rc == 1
    assert "HTTP 403" in captured.err
    assert "scripts/export_state.py" in captured.err
    assert "Traceback" not in captured.err


def test_init_state_handles_browser_closed(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(config, "STATE_FILE", tmp_path / "state.json")

    class ClosedLocator:
        @property
        def first(self):
            return self

        def wait_for(self, *args, **kwargs):
            raise parser.PlaywrightError(
                "Target page, context or browser has been closed"
            )

    class FakePage:
        def goto(self, *args, **kwargs):
            return None

        def locator(self, selector):
            return ClosedLocator()

    @contextmanager
    def fake_browser_context(**kwargs):
        yield object(), FakePage()

    monkeypatch.setattr(init_state, "browser_context", fake_browser_context)
    monkeypatch.setattr(init_state, "close_popups", lambda page: None)
    monkeypatch.setattr(init_state, "_wait_for_page_content", lambda page: None)
    monkeypatch.setattr(init_state, "_raise_for_http_error", lambda page, response, url: None)

    rc = init_state.main()
    captured = capsys.readouterr()

    assert rc == 1
    assert "Браузер закрыт — сессия не сохранена." in captured.err
    assert "Traceback" not in captured.err
