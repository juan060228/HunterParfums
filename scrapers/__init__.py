"""Paquete de scrapers para tiendas de perfumes en México."""

from scrapers.amazon import get_amazon_price
from scrapers.base import (
    CaptchaBlockedError,
    PriceNotFoundError,
    ScraperError,
    parse_price,
)
from scrapers.mercadolibre import get_mercadolibre_price


def get_price(tienda: str, url: str, timeout: int = 15) -> float:
    """Obtiene el precio actual delegando al scraper correspondiente."""
    normalized_store = tienda.strip().lower()
    if normalized_store == "amazon":
        return get_amazon_price(url, timeout=timeout)
    if normalized_store == "mercadolibre":
        return get_mercadolibre_price(url, timeout=timeout)
    raise ValueError(
        f"Tienda no soportada: '{tienda}'. Usa 'amazon' o 'mercadolibre'."
    )


__all__ = [
    "CaptchaBlockedError",
    "PriceNotFoundError",
    "ScraperError",
    "get_amazon_price",
    "get_mercadolibre_price",
    "get_price",
    "parse_price",
]
