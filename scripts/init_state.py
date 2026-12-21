#!/usr/bin/env python3
"""Одноразовая инициализация сессии VkusVill (state.json).

Открывает браузер в видимом режиме, даёт выбрать адрес доставки вручную
и сохраняет storage_state Playwright для последующих запусков бота.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src import config  # noqa: E402
from src.parser import (  # noqa: E402
    BASE_URL,
    AddressNotSelectedError,
    browser_context,
    close_popups,
    ensure_address,
)


def main() -> int:
    state_path = config.STATE_FILE
    state_path.parent.mkdir(parents=True, exist_ok=True)

    with browser_context(headless=False) as (context, page):
        page.goto(BASE_URL, wait_until="domcontentloaded")
        close_popups(page)
        print(
            "1. Выберите адрес доставки в открытом браузере.\n"
            "2. Закройте попапы, если они появились.\n"
            "3. Вернитесь в терминал и нажмите Enter."
        )
        try:
            input("Enter — сохранить сессию: ")
        except EOFError:
            print("\nВвод недоступен — сохраняю текущую сессию.")

        try:
            ensure_address(page)
        except AddressNotSelectedError as exc:
            print(f"Ошибка: {exc}", file=sys.stderr)
            return 1

        context.storage_state(path=str(state_path))

    print(f"Сессия сохранена: {state_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
