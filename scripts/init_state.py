#!/usr/bin/env python3
"""Одноразовая инициализация сессии VkusVill (state.json).

Открывает браузер, подставляет адрес из ADDRESS (по умолчанию «Москва»),
выбирает первое совпадение из подсказок и сохраняет storage_state Playwright.
Если QRATOR отвечает 403, пустая сессия не сохраняется: экспортируйте
рабочую сессию из CDP Chrome через scripts/export_state.py.
"""

from __future__ import annotations

import sys
from pathlib import Path

from playwright.sync_api import (
    Error as PlaywrightError,
    TimeoutError as PlaywrightTimeoutError,
)

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src import config  # noqa: E402
from src.parser import (  # noqa: E402
    ADDRESS_BUTTON,
    BASE_URL,
    DEFAULT_TIMEOUT_MS,
    AddressNotSelectedError,
    SiteHttpError,
    _raise_for_http_error,
    _wait_for_page_content,
    browser_context,
    close_popups,
    ensure_address,
)


def main() -> int:
    state_path = config.STATE_FILE
    state_path.parent.mkdir(parents=True, exist_ok=True)

    # init_state создаёт state.json для локального Playwright-браузера,
    # поэтому игнорируем CDP_URL, даже если он задан в .env.
    try:
        with browser_context(headless=False, cdp_url="") as (context, page):
            response = page.goto(BASE_URL, wait_until="domcontentloaded")
            close_popups(page)
            _wait_for_page_content(page)
            _raise_for_http_error(page, response, BASE_URL)
            try:
                page.locator(ADDRESS_BUTTON).first.wait_for(
                    state="visible", timeout=DEFAULT_TIMEOUT_MS
                )
            except PlaywrightTimeoutError:
                print(
                    "Сайт не открылся: кнопка выбора адреса не найдена "
                    "(возможно, QRATOR/403). Для Playwright-режима можно "
                    "экспортировать сессию из CDP Chrome: scripts/export_state.py.",
                    file=sys.stderr,
                )
                return 1
            try:
                ensure_address(page)
            except AddressNotSelectedError as exc:
                print(f"Ошибка: {exc}", file=sys.stderr)
                return 1

            tmp_path = state_path.with_name(state_path.name + ".tmp")
            try:
                context.storage_state(path=str(tmp_path))
                tmp_path.chmod(0o600)
                tmp_path.replace(state_path)
            except Exception:
                tmp_path.unlink(missing_ok=True)
                raise
    except SiteHttpError as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        if exc.status in (401, 403):
            print(
                "Свежий Playwright-браузер заблокирован QRATOR. "
                "Используйте scripts/export_state.py с работающим CDP Chrome.",
                file=sys.stderr,
            )
        return 1
    except PlaywrightError as exc:
        if (
            "closed" in str(exc).lower()
            or type(exc).__name__ == "TargetClosedError"
        ):
            print("Браузер закрыт — сессия не сохранена.", file=sys.stderr)
        else:
            print(f"Ошибка Playwright: {exc}", file=sys.stderr)
        return 1

    print(f"Сессия сохранена: {state_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
