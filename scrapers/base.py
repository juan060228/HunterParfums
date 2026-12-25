"""Utilidades compartidas y excepciones para los scrapers de precios."""

from __future__ import annotations

import re
from dataclasses import dataclass

import requests


@dataclass(frozen=True)
class PriceResult:
    """Resultado de consultar un producto: precio actual y vendedor detectado."""

    price: float
    seller: str | None = None


class ScraperError(Exception):
    """Error base al consultar o procesar una página de producto."""


class CaptchaBlockedError(ScraperError):
    """Se lanzó cuando la tienda devuelve un CAPTCHA o bloqueo antibots."""


class PriceNotFoundError(ScraperError):
    """Se lanzó cuando el HTML se descargó pero no se encontró el precio."""


def get_browser_headers() -> dict[str, str]:
    """Devuelve encabezados realistas de navegador Chrome en Windows.

    Nota: No se incluye 'br' (Brotli) en Accept-Encoding porque `requests`
    no decodifica Brotli de forma nativa sin instalar la librería opcional `brotli`.
    """
    return {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": (
            "text/html,application/xhtml+xml,application/xml;"
            "q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8"
        ),
        "Accept-Language": "es-MX,es;q=0.9,en;q=0.8",
        "Accept-Encoding": "gzip, deflate",
        "Connection": "keep-alive",
        "Upgrade-Insecure-Requests": "1",
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "none",
        "Sec-Fetch-User": "?1",
    }


def parse_price(raw_text: str | int | float | None) -> float | None:
    """Convierte un texto de precio en formato MXN a float positivo.

    Soporta formatos como: "$2,499.00", "MX$ 1,899", "999.50", "1,299", "1999,50".
    Devuelve None si no es posible extraer un precio válido mayor que 0.
    """
    if raw_text is None:
        return None

    if isinstance(raw_text, (int, float)):
        if isinstance(raw_text, bool):
            return None
        value = float(raw_text)
        return round(value, 2) if value > 0 else None

    cleaned = str(raw_text).replace("\xa0", " ").strip()
    if not cleaned:
        return None

    # Eliminar símbolos y códigos de moneda comunes antes de extraer el número.
    cleaned = re.sub(r"(?i)(?:mxn|mx\$|\$)", "", cleaned).strip()

    match = re.search(r"\d[\d.,]*", cleaned)
    if not match:
        return None

    token = match.group(0).rstrip(".,")
    if not token:
        return None

    if "," in token and "." in token:
        # El último separador indica el punto decimal.
        if token.rfind(",") > token.rfind("."):
            normalized = token.replace(".", "").replace(",", ".")
        else:
            normalized = token.replace(",", "")
    elif "," in token:
        parts = token.split(",")
        if len(parts) == 2 and len(parts[1]) in (1, 2):
            # Ejemplo: "1999,50" -> decimal con coma.
            normalized = token.replace(",", ".")
        else:
            # Ejemplo: "2,499" o "1,234,567" -> separador de miles.
            normalized = token.replace(",", "")
    elif "." in token:
        parts = token.split(".")
        if len(parts) > 2:
            # Ejemplo: "1.234.567" -> separador de miles.
            normalized = token.replace(".", "")
        elif len(parts) == 2 and len(parts[1]) == 3 and len(parts[0]) <= 3:
            # Ejemplo: "2.499" en contexto de miles (poco común en MXN, pero seguro).
            normalized = token.replace(".", "")
        else:
            normalized = token
    else:
        normalized = token

    try:
        value = float(normalized)
    except ValueError:
        return None

    return round(value, 2) if value > 0 else None


def fetch_html(
    url: str,
    timeout: int = 15,
    extra_headers: dict[str, str] | None = None,
) -> tuple[int, str]:
    """Descarga el HTML de una URL usando una sesión con encabezados de navegador."""
    headers = get_browser_headers()
    if extra_headers:
        headers.update(extra_headers)

    try:
        with requests.Session() as session:
            response = session.get(url, headers=headers, timeout=timeout)
            return response.status_code, response.text
    except requests.Timeout as exc:
        raise ScraperError(
            f"Tiempo de espera agotado ({timeout}s) al consultar {url}"
        ) from exc
    except requests.RequestException as exc:
        raise ScraperError(f"Error de red al consultar {url}: {exc}") from exc
