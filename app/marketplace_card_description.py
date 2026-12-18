"""Отправка описания карточки каталога на маркетплейсы."""

from __future__ import annotations

from typing import Any

MARKETPLACES: tuple[tuple[str, str], ...] = (
    ("wildberries", "Wildberries"),
    ("ozon", "Ozon"),
    ("yandex", "Яндекс Маркет"),
)
_TITLES = dict(MARKETPLACES)
_ALIASES = {
    "wb": "wildberries",
    "wildberries": "wildberries",
    "ozon": "ozon",
    "yandex": "yandex",
    "yandex_market": "yandex",
    "ym": "yandex",
}


def normalize_marketplace_targets(raw: object) -> list[str]:
    if raw == "all":
        return [key for key, _title in MARKETPLACES]
    if not isinstance(raw, list) or not raw:
        raise ValueError("Укажите маркетплейс")
    targets: list[str] = []
    for item in raw:
        key = _ALIASES.get(str(item or "").strip().lower())
        if not key:
            raise ValueError("Неизвестный маркетплейс")
        if key not in targets:
            targets.append(key)
    if not targets:
        raise ValueError("Укажите маркетплейс")
    return targets


def push_description(
    *,
    sku: str,
    description: str,
    marketplaces: list[str],
    adapters: dict[str, Any],
) -> list[dict[str, Any]]:
    article = str(sku or "").strip()
    if not article:
        raise ValueError("У товара нет артикула")
    results: list[dict[str, Any]] = []
    for key in marketplaces:
        title = _TITLES.get(key, key)
        adapter = adapters.get(key)
        try:
            if adapter is None or not adapter.is_configured():
                raise ValueError(f"{title} не настроен")
            if key == "wildberries":
                detail = adapter.update_card_description(article, description)
            else:
                detail = adapter.update_offer_description(article, description)
            results.append(
                {
                    "marketplace": key,
                    "title": title,
                    "ok": True,
                    "detail": str(detail or "Описание обновлено"),
                }
            )
        except Exception as exc:  # noqa: BLE001 — отдаём текст площадки в карточку
            results.append(
                {
                    "marketplace": key,
                    "title": title,
                    "ok": False,
                    "detail": str(exc) or f"{title}: не удалось обновить описание",
                }
            )
    return results
