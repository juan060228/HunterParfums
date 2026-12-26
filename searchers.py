"""Búsqueda automática de perfumes en tiendas web confiables (Don Michi 5.0)."""

from __future__ import annotations

import logging
import random
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin, urlsplit

import requests
from bs4 import BeautifulSoup, Tag

from scrapers.base import get_browser_headers, parse_price
from sellers import normalize_seller_name

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SearchMatch:
    """Resultado de búsqueda encontrado en una tienda confiable."""

    store_id: str
    store_name: str
    title: str
    price: float
    url: str
    in_stock: bool = True
    has_multiple_prices: bool = False


TRUSTED_WEB_STORES: list[dict[str, str]] = [
    {
        "id": "sohrelia",
        "nombre": "Sohrelia Perfumería",
        "dominio": "sohrelia.com",
        "plataforma": "shopify",
    },
    {
        "id": "cazanova",
        "nombre": "Cazanova Online",
        "dominio": "cazanovaonline.mx",
        "plataforma": "shopify",
    },
    {
        "id": "arome",
        "nombre": "Arome México",
        "dominio": "arome.mx",
        "plataforma": "shopify",
    },
    {
        "id": "aromica",
        "nombre": "Aromica",
        "dominio": "aromica.mx",
        "plataforma": "shopify",
    },
    {
        "id": "bellaroma",
        "nombre": "Bellaroma",
        "dominio": "bellaroma.mx",
        "plataforma": "woocommerce",
    },
    {
        "id": "amora",
        "nombre": "Amora The Beauty Market",
        "dominio": "amoramarket.com.mx",
        "plataforma": "tiendanube",
    },
    {
        "id": "starlan",
        "nombre": "Starlan Perfumes",
        "dominio": "starlanperfumes.com",
        "plataforma": "tiendanube",
    },
]

DEFAULT_EXCLUDED_TERMS = (
    "decant",
    "tester",
    "muestra",
    "vial",
    "mini",
    "miniatura",
    "miniature",
    "set",
    "estuche",
    "cofre",
    "kit",
    "desodorante",
    "deodorant",
    "after shave",
    "aftershave",
    "body spray",
    "body mist",
    "crema",
    "locion corporal",
    "gel de ducha",
    "shower gel",
    "refill",
    "recarga",
    "travel spray",
    "roll on",
    "imitacion",
    "clon",
    "contratipo",
    "duo",
)

ML_PATTERN = re.compile(r"\b(\d{1,3})\s*ml\b", re.I)


def _contains_phrase(normalized_text: str, phrase: str) -> bool:
    """Comprueba si una frase normalizada aparece con límites de palabra."""
    norm_phrase = normalize_seller_name(phrase)
    if not norm_phrase:
        return False
    pattern = rf"(?:^|\s){re.escape(norm_phrase)}(?:\s|$)"
    return bool(re.search(pattern, normalized_text))


def search_shopify_store(
    domain: str,
    store_id: str,
    store_name: str,
    query: str,
    timeout: int = 15,
) -> list[SearchMatch]:
    """Busca productos usando el endpoint público /search/suggest.json de Shopify."""
    url = f"https://{domain}/search/suggest.json"
    headers = {**get_browser_headers(), "Accept": "application/json"}
    params = {
        "q": query,
        "resources[type]": "product",
        "resources[limit]": 10,
    }
    response = requests.get(url, params=params, headers=headers, timeout=timeout)
    if response.status_code != 200:
        raise RuntimeError(f"HTTP {response.status_code} en {domain}")

    data = response.json()
    products = (
        data.get("resources", {})
        .get("results", {})
        .get("products", [])
    )
    if not isinstance(products, list):
        return []

    matches: list[SearchMatch] = []
    for item in products:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        price = parse_price(item.get("price"))
        raw_url = str(item.get("url") or "").split("?")[0].strip()
        if not title or price is None or not raw_url:
            continue

        if raw_url.startswith(("http://", "https://")):
            full_url = raw_url
        else:
            full_url = f"https://{domain}{raw_url if raw_url.startswith('/') else '/' + raw_url}"

        in_stock = item.get("available") is not False
        price_min = parse_price(item.get("price_min"))
        price_max = parse_price(item.get("price_max"))
        has_multiple_prices = bool(
            price_min is not None and price_max is not None and price_min != price_max
        )
        matches.append(
            SearchMatch(
                store_id=store_id,
                store_name=store_name,
                title=title,
                price=price,
                url=full_url,
                in_stock=in_stock,
                has_multiple_prices=has_multiple_prices,
            )
        )
    return matches


def _normalize_target_mls(raw_ml: Any) -> list[int]:
    """Normaliza `ml` (None, int o lista de ints) a una lista de enteros positivos."""
    if raw_ml is None:
        return []
    if isinstance(raw_ml, list):
        result: list[int] = []
        for entry in raw_ml:
            try:
                val = int(entry)
            except (TypeError, ValueError):
                continue
            if val > 0 and val not in result:
                result.append(val)
        return result
    try:
        val = int(raw_ml)
    except (TypeError, ValueError):
        return []
    return [val] if val > 0 else []


def resolve_shopify_ml_variant(
    match: SearchMatch,
    target_ml: int | list[int],
    timeout: int = 15,
) -> SearchMatch | None:
    """Resuelve precio y stock exacto de la variante en ml usando <url>.js en Shopify."""
    target_mls = _normalize_target_mls(target_ml)
    if not target_mls:
        return match

    js_url = f"{match.url.rstrip('/')}.js"
    headers = {**get_browser_headers(), "Accept": "application/json"}
    try:
        response = requests.get(js_url, headers=headers, timeout=timeout)
    except requests.RequestException:
        return None if match.has_multiple_prices else match

    if response.status_code != 200:
        return None if match.has_multiple_prices else match

    try:
        data = response.json()
    except ValueError:
        return None if match.has_multiple_prices else match

    variants = data.get("variants")
    if not isinstance(variants, list) or len(variants) <= 1:
        return match

    target_strs = [str(m) for m in target_mls]
    matched_variants: list[SearchMatch] = []

    for variant in variants:
        if not isinstance(variant, dict):
            continue
        v_title = str(variant.get("title") or "")
        norm_v = normalize_seller_name(v_title)
        found_mls = ML_PATTERN.findall(norm_v)
        matches_size = any(
            t in found_mls or bool(re.search(rf"\b{re.escape(t)}\b", norm_v))
            for t in target_strs
        )
        if not matches_size:
            continue

        raw_price = variant.get("price")
        try:
            price = round(float(raw_price) / 100.0, 2)
        except (TypeError, ValueError):
            continue
        if price <= 0:
            continue

        in_stock = bool(variant.get("available", True))
        matched_variants.append(
            SearchMatch(
                store_id=match.store_id,
                store_name=match.store_name,
                title=f"{match.title} ({v_title})",
                price=price,
                url=match.url,
                in_stock=in_stock,
                has_multiple_prices=False,
            )
        )

    if not matched_variants:
        return None

    in_stock_matches = [m for m in matched_variants if m.in_stock]
    if in_stock_matches:
        return min(in_stock_matches, key=lambda m: m.price)

    return matched_variants[0]


def search_woocommerce_store(
    domain: str,
    store_id: str,
    store_name: str,
    query: str,
    timeout: int = 15,
) -> list[SearchMatch]:
    """Busca productos usando la API pública Store v1 de WooCommerce."""
    url = f"https://{domain}/wp-json/wc/store/v1/products"
    headers = {**get_browser_headers(), "Accept": "application/json"}
    params = {"search": query, "per_page": 10}
    response = requests.get(url, params=params, headers=headers, timeout=timeout)
    if response.status_code != 200:
        raise RuntimeError(f"HTTP {response.status_code} en {domain}")

    products = response.json()
    if not isinstance(products, list):
        return []

    matches: list[SearchMatch] = []
    for item in products:
        if not isinstance(item, dict):
            continue
        title = str(item.get("name") or "").strip()
        permalink = str(item.get("permalink") or "").strip()
        prices = item.get("prices") if isinstance(item.get("prices"), dict) else {}
        raw_price = prices.get("price")
        if not title or not permalink or raw_price is None:
            continue

        try:
            minor_unit = int(prices.get("currency_minor_unit", 2))
            numeric_price = round(float(raw_price) / (10**minor_unit), 2)
        except (TypeError, ValueError):
            continue

        if numeric_price <= 0:
            continue

        in_stock = bool(item.get("is_in_stock", True))
        matches.append(
            SearchMatch(
                store_id=store_id,
                store_name=store_name,
                title=title,
                price=numeric_price,
                url=permalink,
                in_stock=in_stock,
            )
        )
    return matches


def _extract_tiendanube_card_title(card: Tag) -> str:
    """Extrae el título limpio de una tarjeta de producto Tiendanube."""
    name_el = card.select_one(".js-item-name, .item-name")
    if name_el:
        text = name_el.get_text(" ", strip=True)
        if text:
            return text

    link_with_title = card.select_one("a[title]")
    if link_with_title and link_with_title.get("title"):
        return str(link_with_title.get("title")).strip()

    return ""


def search_tiendanube_store(
    domain: str,
    store_id: str,
    store_name: str,
    query: str,
    timeout: int = 15,
) -> list[SearchMatch]:
    """Busca productos en tiendas Tiendanube / Nuvemshop vía HTML /search/."""
    base_url = f"https://{domain}"
    response = requests.get(
        f"{base_url}/search/",
        params={"q": query},
        headers=get_browser_headers(),
        timeout=timeout,
    )
    if response.status_code != 200:
        raise RuntimeError(f"HTTP {response.status_code} en {domain}")

    soup = BeautifulSoup(response.text, "html.parser")
    cards = soup.select(".js-item-product, [data-product-id]")
    matches: list[SearchMatch] = []
    seen_urls: set[str] = set()

    for card in cards:
        title = _extract_tiendanube_card_title(card)
        price_el = card.select_one(".js-price-display, .item-price")
        price = parse_price(price_el.get_text(" ", strip=True) if price_el else None)
        link_el = card.select_one("a[href]")
        href = str(link_el.get("href") or "").strip() if link_el else ""
        if not title or price is None or not href:
            continue

        full_url = urljoin(base_url, href).split("?")[0]
        if full_url in seen_urls:
            continue
        seen_urls.add(full_url)

        card_text = card.get_text(" ", strip=True).lower()
        has_no_stock_badge = bool(
            card.select_one(".js-item-no-stock, .label-no-stock, .item-sold-out")
        )
        out_of_stock_text = any(
            marker in card_text for marker in ("sin stock", "agotado", "no disponible")
        )
        in_stock = not (has_no_stock_badge or out_of_stock_text)

        matches.append(
            SearchMatch(
                store_id=store_id,
                store_name=store_name,
                title=title,
                price=price,
                url=full_url,
                in_stock=in_stock,
            )
        )
    return matches


def matches_wishlist_item(match: SearchMatch, item: dict[str, Any]) -> bool:
    """Valida estrictamente si un resultado coincide con el perfume deseado."""
    if not match.in_stock or match.price <= 0:
        return False

    min_price = float(item.get("precio_minimo", 400.0))
    if match.price < min_price:
        return False

    norm_title = normalize_seller_name(match.title)
    if not norm_title:
        return False

    # Exclusiones globales + específicas (decant, tester, sets, otros flankers/tamaños).
    excluded_terms = list(DEFAULT_EXCLUDED_TERMS) + list(item.get("palabras_excluidas") or [])
    for term in excluded_terms:
        if _contains_phrase(norm_title, str(term)):
            return False

    # Requisitos: cada entrada puede ser un string o una lista de sinónimos.
    for req in item.get("palabras_requeridas") or []:
        if isinstance(req, list):
            if not any(_contains_phrase(norm_title, str(syn)) for syn in req):
                return False
        else:
            if not _contains_phrase(norm_title, str(req)):
                return False

    # Verificación de mililitros para no mezclar 60ml / 100ml / 120ml / 200ml.
    target_mls = _normalize_target_mls(item.get("ml"))
    if target_mls:
        title_mls = [int(found) for found in ML_PATTERN.findall(norm_title)]
        if title_mls:
            if not any(m in target_mls for m in title_mls):
                return False
        else:
            if bool(item.get("requerir_ml_en_titulo", False)):
                return False
            norm_path = normalize_seller_name(urlsplit(match.url).path)
            path_mls = [int(found) for found in ML_PATTERN.findall(norm_path)]
            if path_mls and not any(m in target_mls for m in path_mls):
                return False

    return True


def _dispatch_store_search(
    store: dict[str, str],
    query: str,
    timeout: int = 15,
) -> list[SearchMatch]:
    """Ejecuta la búsqueda según la plataforma de la tienda."""
    platform = store["plataforma"].strip().lower()
    domain = store["dominio"].strip()
    store_id = store["id"].strip()
    store_name = store["nombre"].strip()

    if platform == "shopify":
        return search_shopify_store(domain, store_id, store_name, query, timeout=timeout)
    if platform == "woocommerce":
        return search_woocommerce_store(domain, store_id, store_name, query, timeout=timeout)
    if platform == "tiendanube":
        return search_tiendanube_store(domain, store_id, store_name, query, timeout=timeout)

    raise ValueError(f"Plataforma no soportada para búsqueda: '{platform}'")


def _search_single_store(
    item: dict[str, Any],
    store: dict[str, str],
    query: str,
    timeout: int,
) -> list[SearchMatch]:
    """Busca y valida coincidencias (incluyendo variante ml Shopify) en una tienda."""
    try:
        raw_matches = _dispatch_store_search(store, query, timeout=timeout)
    except Exception as exc:
        logger.warning(
            "Error buscando '%s' en %s (%s): %s. Continuando con el resto...",
            item.get("nombre", query),
            store.get("nombre", store.get("id")),
            store.get("dominio"),
            exc,
        )
        return []

    target_mls = _normalize_target_mls(item.get("ml"))
    min_price = float(item.get("precio_minimo", 400.0))
    is_shopify = store["plataforma"].strip().lower() == "shopify"
    accepted: list[SearchMatch] = []

    for match in raw_matches:
        if not matches_wishlist_item(match, item):
            continue

        if is_shopify and target_mls:
            title_mls = [
                int(found) for found in ML_PATTERN.findall(normalize_seller_name(match.title))
            ]
            has_explicit_target_ml = any(m in target_mls for m in title_mls)
            if match.has_multiple_prices or not has_explicit_target_ml:
                resolved = resolve_shopify_ml_variant(
                    match, target_mls, timeout=timeout
                )
                if resolved is None or not resolved.in_stock or resolved.price < min_price:
                    continue
                match = resolved

        accepted.append(match)

    return accepted


def search_wishlist_item(
    item: dict[str, Any],
    stores: list[dict[str, str]] | None = None,
    timeout: int = 15,
    delay_range: tuple[float, float] = (0.15, 0.35),
) -> list[SearchMatch]:
    """Busca un perfume en paralelo en las tiendas confiables y retorna la mejor oferta."""
    store_list = stores if stores is not None else TRUSTED_WEB_STORES
    if not store_list:
        return []

    query = str(item["query"]).strip()
    best_per_store: dict[str, SearchMatch] = {}
    max_workers = max(1, min(len(store_list), 7))

    if max_workers == 1:
        store_results = [_search_single_store(item, store_list[0], query, timeout)]
    else:
        store_results = []
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = [
                executor.submit(_search_single_store, item, store, query, timeout)
                for store in store_list
            ]
            for future in as_completed(futures):
                store_results.append(future.result())

    for accepted in store_results:
        for match in accepted:
            prev = best_per_store.get(match.store_id)
            if prev is None or match.price < prev.price:
                best_per_store[match.store_id] = match

    return sorted(best_per_store.values(), key=lambda m: m.price)
