"""Paquete de scrapers para tiendas de perfumes en México."""

from __future__ import annotations

from typing import Any

from scrapers.amazon import get_amazon_offer, get_amazon_price
from scrapers.base import (
    CaptchaBlockedError,
    PriceNotFoundError,
    PriceResult,
    ScraperError,
    parse_price,
)
from scrapers.mercadolibre import get_mercadolibre_offer, get_mercadolibre_price
from scrapers.official import get_official_offer, get_official_price


def get_offer(
    tienda: str,
    url: str,
    timeout: int = 15,
    product: dict[str, Any] | None = None,
) -> PriceResult:
    """Obtiene precio y vendedor delegando al scraper o API correspondiente."""
    normalized_store = tienda.strip().lower()
    extra = product or {}

    if normalized_store == "amazon":
        return get_amazon_offer(
            url,
            timeout=timeout,
            asin=extra.get("asin"),
        )
    if normalized_store == "mercadolibre":
        return get_mercadolibre_offer(
            url,
            timeout=timeout,
            item_id=extra.get("item_id"),
        )
    if normalized_store in ("oficial", "web"):
        return get_official_offer(
            url,
            timeout=timeout,
            selector=extra.get("selector"),
            variant=extra.get("variant"),
            store_name=extra.get("tienda_nombre"),
        )
    raise ValueError(
        f"Tienda no soportada: '{tienda}'. Usa 'amazon', 'mercadolibre', 'oficial' o 'web'."
    )


def get_price(
    tienda: str,
    url: str,
    timeout: int = 15,
    product: dict[str, Any] | None = None,
) -> float:
    """Obtiene únicamente el precio actual (compatibilidad con llamadas simples)."""
    return get_offer(tienda, url, timeout=timeout, product=product).price


__all__ = [
    "CaptchaBlockedError",
    "PriceNotFoundError",
    "PriceResult",
    "ScraperError",
    "get_amazon_offer",
    "get_amazon_price",
    "get_mercadolibre_offer",
    "get_mercadolibre_price",
    "get_offer",
    "get_official_offer",
    "get_official_price",
    "get_price",
    "parse_price",
]
