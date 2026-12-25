"""Scraper de precios para Amazon México (amazon.com.mx)."""

from __future__ import annotations

import json
import re
from typing import Any

from bs4 import BeautifulSoup, Tag

from scrapers.base import (
    CaptchaBlockedError,
    PriceNotFoundError,
    ScraperError,
    fetch_html,
    parse_price,
)

CAPTCHA_MARKERS = (
    "errors/validatecaptcha",
    "captchacharacters",
    "type the characters you see in this image",
    "ingresa los caracteres que ves en esta imagen",
    "escribe los caracteres que ves",
    "api-services-support@amazon.com",
    "robot check",
)

BUYBOX_CONTAINERS = (
    "#corePriceDisplay_desktop_feature_div",
    "#corePrice_feature_div",
    "#apex_desktop",
    "#desktop_buybox",
    "#buybox",
)

LEGACY_PRICE_SELECTORS = (
    "#priceblock_ourprice",
    "#priceblock_dealprice",
    "#priceblock_saleprice",
    "#price_inside_buybox",
    "#newBuyBoxPrice",
)


def is_amazon_captcha(html: str, status_code: int = 200) -> bool:
    """Detecta respuestas de CAPTCHA, verificación o bloqueo en Amazon."""
    if status_code in (403, 429, 503):
        return True
    lowered = html.lower()
    return any(marker in lowered for marker in CAPTCHA_MARKERS)


def _extract_whole_and_fraction(container: Tag) -> float | None:
    """Combina .a-price-whole y .a-price-fraction limpiando el punto decimal embebido."""
    whole_el = container.select_one(".a-price-whole")
    if not whole_el:
        return None

    whole_text = whole_el.get_text(strip=True)
    # Amazon suele incrustar <span class="a-price-decimal">.</span> dentro de .a-price-whole.
    whole_clean = re.sub(r"[.,]+$", "", whole_text).strip()
    if not whole_clean:
        return None

    fraction_el = container.select_one(".a-price-fraction")
    if fraction_el:
        fraction_text = re.sub(r"\D", "", fraction_el.get_text(strip=True))
        if fraction_text:
            return parse_price(f"{whole_clean}.{fraction_text}")

    return parse_price(whole_clean)


def _extract_price_from_element(element: Tag) -> float | None:
    """Intenta obtener el precio de un elemento usando .a-offscreen o partes whole/fraction."""
    offscreen = element.select_one("span.a-offscreen")
    if offscreen:
        price = parse_price(offscreen.get_text(strip=True))
        if price is not None:
            return price

    whole_frac = _extract_whole_and_fraction(element)
    if whole_frac is not None:
        return whole_frac

    return parse_price(element.get_text(strip=True))


def _extract_from_offers(offers: Any) -> float | None:
    """Extrae un precio válido de un nodo `offers` (dict o list) en JSON-LD."""
    if isinstance(offers, dict):
        for key in ("price", "lowPrice"):
            price = parse_price(offers.get(key))
            if price is not None:
                return price
    elif isinstance(offers, list):
        for offer in offers:
            price = _extract_from_offers(offer)
            if price is not None:
                return price
    return None


def _extract_from_json_ld(soup: BeautifulSoup) -> float | None:
    """Busca el precio en bloques <script type='application/ld+json'>."""
    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        raw = script.string or script.get_text(strip=True)
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            continue

        candidates = data if isinstance(data, list) else [data]
        for item in candidates:
            if not isinstance(item, dict):
                continue
            price = _extract_from_offers(item.get("offers"))
            if price is not None:
                return price
    return None


def extract_amazon_price(html: str) -> float:
    """Extrae el precio principal de una página de producto de Amazon México."""
    if is_amazon_captcha(html):
        raise CaptchaBlockedError(
            "Amazon devolvió una página de CAPTCHA o verificación antibots."
        )

    soup = BeautifulSoup(html, "html.parser")

    # 1. Selectores prioritarios dentro del buybox principal.
    for container_selector in BUYBOX_CONTAINERS:
        container = soup.select_one(container_selector)
        if not container:
            continue

        for selector in (".priceToPay", ".apexPriceToPay"):
            for el in container.select(selector):
                price = _extract_price_from_element(el)
                if price is not None:
                    return price

        for el in container.select("span.a-price:not(.a-text-price)"):
            price = _extract_price_from_element(el)
            if price is not None:
                return price

        for selector in LEGACY_PRICE_SELECTORS:
            el = container.select_one(selector)
            if el:
                price = parse_price(el.get_text(strip=True))
                if price is not None:
                    return price

    # 2. Selectores de respaldo a nivel de documento completo.
    for el in soup.select("span.a-price.priceToPay"):
        price = _extract_price_from_element(el)
        if price is not None:
            return price

    for el in soup.select("#corePrice_desktop span.a-price:not(.a-text-price)"):
        price = _extract_price_from_element(el)
        if price is not None:
            return price

    for selector in LEGACY_PRICE_SELECTORS:
        el = soup.select_one(selector)
        if el:
            price = parse_price(el.get_text(strip=True))
            if price is not None:
                return price

    hidden_price = soup.select_one("input#attach-base-product-price")
    if hidden_price and hidden_price.get("value"):
        price = parse_price(str(hidden_price.get("value")))
        if price is not None:
            return price

    # 3. Último respaldo: metadatos estructurados JSON-LD.
    ld_price = _extract_from_json_ld(soup)
    if ld_price is not None:
        return ld_price

    raise PriceNotFoundError(
        "No se encontró un selector de precio válido en el HTML de Amazon."
    )


def get_amazon_price(url: str, timeout: int = 15) -> float:
    """Descarga una página de Amazon México y retorna el precio actual en MXN."""
    status_code, html = fetch_html(
        url,
        timeout=timeout,
        extra_headers={"Referer": "https://www.amazon.com.mx/"},
    )

    if status_code == 404:
        raise ScraperError(
            "Producto no encontrado en Amazon (HTTP 404). "
            "Verifica que la URL exista en amazon.com.mx"
        )

    if is_amazon_captcha(html, status_code):
        raise CaptchaBlockedError(
            f"Amazon bloqueó la solicitud o devolvió CAPTCHA (HTTP {status_code})"
        )

    if status_code >= 400:
        raise ScraperError(f"Amazon respondió con HTTP {status_code}")

    return extract_amazon_price(html)
