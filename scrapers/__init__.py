"""Paquete de scrapers para tiendas de perfumes en México."""

from __future__ import annotations

from typing import Any

from scrapers.amazon import get_amazon_price
from scrapers.base import (
    CaptchaBlockedError,
    PriceNotFoundError,
    ScraperError,
    parse_price,
)
from scrapers.mercadolibre import get_mercadolibre_price
from scrapers.official import get_official_price


def get_price(
    tienda: str,
    url: str,
    timeout: int = 15,
    product: dict[str, Any] | None = None,
) -> float:
    """Obtiene el precio actual delegando al scraper o API correspondiente."""
    normalized_store = tienda.strip().lower()
    extra = product or {}

    if normalized_store == "amazon":
        return get_amazon_price(
            url,
            timeout=timeout,
            asin=extra.get("asin"),
        )
    if normalized_store == "mercadolibre":
        return get_mercadolibre_price(
            url,
            timeout=timeout,
            item_id=extra.get("item_id"),
        )
    if normalized_store in ("oficial", "web"):
        return get_official_price(
            url,
            timeout=timeout,
            selector=extra.get("selector"),
            variant=extra.get("variant"),
        )
    raise ValueError(
        f"Tienda no soportada: '{tienda}'. Usa 'amazon', 'mercadolibre', 'oficial' o 'web'."
    )


__all__ = [
    "CaptchaBlockedError",
    "PriceNotFoundError",
    "ScraperError",
    "get_amazon_price",
    "get_mercadolibre_price",
    "get_official_price",
    "get_price",
    "parse_price",
]
