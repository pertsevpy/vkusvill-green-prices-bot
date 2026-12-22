#!/usr/bin/env python3
"""Диагностика: открыть модалку «Зелёные ценники», снять HTML и показать товары."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src import config  # noqa: E402
from src.parser import (  # noqa: E402
    BASE_URL,
    GREEN_EMPTY,
    add_first_piece_product,
    browser_context,
    cart_is_empty,
    close_popups,
    ensure_address,
    open_green_modal,
    parse_green_prices,
    parse_green_slider,
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--headless",
        type=int,
        choices=(0, 1),
        default=0,
        help="0 — показать браузер (по умолчанию), 1 — запустить headless",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="куда сохранить HTML (по умолчанию docs/dumps/modal_<время>.html)",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if not config.CDP_URL and not config.STATE_FILE.exists():
        print(
            f"Файл сессии не найден: {config.STATE_FILE}. "
            "Сначала выполните: python scripts/init_state.py",
            file=sys.stderr,
        )
        return 1

    out_path = args.out
    if out_path is None:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_path = ROOT / "docs" / "dumps" / f"modal_{stamp}.html"

    storage_state = None if config.CDP_URL else config.STATE_FILE
    with browser_context(
        headless=bool(args.headless), storage_state=storage_state
    ) as (_context, page):
        page.goto(BASE_URL, wait_until="domcontentloaded")
        close_popups(page)
        ensure_address(page)
        if cart_is_empty(page):
            add_first_piece_product(page)

        status = open_green_modal(page)
        if status == "empty":
            print("Зелёных ценников сейчас нет", file=sys.stderr)
            items = []
            modal_html = page.locator(GREEN_EMPTY).first.inner_html()
        elif status == "slider":
            items = parse_green_slider(page)
            slider = page.locator(
                ".js-order-form-green-labels-slider-wrp"
            ).first
            modal_html = slider.inner_html()
        else:
            items = parse_green_prices(page)
            modal = page.locator(".VV_StandartModal__Inner").first
            modal_html = modal.inner_html()

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(modal_html, encoding="utf-8")

    print(json.dumps(items, ensure_ascii=False, indent=2))
    print(f"\nHTML модалки сохранён: {out_path}", file=sys.stderr)
    if not items:
        print("Товары не найдены — проверьте селекторы в docs/SELECTORS.md", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
