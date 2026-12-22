"""Снимок зелёных ценников, его хранение и diff с предыдущим запуском."""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path

from src import config
from src.parser import parse_price

logger = logging.getLogger(__name__)


def _items_path(path: Path | str | None) -> Path:
    return Path(path) if path is not None else config.ITEMS_FILE


def _as_mapping(data: object) -> dict[str, dict]:
    """Привести снимок к dict id → item (поддерживает старый формат-список)."""
    if isinstance(data, list):
        return {
            str(item["id"]): item
            for item in data
            if isinstance(item, dict) and "id" in item
        }
    if isinstance(data, dict):
        return {
            str(key): value
            for key, value in data.items()
            if isinstance(value, dict)
        }
    return {}


def load_last(path: Path | str | None = None) -> dict[str, dict]:
    """Загрузить последний снимок. Отсутствующий/битый файл → пустой dict."""
    items_path = _items_path(path)
    if not items_path.exists():
        return {}

    try:
        with items_path.open(encoding="utf-8") as file:
            data = json.load(file)
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Не удалось прочитать снимок %s: %s", items_path, exc)
        return {}

    if isinstance(data, list):
        logger.info("Снимок %s в старом формате — мигрируем список в dict", items_path)
    return _as_mapping(data)


def _normalize_item(item: dict) -> dict:
    """В снимке цены хранятся числами, id — строкой."""
    normalized = dict(item)
    normalized["id"] = str(normalized.get("id", ""))
    normalized["price"] = parse_price(normalized.get("price"))
    if "old_price" in normalized:
        normalized["old_price"] = parse_price(normalized.get("old_price"))
    if "rating" in normalized:
        normalized["rating"] = str(normalized.get("rating") or "").strip()
    return normalized


def save_last(items: list[dict], path: Path | str | None = None) -> None:
    """Атомарно сохранить снимок в JSON в формате id → item."""
    items_path = _items_path(path)
    snapshot: dict[str, dict] = {}
    for item in items:
        normalized = _normalize_item(item)
        item_id = normalized.get("id", "")
        if item_id:
            snapshot[item_id] = normalized

    items_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = items_path.with_name(items_path.name + ".tmp")
    try:
        with tmp_path.open("w", encoding="utf-8") as file:
            json.dump(snapshot, file, ensure_ascii=False, indent=2)
            file.write("\n")
        os.replace(tmp_path, items_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def diff_items(
    current: list[dict],
    previous: dict[str, dict] | list[dict],
    min_drop_pct: float | None = None,
) -> tuple[list[dict], list[dict]]:
    """Вернуть (новые товары, снижения цены относительно предыдущего снимка)."""
    if min_drop_pct is None:
        min_drop_pct = config.MIN_DROP_PCT

    previous_map = _as_mapping(previous)
    new_items: list[dict] = []
    price_drops: list[dict] = []

    for item in current:
        item_id = str(item.get("id", ""))
        if not item_id:
            continue

        current_price = parse_price(item.get("price"))
        if item_id not in previous_map:
            new_items.append(item)
            continue

        previous_item = previous_map[item_id]
        previous_price = parse_price(previous_item.get("price"))
        if not current_price or not previous_price or current_price >= previous_price:
            continue

        drop_pct = (previous_price - current_price) / previous_price * 100
        if drop_pct < min_drop_pct:
            continue

        drop = dict(item)
        drop["price_changed_from"] = previous_price
        drop["drop_pct"] = round(drop_pct, 1)
        price_drops.append(drop)

    return new_items, price_drops
