"""Scraper de precios para Mercado Libre México (mercadolibre.com.mx)."""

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
    ScraperError,
    fetch_html,
    parse_price,
)

logger = logging.getLogger(__name__)

MELI_API_BASE = "https://api.mercadolibre.com"
MELI_PRODUCT_PATTERN = re.compile(r"/p/(MLM\d+)", re.I)
MELI_ITEM_PATTERN = re.compile(r"(MLM-?\d+)", re.I)


class _MeliUnauthorizedError(ScraperError):
    """Error interno para detectar token OAuth vencido (HTTP 401)."""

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


def extract_mercadolibre_id(url: str) -> tuple[str | None, str | None]:
    """Extrae el tipo ('product' o 'item') e ID MLM desde una URL de Mercado Libre."""
    product_match = MELI_PRODUCT_PATTERN.search(url)
    if product_match:
        return "product", product_match.group(1).upper()

    item_match = MELI_ITEM_PATTERN.search(url)
    if item_match:
        return "item", item_match.group(1).replace("-", "").upper()

    return None, None


def refresh_mercadolibre_token(
    client_id: str,
    client_secret: str,
    refresh_token: str,
    timeout: int = 15,
) -> str:
    """Solicita un nuevo access_token usando el refresh_token de Mercado Libre OAuth."""
    payload = {
        "grant_type": "refresh_token",
        "client_id": client_id,
        "client_secret": client_secret,
        "refresh_token": refresh_token,
    }
    try:
        response = requests.post(
            f"{MELI_API_BASE}/oauth/token",
            data=payload,
            headers={"Accept": "application/json"},
            timeout=timeout,
        )
    except requests.Timeout as exc:
        raise ScraperError(
            f"Tiempo de espera agotado ({timeout}s) al refrescar token de Mercado Libre"
        ) from exc
    except requests.RequestException as exc:
        raise ScraperError(
            f"Error de red al refrescar token de Mercado Libre: {exc}"
        ) from exc

    if response.status_code != 200:
        raise ScraperError(
            f"No se pudo refrescar el token de Mercado Libre (HTTP {response.status_code})"
        )

    try:
        data = response.json()
    except ValueError as exc:
        raise ScraperError(
            "Respuesta inválida (no JSON) al refrescar token de Mercado Libre"
        ) from exc

    new_token = str(data.get("access_token", "")).strip()
    if not new_token:
        raise ScraperError("Mercado Libre OAuth no devolvió access_token")

    return new_token


def _meli_api_get(path: str, access_token: str, timeout: int = 15) -> Any:
    """Realiza una consulta GET autenticada a api.mercadolibre.com."""
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Accept": "application/json",
    }
    try:
        response = requests.get(f"{MELI_API_BASE}{path}", headers=headers, timeout=timeout)
    except requests.Timeout as exc:
        raise ScraperError(
            f"Tiempo de espera agotado ({timeout}s) al consultar Mercado Libre API"
        ) from exc
    except requests.RequestException as exc:
        raise ScraperError(f"Error de red al consultar Mercado Libre API: {exc}") from exc

    if response.status_code == 401:
        raise _MeliUnauthorizedError("Token de Mercado Libre inválido o vencido (HTTP 401)")

    if response.status_code >= 400:
        raise ScraperError(f"Mercado Libre API respondió con HTTP {response.status_code}")

    try:
        return response.json()
    except ValueError as exc:
        raise ScraperError("Respuesta inválida (no JSON) de Mercado Libre API") from exc


def get_mercadolibre_price_via_api(
    kind: str,
    ml_id: str,
    access_token: str,
    timeout: int = 15,
) -> float:
    """Obtiene el precio en MXN desde la API oficial de Mercado Libre."""
    if kind == "item":
        data = _meli_api_get(f"/items/{ml_id}", access_token, timeout=timeout)
        price = parse_price(data.get("price") if isinstance(data, dict) else None)
        if price is not None:
            return price
        raise PriceNotFoundError(f"La API de Mercado Libre no devolvió precio para {ml_id}")

    # Catálogo (/products/{ml_id})
    product_data = _meli_api_get(f"/products/{ml_id}", access_token, timeout=timeout)
    if isinstance(product_data, dict):
        winner = product_data.get("buy_box_winner")
        if isinstance(winner, dict):
            price = parse_price(winner.get("price"))
            if price is not None:
                return price

    items_data = _meli_api_get(f"/products/{ml_id}/items", access_token, timeout=timeout)
    results = items_data.get("results") if isinstance(items_data, dict) else None
    valid_prices: list[float] = []
    if isinstance(results, list):
        for entry in results:
            if isinstance(entry, dict):
                price = parse_price(entry.get("price"))
                if price is not None:
                    valid_prices.append(price)

    if valid_prices:
        return min(valid_prices)

    raise PriceNotFoundError(
        f"Producto {ml_id} sin ofertas activas en la API de Mercado Libre"
    )


def get_mercadolibre_price(
    url: str,
    timeout: int = 15,
    item_id: str | None = None,
) -> float:
    """Obtiene el precio en Mercado Libre México vía API OAuth (si hay credenciales) o HTML."""
    access_token = os.getenv("MELI_ACCESS_TOKEN", "").strip()
    client_id = os.getenv("MELI_CLIENT_ID", "").strip()
    client_secret = os.getenv("MELI_CLIENT_SECRET", "").strip()
    refresh_token = os.getenv("MELI_REFRESH_TOKEN", "").strip()
    can_refresh = bool(client_id and client_secret and refresh_token)

    if access_token or can_refresh:
        if item_id:
            kind, ml_id = "item", item_id.replace("-", "").strip().upper()
        else:
            kind, ml_id = extract_mercadolibre_id(url)

        if kind and ml_id:
            logger.info("Consultando Mercado Libre vía API oficial (%s %s).", kind, ml_id)
            token = access_token
            if not token:
                token = refresh_mercadolibre_token(
                    client_id, client_secret, refresh_token, timeout=timeout
                )
            try:
                return get_mercadolibre_price_via_api(kind, ml_id, token, timeout=timeout)
            except _MeliUnauthorizedError:
                if not can_refresh:
                    raise
                logger.info("Token de Mercado Libre vencido; intentando refrescar...")
                new_token = refresh_mercadolibre_token(
                    client_id, client_secret, refresh_token, timeout=timeout
                )
                return get_mercadolibre_price_via_api(kind, ml_id, new_token, timeout=timeout)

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
