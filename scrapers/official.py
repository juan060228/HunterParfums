"""Scraper genérico para tiendas oficiales y perfumerías web confiables."""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import urlsplit

import requests
from bs4 import BeautifulSoup, Tag

from scrapers.base import (
    CaptchaBlockedError,
    PriceNotFoundError,
    PriceResult,
    ScraperError,
    fetch_html,
    get_browser_headers,
    parse_price,
)

STRIKETHROUGH_CLASS_MARKERS = (
    "compare",
    "previous",
    "old-price",
    "line-through",
)

SEMANTIC_PRICE_SELECTORS = (
    '[itemprop="price"]',
    ".price-item--sale",
    ".price-item--regular",
    ".product-price",
    ".price--main",
    ".current-price",
    ".sales .value",
)

META_PRICE_SELECTORS = (
    'meta[property="product:price:amount"]',
    'meta[property="og:price:amount"]',
    'meta[itemprop="price"]',
    'meta[name="twitter:data1"]',
)


def _try_shopify_json(
    url: str,
    timeout: int = 15,
    variant: str | None = None,
) -> float | None:
    """Intenta leer el precio desde el endpoint JSON público de Shopify (/products/<slug>.json)."""
    parsed = urlsplit(url)
    if "/products/" not in parsed.path:
        return None

    json_path = f"{parsed.path.rstrip('/')}.json"
    json_url = f"{parsed.scheme}://{parsed.netloc}{json_path}"
    headers = {**get_browser_headers(), "Accept": "application/json"}

    try:
        response = requests.get(json_url, headers=headers, timeout=timeout)
    except requests.RequestException:
        return None

    if response.status_code != 200:
        return None

    try:
        data = response.json()
    except ValueError:
        return None

    product = data.get("product")
    if not isinstance(product, dict):
        return None

    variants = product.get("variants")
    if not isinstance(variants, list) or not variants:
        return None

    selected: dict[str, Any] | None = None
    if variant:
        needle = variant.strip().lower()
        for item in variants:
            if isinstance(item, dict) and needle in str(item.get("title", "")).lower():
                selected = item
                break

    if selected is None:
        for item in variants:
            if isinstance(item, dict) and item.get("available") is not False:
                selected = item
                break

    if selected is None and isinstance(variants[0], dict):
        selected = variants[0]

    if not selected:
        return None

    return parse_price(selected.get("price"))


def _iter_json_ld_objects(data: Any):
    """Recorre recursivamente objetos dict en estructuras JSON-LD (incluyendo @graph)."""
    if isinstance(data, dict):
        yield data
        graph = data.get("@graph")
        if isinstance(graph, list):
            for node in graph:
                yield from _iter_json_ld_objects(node)
    elif isinstance(data, list):
        for item in data:
            yield from _iter_json_ld_objects(item)


def _extract_from_offers(offers: Any) -> float | None:
    """Extrae un precio válido de un nodo `offers` (dict o list) en Schema.org."""
    if isinstance(offers, dict):
        for key in ("price", "lowPrice"):
            price = parse_price(offers.get(key))
            if price is not None:
                return price
        spec = offers.get("priceSpecification")
        if isinstance(spec, dict):
            price = parse_price(spec.get("price"))
            if price is not None:
                return price
        elif isinstance(spec, list):
            for item in spec:
                if isinstance(item, dict):
                    price = parse_price(item.get("price"))
                    if price is not None:
                        return price
    elif isinstance(offers, list):
        for offer in offers:
            price = _extract_from_offers(offer)
            if price is not None:
                return price
    return None


def _is_product_node(node: dict[str, Any]) -> bool:
    """Determina si un nodo JSON-LD representa un producto."""
    node_type = node.get("@type")
    if isinstance(node_type, str) and node_type.lower() == "product":
        return True
    if isinstance(node_type, list) and any(
        isinstance(t, str) and t.lower() == "product" for t in node_type
    ):
        return True
    return "offers" in node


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

        for node in _iter_json_ld_objects(data):
            if _is_product_node(node):
                price = _extract_from_offers(node.get("offers"))
                if price is not None:
                    return price
    return None


def _is_strikethrough(tag: Tag) -> bool:
    """Detecta si un elemento o sus padres corresponden a un precio tachado/anterior."""
    for node in (tag, *tag.parents):
        if not isinstance(node, Tag):
            continue
        if node.name in ("del", "s"):
            return True
        classes = " ".join(node.get("class") or []).lower()
        if any(marker in classes for marker in STRIKETHROUGH_CLASS_MARKERS):
            return True
    return False


def _extract_element_price(element: Tag) -> float | None:
    """Extrae un precio desde atributo `content` o texto visible del elemento."""
    content = element.get("content")
    if content:
        price = parse_price(str(content))
        if price is not None:
            return price
    return parse_price(element.get_text(" ", strip=True))


def extract_official_price(html: str, selector: str | None = None) -> float:
    """Extrae el precio desde el HTML de una tienda oficial o perfumería confiable."""
    soup = BeautifulSoup(html, "html.parser")

    # 1. Selector CSS personalizado (si el producto define uno).
    if selector:
        for el in soup.select(selector):
            price = _extract_element_price(el)
            if price is not None:
                return price

    # 2. Datos estructurados Schema.org JSON-LD (incluye @graph).
    ld_price = _extract_from_json_ld(soup)
    if ld_price is not None:
        return ld_price

    # 3. Meta tags OpenGraph / Schema.
    for meta_selector in META_PRICE_SELECTORS:
        for meta_el in soup.select(meta_selector):
            content = meta_el.get("content")
            if content:
                price = parse_price(str(content))
                if price is not None:
                    return price

    # 4. Selectores semánticos comunes (excluyendo precios tachados).
    for css_selector in SEMANTIC_PRICE_SELECTORS:
        for el in soup.select(css_selector):
            if _is_strikethrough(el):
                continue
            price = _extract_element_price(el)
            if price is not None:
                return price

    raise PriceNotFoundError("No se encontró un precio válido en la página oficial")


def get_official_price(
    url: str,
    timeout: int = 15,
    selector: str | None = None,
    variant: str | None = None,
) -> float:
    """Consulta una tienda oficial usando JSON público de Shopify (si aplica) o HTML estándar."""
    if not selector:
        shopify_price = _try_shopify_json(url, timeout=timeout, variant=variant)
        if shopify_price is not None:
            return shopify_price

    status_code, html = fetch_html(url, timeout=timeout)

    if status_code == 404:
        raise ScraperError("Producto no encontrado en la tienda (HTTP 404)")

    if status_code in (403, 429, 503):
        raise CaptchaBlockedError(
            f"La tienda devolvió bloqueo antibots (HTTP {status_code})"
        )

    if status_code >= 400:
        raise ScraperError(f"La tienda respondió con HTTP {status_code}")

    return extract_official_price(html, selector=selector)


def get_official_offer(
    url: str,
    timeout: int = 15,
    selector: str | None = None,
    variant: str | None = None,
    store_name: str | None = None,
) -> PriceResult:
    """Obtiene precio y etiqueta de tienda para una tienda oficial/confiable."""
    price = get_official_price(url, timeout=timeout, selector=selector, variant=variant)
    seller = (
        (store_name or "").strip()
        or urlsplit(url).netloc.removeprefix("www.")
        or "Tienda oficial"
    )
    return PriceResult(price=price, seller=seller)
