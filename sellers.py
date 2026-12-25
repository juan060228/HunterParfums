"""Verificación de vendedores confiables (anti-imitaciones)."""

from __future__ import annotations

import json
import logging
import re
import unicodedata
from pathlib import Path

logger = logging.getLogger(__name__)


def normalize_seller_name(name: str) -> str:
    """Normaliza un nombre de vendedor quitando acentos, puntuación y emojis."""
    decomposed = unicodedata.normalize("NFKD", name)
    without_accents = "".join(
        ch for ch in decomposed if not unicodedata.combining(ch)
    )
    lowered = without_accents.lower()
    alnum_spaces = re.sub(r"[^a-z0-9]+", " ", lowered)
    return re.sub(r"\s+", " ", alnum_spaces).strip()


def load_trusted_sellers(path: Path) -> dict[str, list[str]]:
    """Carga el archivo trusted_sellers.json. Retorna {} si no existe o es inválido."""
    if not path.exists():
        logger.warning("No se encontró %s. No habrá lista de vendedores confiables.", path)
        return {}

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("No se pudo leer %s (%s). Se usará lista vacía.", path, exc)
        return {}

    if not isinstance(data, dict):
        logger.warning("%s no contiene un objeto JSON válido. Se usará lista vacía.", path)
        return {}

    return {
        str(key).strip().lower(): [str(item) for item in val]
        for key, val in data.items()
        if isinstance(val, list)
    }


def _matches_list(normalized_seller: str, candidates: list[str]) -> str | None:
    """Busca coincidencia exacta o por frase completa de palabras."""
    for candidate in candidates:
        norm_candidate = normalize_seller_name(candidate)
        if not norm_candidate:
            continue
        if normalized_seller == norm_candidate:
            return candidate
        pattern = rf"(?:^|\s){re.escape(norm_candidate)}(?:\s|$)"
        if re.search(pattern, normalized_seller):
            return candidate
    return None


def classify_seller(
    tienda: str,
    seller_name: str | None,
    trusted_config: dict[str, list[str]],
) -> tuple[str, str | None]:
    """Clasifica un vendedor como 'trusted', 'caution', 'untrusted' o 'unknown'."""
    if not seller_name:
        return "unknown", None

    normalized = normalize_seller_name(seller_name)
    if not normalized:
        return "unknown", None

    store_key = tienda.strip().lower()

    matched_trusted = _matches_list(normalized, trusted_config.get(store_key, []))
    if matched_trusted:
        return "trusted", matched_trusted

    matched_caution = _matches_list(
        normalized, trusted_config.get(f"{store_key}_consideracion", [])
    )
    if matched_caution:
        return "caution", matched_caution

    return "untrusted", None
