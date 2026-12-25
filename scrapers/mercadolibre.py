"""Scraper de precios para Mercado Libre México (mercadolibre.com.mx)."""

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

MAIN_PRICE_CONTAINERS = (
    ".ui-pdp-price__second-line",
    ".ui-pdp-price__main-container",
    "#price",
)


def is_mercadolibre_blocked(html: str, status_code: int = 200) -> bool:
    """Detecta respuestas de bloqueo, verificación o reto antibots en Mercado Libre."""
    if status_code in (403, 429):
        return True

    lowered = html.lower()
    if "suspicious traffic" in lowered or "account-verification" in lowered:
        return True

    # Evita falsos positivos buscando 'captcha' dentro de formularios de reto reales.
    if "captcha" in lowered and (
        "g-recaptcha" in lowered
        or "h-captcha" in lowered
        or "challenge" in lowered
        or "verify" in lowered
    ):
        return True

    return False


def _extract_andes_price(amount_el: Tag) -> float | None:
    """Extrae el monto de un componente .andes-money-amount (fracción + centavos)."""
    fraction_el = amount_el.select_one(".andes-money-amount__fraction")
    if not fraction_el:
        return None

    fraction_text = fraction_el.get_text(strip=True)
    if not fraction_text:
        return None

    cents_el = amount_el.select_one(".andes-money-amount__cents")
    if cents_el:
        cents_text = re.sub(r"\D", "", cents_el.get_text(strip=True))
        if cents_text:
            return parse_price(f"{fraction_text}.{cents_text}")

    return parse_price(fraction_text)


def _is_inside_installments(tag: Tag) -> bool:
    """Verifica si un elemento de precio corresponde a mensualidades o subtítulos."""
    for parent in tag.parents:
        if not isinstance(parent, Tag):
            continue
        classes = parent.get("class") or []
        if "ui-pdp-price__subtitles" in classes or "ui-pdp-price__payments-link" in classes:
            return True
    return False


def _extract_from_offers(offers: Any) -> float | None:
    """Extrae un precio válido de un nodo `offers` en JSON-LD."""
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
    """Busca el precio de un Product en bloques <script type='application/ld+json'>."""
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
            item_type = str(item.get("@type", "")).lower()
            if item_type == "product" or "offers" in item:
                price = _extract_from_offers(item.get("offers"))
                if price is not None:
                    return price
    return None


def extract_mercadolibre_price(html: str) -> float:
    """Extrae el precio principal de una página de producto de Mercado Libre México."""
    if is_mercadolibre_blocked(html):
        raise CaptchaBlockedError(
            "Mercado Libre devolvió una página de verificación o bloqueo antibots."
        )

    soup = BeautifulSoup(html, "html.parser")

    # 1. Contenedores principales de precio (evita precios tachados y mensualidades).
    for container_selector in MAIN_PRICE_CONTAINERS:
        container = soup.select_one(container_selector)
        if not container:
            continue

        meta_el = container.select_one('meta[itemprop="price"]')
        if meta_el and meta_el.get("content"):
            price = parse_price(str(meta_el.get("content")))
            if price is not None:
                return price

        for amount_el in container.select(
            ".andes-money-amount:not(.andes-money-amount--previous)"
        ):
            if _is_inside_installments(amount_el):
                continue
            price = _extract_andes_price(amount_el)
            if price is not None:
                return price

    # 2. Metatag global itemprop="price".
    for meta_el in soup.select('meta[itemprop="price"]'):
        content = meta_el.get("content")
        if content:
            price = parse_price(str(content))
            if price is not None:
                return price

    # 3. Datos estructurados JSON-LD.
    ld_price = _extract_from_json_ld(soup)
    if ld_price is not None:
        return ld_price

    # 4. Respaldos generales de componentes Andes.
    for selector in (
        ".ui-pdp-price__part .andes-money-amount:not(.andes-money-amount--previous)",
        ".andes-money-amount:not(.andes-money-amount--previous)",
    ):
        for amount_el in soup.select(selector):
            if _is_inside_installments(amount_el):
                continue
            price = _extract_andes_price(amount_el)
            if price is not None:
                return price

    raise PriceNotFoundError(
        "No se encontró un selector de precio válido en el HTML de Mercado Libre."
    )


def get_mercadolibre_price(url: str, timeout: int = 15) -> float:
    """Descarga una página de Mercado Libre México y retorna el precio actual en MXN."""
    status_code, html = fetch_html(
        url,
        timeout=timeout,
        extra_headers={"Referer": "https://www.mercadolibre.com.mx/"},
    )

    if is_mercadolibre_blocked(html, status_code):
        raise CaptchaBlockedError(
            f"Mercado Libre bloqueó la solicitud o pidió verificación (HTTP {status_code})."
        )

    if status_code >= 400:
        raise ScraperError(f"Mercado Libre respondió con HTTP {status_code}.")

    return extract_mercadolibre_price(html)
