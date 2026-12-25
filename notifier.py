"""Módulo de notificaciones por Telegram usando la API oficial sendMessage."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import requests
from dotenv import load_dotenv

logger = logging.getLogger(__name__)

ENV_PATH = Path(__file__).resolve().parent / ".env"

STORE_LABELS = {
    "amazon": "Amazon México",
    "mercadolibre": "Mercado Libre México",
}


class TelegramConfigError(Exception):
    """Se lanzó cuando faltan TELEGRAM_TOKEN o TELEGRAM_CHAT_ID."""


class TelegramSendError(Exception):
    """Error opcional para fallos de envío en Telegram."""


def get_telegram_credentials() -> tuple[str, str]:
    """Carga variables de entorno (incluyendo .env local) y devuelve (token, chat_id)."""
    load_dotenv(dotenv_path=ENV_PATH, override=False)
    token = os.getenv("TELEGRAM_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()

    if not token or not chat_id:
        missing = []
        if not token:
            missing.append("TELEGRAM_TOKEN")
        if not chat_id:
            missing.append("TELEGRAM_CHAT_ID")
        raise TelegramConfigError(
            f"Faltan variables de entorno requeridas: {', '.join(missing)}. "
            "Configúralas en tu archivo .env o en GitHub Secrets."
        )

    return token, chat_id


def escape_markdown(text: str) -> str:
    """Escapa caracteres especiales de Telegram Markdown (legacy) en texto plano."""
    for char in ("_", "*", "`", "["):
        text = text.replace(char, f"\\{char}")
    return text


def _sanitize_markdown_url(url: str) -> str:
    """Escapa paréntesis de cierre en URLs para no romper enlaces Markdown."""
    return url.replace(")", "%29")


def _resolve_store_label(product: dict[str, Any]) -> str:
    """Determina la etiqueta legible de la tienda para el mensaje de Telegram."""
    custom_name = str(product.get("tienda_nombre") or "").strip()
    if custom_name:
        return custom_name

    store_key = str(product["tienda"]).strip().lower()
    if store_key in ("oficial", "web"):
        host = urlsplit(str(product["url"])).netloc.removeprefix("www.")
        return host or "Tienda oficial"

    return STORE_LABELS.get(store_key, str(product["tienda"]))


def _format_seller_line(seller: str, seller_status: str | None) -> str:
    """Genera la línea de vendedor verificable para Telegram Markdown."""
    escaped = escape_markdown(seller)
    if seller_status == "trusted":
        return f"🛡️ *Vendedor:* {escaped} (Confiable ✅)"
    if seller_status == "caution":
        return f"⚠️ *Vendedor:* {escaped} (A consideración personal)"
    if seller_status == "official":
        return f"🛡️ *Vendedor:* {escaped} (Tienda directa ✅)"
    return f"🏷️ *Vendedor:* {escaped}"


def format_price_alert(
    product: dict[str, Any],
    current_price: float,
    seller: str | None = None,
    seller_status: str | None = None,
) -> str:
    """Construye el mensaje Markdown de alerta de caída de precio."""
    name = escape_markdown(str(product["nombre"]))
    store_label = escape_markdown(_resolve_store_label(product))
    target_price = float(product["precio_objetivo"])
    url = _sanitize_markdown_url(str(product["url"]))

    savings_amount = max(0.0, target_price - current_price)
    savings_pct = (savings_amount / target_price * 100.0) if target_price > 0 else 0.0

    seller_line = ""
    if seller:
        seller_line = f"\n{_format_seller_line(seller, seller_status)}"

    return (
        "🔥 *¡Bajó de precio un perfume en tu lista!*\n\n"
        f"🧴 *Perfume:* {name}\n"
        f"🏪 *Tienda:* {store_label}{seller_line}\n"
        f"💰 *Precio actual:* ${current_price:,.2f} MXN\n"
        f"🎯 *Precio objetivo:* ${target_price:,.2f} MXN\n"
        f"📉 *Ahorro vs objetivo:* ${savings_amount:,.2f} MXN ({savings_pct:.1f}%)\n\n"
        f"🔗 [Ver producto en la tienda]({url})"
    )


def send_telegram_message(
    text: str,
    token: str | None = None,
    chat_id: str | None = None,
    timeout: int = 15,
) -> bool:
    """Envía un mensaje Markdown a Telegram mediante la API oficial sendMessage."""
    if not token or not chat_id:
        token, chat_id = get_telegram_credentials()

    endpoint = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "Markdown",
        "disable_web_page_preview": False,
    }

    try:
        response = requests.post(endpoint, json=payload, timeout=timeout)
    except requests.Timeout:
        logger.error("Tiempo de espera agotado al enviar mensaje a Telegram.")
        return False
    except requests.RequestException as exc:
        logger.error("Error de red al enviar mensaje a Telegram: %s", exc)
        return False

    try:
        data = response.json()
    except ValueError:
        logger.error(
            "Respuesta inválida (no JSON) de Telegram (HTTP %s).",
            response.status_code,
        )
        return False

    if response.status_code != 200 or not data.get("ok"):
        description = data.get("description", "Error desconocido")
        logger.error(
            "Telegram rechazó el mensaje (HTTP %s): %s",
            response.status_code,
            description,
        )
        return False

    return True


def send_price_alert(
    product: dict[str, Any],
    current_price: float,
    seller: str | None = None,
    seller_status: str | None = None,
) -> bool:
    """Formatea y envía una alerta de caída de precio para un producto."""
    message = format_price_alert(
        product,
        current_price,
        seller=seller,
        seller_status=seller_status,
    )
    return send_telegram_message(message)


def send_test_message(results: list[str] | None = None) -> bool:
    """Envía un mensaje de prueba para validar TELEGRAM_TOKEN y TELEGRAM_CHAT_ID."""
    lines = [
        "✅ *Prueba de conexión exitosa*",
        "Tu bot de monitoreo de precios de perfumes está configurado correctamente.",
    ]
    if results:
        lines.append("")
        lines.append("*Resumen de la consulta actual:*")
        for line in results:
            lines.append(escape_markdown(line))

    return send_telegram_message("\n".join(lines))
