"""Scraper de precios para Amazon México (amazon.com.mx)."""

from __future__ import annotations

import json
import logging
import os
import re
from typing import Any

import requests
from bs4 import BeautifulSoup, Tag

from scrapers.base import (
    CaptchaBlockedError,
    PriceNotFoundError,
    PriceResult,
    ScraperError,
    fetch_html,
    parse_price,
)

logger = logging.getLogger(__name__)

KEEPA_PRODUCT_ENDPOINT = "https://api.keepa.com/product"
KEEPA_DOMAIN_MX = 11  # amazon.com.mx
ASIN_PATTERN = re.compile(r"/(?:dp|gp/product|gp/aw/d)/([A-Z0-9]{10})(?:[/?#]|$)", re.I)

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


def extract_amazon_asin(url: str) -> str | None:
    """Extrae el ASIN de 10 caracteres desde una URL de Amazon."""
    match = ASIN_PATTERN.search(url)
    return match.group(1).upper() if match else None


AMAZON_MX_SELLER_ID = "AVDBXBAVVSXLQ"

SELLER_SELECTORS = (
    "#sellerProfileTriggerId",
    '[offer-display-feature-name="desktop-merchant-info"] .offer-display-feature-text-message',
    "#merchantInfoFeature_feature_div .offer-display-feature-text-message",
    "#tabular-buybox-truncate-1 .tabular-buybox-text",
    "#merchant-info",
)


def _clean_amazon_seller(raw_text: str) -> str | None:
    """Limpia prefijos comunes de buybox preservando 'Amazon México' / 'Amazon.com.mx'."""
    text = re.sub(r"\s+", " ", raw_text).strip()
    if not text:
        return None

    # Si dice explícitamente vendido y enviado por Amazon México, conservarlo claro.
    if re.search(r"(?i)vendido.*por\s+amazon", text) or re.search(
        r"(?i)ships from and sold by\s+amazon", text
    ):
        return "Amazon México"

    match = re.search(
        r"(?i)(?:vendido\s+y\s+enviado\s+por|vendido\s+por|sold\s+by)\s+([^.|;\n]+)",
        text,
    )
    if match:
        text = match.group(1).strip()

    text = re.sub(r"(?i)\s+y\s+enviado\s+por\s+.*$", "", text)
    text = re.sub(r"(?i)\s+fulfilled\s+by\s+.*$", "", text)
    text = text.strip(" .,:;-")
    return text or None


def extract_amazon_seller(html: str) -> str | None:
    """Extrae el nombre del vendedor del buybox de Amazon México."""
    if is_amazon_captcha(html):
        return None

    soup = BeautifulSoup(html, "html.parser")
    for selector in SELLER_SELECTORS:
        el = soup.select_one(selector)
        if not el:
            continue
        cleaned = _clean_amazon_seller(el.get_text(" ", strip=True))
        if cleaned:
            return cleaned
    return None


def _get_amazon_offer_via_keepa(
    asin: str,
    api_key: str,
    timeout: int = 15,
) -> PriceResult:
    """Obtiene precio y vendedor (si aplica) en Amazon México vía Keepa API (domain=11)."""
    params = {
        "key": api_key,
        "domain": KEEPA_DOMAIN_MX,
        "asin": asin,
        "stats": 1,
    }
    try:
        response = requests.get(KEEPA_PRODUCT_ENDPOINT, params=params, timeout=timeout)
    except requests.Timeout as exc:
        raise ScraperError(
            f"Tiempo de espera agotado ({timeout}s) al consultar Keepa API para {asin}"
        ) from exc
    except requests.RequestException as exc:
        raise ScraperError(f"Error de red al consultar Keepa API para {asin}: {exc}") from exc

    if response.status_code >= 400:
        raise ScraperError(f"Keepa API respondió con HTTP {response.status_code}")

    try:
        data = response.json()
    except ValueError as exc:
        raise ScraperError("Respuesta inválida (no JSON) de Keepa API") from exc

    if data.get("error"):
        error_msg = data["error"]
        if isinstance(error_msg, dict):
            error_msg = error_msg.get("message") or str(error_msg)
        raise ScraperError(f"Error de Keepa API: {error_msg}")

    products = data.get("products")
    if not isinstance(products, list) or not products:
        raise PriceNotFoundError(
            f"Keepa no devolvió datos para el ASIN {asin} en Amazon México"
        )

    product_data = products[0]
    stats = product_data.get("stats") or {}
    current = stats.get("current") or []
    buy_box_seller_id = str(product_data.get("buyBoxSellerId") or "").strip()

    # Prioridad: 18 = Buy Box, 0 = vendido por Amazon, 1 = nuevo (marketplace).
    for idx in (18, 0, 1):
        if idx < len(current):
            value = current[idx]
            if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
                price = round(float(value) / 100.0, 2)
                seller: str | None = None
                if idx == 0 or (idx == 18 and buy_box_seller_id == AMAZON_MX_SELLER_ID):
                    seller = "Amazon México"
                return PriceResult(price=price, seller=seller)

    raise PriceNotFoundError(
        f"Producto {asin} agotado o sin precio activo en Amazon México (Keepa)"
    )


def get_amazon_price_via_keepa(
    asin: str,
    api_key: str,
    timeout: int = 15,
) -> float:
    """Obtiene el precio actual en Amazon México usando Keepa API (domain=11)."""
    return _get_amazon_offer_via_keepa(asin, api_key, timeout=timeout).price


def get_amazon_offer(
    url: str,
    timeout: int = 15,
    asin: str | None = None,
) -> PriceResult:
    """Obtiene precio y vendedor en Amazon México vía Keepa API (si está configurada) o HTML."""
    api_key = os.getenv("KEEPA_API_KEY", "").strip()
    if api_key:
        resolved_asin = (asin or extract_amazon_asin(url) or "").strip().upper()
        if resolved_asin:
            logger.info("Consultando Amazon México vía Keepa API (ASIN %s).", resolved_asin)
            # Delegar en get_amazon_price_via_keepa si se parchea en pruebas.
            return _get_amazon_offer_via_keepa(resolved_asin, api_key, timeout=timeout)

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

    return PriceResult(
        price=extract_amazon_price(html),
        seller=extract_amazon_seller(html),
    )


def get_amazon_price(
    url: str,
    timeout: int = 15,
    asin: str | None = None,
) -> float:
    """Obtiene el precio en Amazon México vía Keepa API (si está configurada) o HTML."""
    api_key = os.getenv("KEEPA_API_KEY", "").strip()
    if api_key:
        resolved_asin = (asin or extract_amazon_asin(url) or "").strip().upper()
        if resolved_asin:
            logger.info("Consultando Amazon México vía Keepa API (ASIN %s).", resolved_asin)
            return get_amazon_price_via_keepa(resolved_asin, api_key, timeout=timeout)
    return get_amazon_offer(url, timeout=timeout, asin=asin).price
