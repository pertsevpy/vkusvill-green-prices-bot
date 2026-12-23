#!/usr/bin/env python3
"""Экспорт storage_state из уже работающего Chrome (CDP).

Нужен, когда свежий Playwright-браузер получает от QRATOR 403 и не может
создать полноценную сессию через scripts/init_state.py. Скрипт подключается
к Chrome по CDP_URL, берёт его текущие cookies/localStorage и сохраняет
state.json для Playwright-режима. Внешний Chrome не закрывается.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src import config  # noqa: E402
from src.parser import ADDRESS_BUTTON, BASE_URL, browser_context  # noqa: E402


def _looks_blocked(page) -> bool:
    title = page.title()
    body = page.evaluate("document.body ? document.body.innerText : ''")
    return "403" in title or "Доступ к сайту" in body


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Экспортировать сессию из Chrome по CDP в state.json.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=config.STATE_FILE,
        help="куда сохранить storage_state (по умолчанию STATE_FILE)",
    )
    args = parser.parse_args(argv)

    if not config.CDP_URL:
        print(
            "CDP_URL не задан. Для экспорта нужен запущенный Chrome с CDP "
            "(см. CDP-режим в README/docs).",
            file=sys.stderr,
        )
        return 1

    output = args.output
    if not output.is_absolute():
        output = ROOT / output
    output = output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    tmp = output.with_name(output.name + ".tmp")

    try:
        with browser_context(cdp_url=config.CDP_URL) as (context, page):
            page.goto(BASE_URL + "/", wait_until="domcontentloaded", timeout=60_000)
            page.wait_for_timeout(5_000)
            if _looks_blocked(page) or page.locator(ADDRESS_BUTTON).count() == 0:
                print(
                    "Chrome не показывает рабочую страницу VkusVill "
                    "(возможно, блокировка QRATOR). Проверьте сайт в этом Chrome.",
                    file=sys.stderr,
                )
                return 1
            context.storage_state(path=str(tmp))

        data = json.loads(tmp.read_text(encoding="utf-8"))
        cookies = data.get("cookies", [])
        origins = data.get("origins", [])
        os.replace(tmp, output)
        output.chmod(0o600)
    except Exception as exc:  # noqa: BLE001
        print(f"Не удалось экспортировать сессию: {exc}", file=sys.stderr)
        try:
            tmp.unlink()
        except OSError:
            pass
        return 1

    print(f"Сессия сохранена: {output}")
    print(
        f"Cookies: {len(cookies)}, origins: {len(origins)}, "
        f"bytes: {output.stat().st_size}"
    )
    if len(cookies) <= 1:
        print(
            "Предупреждение: cookies слишком мало. Возможно, Chrome ещё не "
            "прошёл QRATOR или сессия неполная.",
            file=sys.stderr,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
