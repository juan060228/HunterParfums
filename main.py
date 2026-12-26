"""Punto de entrada del bot de monitoreo de precios de perfumes."""

from __future__ import annotations

import argparse
import json
import logging
import random
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from notifier import (
    TelegramConfigError,
    send_price_alert,
    send_test_message,
)
from scrapers import (
    CaptchaBlockedError,
    PriceNotFoundError,
    ScraperError,
    get_offer,
)
from searchers import search_wishlist_item
from sellers import classify_seller, load_trusted_sellers

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_PRODUCTS_PATH = BASE_DIR / "products.json"
DEFAULT_STATE_PATH = BASE_DIR / "state.json"
DEFAULT_TRUSTED_SELLERS_PATH = BASE_DIR / "trusted_sellers.json"
DEFAULT_WISHLIST_PATH = BASE_DIR / "wishlist.json"

REQUIRED_PRODUCT_KEYS = ("id", "nombre", "tienda", "url", "precio_objetivo")
REQUIRED_WISHLIST_KEYS = ("id", "nombre", "query", "precio_objetivo")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger(__name__)


def load_products(path: Path) -> list[dict[str, Any]]:
    """Carga y valida la lista de productos desde products.json."""
    if not path.exists():
        raise FileNotFoundError(f"No se encontró el archivo de productos: {path}")

    with path.open("r", encoding="utf-8") as file:
        data = json.load(file)

    if not isinstance(data, list):
        raise ValueError("products.json debe contener una lista JSON de productos.")

    valid_products: list[dict[str, Any]] = []
    for index, item in enumerate(data):
        if not isinstance(item, dict):
            raise ValueError(f"El producto en la posición {index} no es un objeto JSON.")
        missing = [key for key in REQUIRED_PRODUCT_KEYS if key not in item]
        if missing:
            raise ValueError(
                f"El producto en la posición {index} no tiene los campos requeridos: "
                f"{', '.join(missing)}"
            )
        valid_products.append(item)

    return valid_products


def load_wishlist(path: Path) -> list[dict[str, Any]]:
    """Carga y valida la lista de búsqueda automática desde wishlist.json."""
    if not path.exists():
        return []

    raw = path.read_text(encoding="utf-8").strip()
    if not raw:
        return []

    data = json.loads(raw)
    if not isinstance(data, list):
        raise ValueError("wishlist.json debe contener una lista JSON de perfumes.")

    valid_items: list[dict[str, Any]] = []
    for index, item in enumerate(data):
        if not isinstance(item, dict):
            raise ValueError(
                f"El elemento de wishlist en la posición {index} no es un objeto JSON."
            )
        missing = [key for key in REQUIRED_WISHLIST_KEYS if key not in item]
        if missing:
            raise ValueError(
                f"El elemento de wishlist en la posición {index} no tiene los campos requeridos: "
                f"{', '.join(missing)}"
            )
        valid_items.append(item)

    return valid_items


def load_state(path: Path) -> dict[str, dict[str, Any]]:
    """Carga la memoria anti-spam desde state.json."""
    if not path.exists():
        return {}

    raw = path.read_text(encoding="utf-8").strip()
    if not raw:
        return {}

    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        logger.warning(
            "state.json está corrupto (%s). Se reiniciará el estado en memoria.",
            exc,
        )
        return {}

    if not isinstance(data, dict):
        logger.warning(
            "state.json no contiene un objeto JSON válido. Se usará estado vacío."
        )
        return {}

    return data


def save_state(path: Path, state: dict[str, dict[str, Any]]) -> None:
    """Guarda la memoria anti-spam en state.json con formato estable."""
    path.write_text(
        json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def evaluate_price_state(
    product_id: str,
    current_price: float,
    target_price: float,
    state: dict[str, dict[str, Any]],
) -> tuple[bool, bool]:
    """Evalúa las reglas anti-spam y retorna (should_notify, should_reset).

    - Si current_price <= target_price:
      - Notifica si es la primera vez o si bajó aún más respecto a la última alerta.
    - Si current_price > target_price:
      - Reinicia el estado del producto si existía, para volver a avisar si cae de nuevo.
    """
    entry = state.get(product_id)
    last_notified = entry.get("last_notified_price") if isinstance(entry, dict) else None

    if current_price <= target_price:
        if last_notified is None or current_price < float(last_notified):
            return True, False
        return False, False

    if product_id in state:
        return False, True

    return False, False


def _seller_status_tag(seller_status: str) -> str:
    """Devuelve etiqueta corta de verificación de vendedor para logs y consola."""
    return {
        "trusted": "confiable",
        "caution": "a consideración",
        "official": "tienda directa",
        "untrusted": "NO confiable",
        "unknown": "desconocido",
    }.get(seller_status, seller_status)


def run_check(
    products_path: Path,
    state_path: Path,
    test_mode: bool = False,
    delay_range: tuple[float, float] = (1.0, 2.5),
    trusted_sellers_path: Path = DEFAULT_TRUSTED_SELLERS_PATH,
    wishlist_path: Path | None = DEFAULT_WISHLIST_PATH,
) -> int:
    """Ejecuta el ciclo de revisión de precios (URLs directas + búsqueda automática)."""
    # Cargar variables opcionales de APIs (KEEPA_API_KEY, MELI_*) desde .env local.
    load_dotenv(dotenv_path=BASE_DIR / ".env", override=False)

    products = load_products(products_path)
    wishlist = load_wishlist(wishlist_path) if wishlist_path is not None else []
    trusted_sellers = load_trusted_sellers(trusted_sellers_path)
    state = {} if test_mode else load_state(state_path)
    state_changed = False
    summary_lines: list[str] = []

    logger.info(
        "Iniciando revisión de %d producto(s)%s.",
        len(products),
        " [MODO PRUEBA]" if test_mode else "",
    )

    for index, product in enumerate(products):
        if index > 0 and delay_range[1] > 0:
            sleep_seconds = random.uniform(delay_range[0], delay_range[1])
            time.sleep(sleep_seconds)

        product_id = str(product["id"])
        name = str(product["nombre"])
        store = str(product["tienda"]).strip().lower()
        url = str(product["url"])
        target_price = float(product["precio_objetivo"])

        logger.info("Consultando '%s' (%s)...", name, store)

        try:
            offer = get_offer(store, url, product=product)
            current_price = offer.price
        except CaptchaBlockedError as exc:
            detail = str(exc).rstrip(".")
            logger.error(
                "CAPTCHA o bloqueo detectado en %s para '%s' (%s): %s. "
                "Continuando con el resto...",
                store,
                name,
                product_id,
                detail,
            )
            summary_lines.append(f"- {name} ({store}): BLOQUEADO / CAPTCHA")
            continue
        except PriceNotFoundError as exc:
            detail = str(exc).rstrip(".")
            logger.warning(
                "No se pudo extraer el precio en %s para '%s' (%s): %s. "
                "Continuando con el resto...",
                store,
                name,
                product_id,
                detail,
            )
            summary_lines.append(f"- {name} ({store}): Precio no encontrado")
            continue
        except (ScraperError, ValueError) as exc:
            detail = str(exc).rstrip(".")
            logger.error(
                "Error al consultar %s para '%s' (%s): %s. Continuando con el resto...",
                store,
                name,
                product_id,
                detail,
            )
            summary_lines.append(f"- {name} ({store}): Error ({detail})")
            continue
        except Exception as exc:
            logger.exception(
                "Error inesperado al consultar '%s' (%s): %s. Continuando con el resto...",
                name,
                product_id,
                exc,
            )
            summary_lines.append(f"- {name} ({store}): Error inesperado")
            continue

        if store in ("oficial", "web"):
            seller_status = "official"
            seller_allowed = True
        else:
            require_trusted = bool(product.get("solo_vendedores_confiables", True))
            allow_caution = bool(product.get("permitir_consideracion", False))
            seller_status, _ = classify_seller(store, offer.seller, trusted_sellers)
            seller_allowed = (
                (not require_trusted)
                or (seller_status == "trusted")
                or (seller_status == "caution" and allow_caution)
            )

        seller_display = offer.seller or "desconocido"
        seller_tag = _seller_status_tag(seller_status)
        status_label = "BAJO OBJETIVO" if current_price <= target_price else "sobre objetivo"
        line = (
            f"- {name} ({store}): ${current_price:,.2f} MXN "
            f"(objetivo: ${target_price:,.2f} MXN) | "
            f"Vendedor: {seller_display} [{seller_tag}] | [{status_label}]"
        )
        summary_lines.append(line)
        logger.info(
            "Precio obtenido para '%s': $%.2f MXN (objetivo: $%.2f MXN) | "
            "Vendedor: %s [%s].",
            name,
            current_price,
            target_price,
            seller_display,
            seller_tag,
        )

        if test_mode:
            continue

        if current_price <= target_price and not seller_allowed:
            logger.warning(
                "Alerta omitida para '%s': precio $%.2f MXN <= objetivo $%.2f MXN, "
                "pero el vendedor '%s' [%s] no está autorizado en trusted_sellers.json.",
                name,
                current_price,
                target_price,
                seller_display,
                seller_tag,
            )
            continue

        should_notify, should_reset = evaluate_price_state(
            product_id=product_id,
            current_price=current_price,
            target_price=target_price,
            state=state,
        )

        if should_notify:
            logger.info(
                "Condición de alerta cumplida para '%s'. Enviando notificación a Telegram...",
                name,
            )
            try:
                sent = send_price_alert(
                    product,
                    current_price,
                    seller=offer.seller,
                    seller_status=seller_status,
                )
            except TelegramConfigError as exc:
                logger.error("Configuración de Telegram incompleta: %s", exc)
                continue

            if sent:
                state[product_id] = {
                    "last_notified_price": current_price,
                    "last_notified_at": datetime.now(timezone.utc).isoformat(),
                }
                state_changed = True
                logger.info(
                    "Alerta enviada y estado actualizado para '%s' ($%.2f MXN).",
                    name,
                    current_price,
                )
            else:
                logger.warning(
                    "No se pudo enviar la alerta para '%s'; no se actualizará state.json "
                    "para reintentar en la próxima ejecución.",
                    name,
                )
        elif should_reset:
            del state[product_id]
            state_changed = True
            logger.info(
                "El precio de '%s' subió por encima del objetivo ($%.2f > $%.2f). "
                "Estado anti-spam reiniciado.",
                name,
                current_price,
                target_price,
            )
        else:
            if current_price <= target_price:
                last_price = state.get(product_id, {}).get("last_notified_price")
                logger.info(
                    "Anti-spam: '%s' ya fue notificado a $%.2f MXN (actual: $%.2f MXN).",
                    name,
                    float(last_price),
                    current_price,
                )

    if wishlist:
        logger.info("Iniciando búsqueda automática de %d perfume(s) en tiendas confiables.", len(wishlist))
        search_delay = (0.0, 0.0) if delay_range[1] <= 0 else (0.15, 0.35)

    for index, item in enumerate(wishlist):
        if index > 0 and search_delay[1] > 0:
            time.sleep(random.uniform(*search_delay))
        item_id = str(item["id"])
        name = str(item["nombre"])
        target_price = float(item["precio_objetivo"])
        logger.info("Buscando '%s' en tiendas web confiables...", name)

        matches = search_wishlist_item(item, delay_range=search_delay)
        if not matches:
            logger.info("Sin existencias coincidentes para '%s' en tiendas confiables.", name)
            summary_lines.append(
                f"- {name} (búsqueda automática): Sin existencias coincidentes"
            )
            continue

        for match in matches:
            virtual_id = f"wishlist:{item_id}:{match.store_id}"
            virtual_product = {
                "id": virtual_id,
                "nombre": name,
                "tienda": "oficial",
                "tienda_nombre": match.store_name,
                "url": match.url,
                "precio_objetivo": target_price,
            }
            status_label = "BAJO OBJETIVO" if match.price <= target_price else "sobre objetivo"
            summary_lines.append(
                f"- {name} ({match.store_name}): ${match.price:,.2f} MXN "
                f"(objetivo: ${target_price:,.2f} MXN) | "
                f"Vendedor: {match.store_name} [tienda directa] | [{status_label}]"
            )
            logger.info(
                "Coincidencia para '%s' en %s: $%.2f MXN (objetivo: $%.2f MXN) — '%s'.",
                name,
                match.store_name,
                match.price,
                target_price,
                match.title,
            )

            if test_mode:
                continue

            should_notify, should_reset = evaluate_price_state(
                product_id=virtual_id,
                current_price=match.price,
                target_price=target_price,
                state=state,
            )

            if should_notify:
                logger.info(
                    "Condición de alerta cumplida para '%s' en %s. Enviando notificación...",
                    name,
                    match.store_name,
                )
                try:
                    sent = send_price_alert(
                        virtual_product,
                        match.price,
                        seller=match.store_name,
                        seller_status="official",
                    )
                except TelegramConfigError as exc:
                    logger.error("Configuración de Telegram incompleta: %s", exc)
                    continue

                if sent:
                    state[virtual_id] = {
                        "last_notified_price": match.price,
                        "last_notified_at": datetime.now(timezone.utc).isoformat(),
                    }
                    state_changed = True
                    logger.info(
                        "Alerta enviada y estado actualizado para '%s' en %s ($%.2f MXN).",
                        name,
                        match.store_name,
                        match.price,
                    )
                else:
                    logger.warning(
                        "No se pudo enviar la alerta para '%s' en %s; se reintentará.",
                        name,
                        match.store_name,
                    )
            elif should_reset:
                del state[virtual_id]
                state_changed = True
                logger.info(
                    "El precio de '%s' en %s subió sobre el objetivo ($%.2f > $%.2f). "
                    "Estado anti-spam reiniciado.",
                    name,
                    match.store_name,
                    match.price,
                    target_price,
                )
            elif match.price <= target_price:
                last_price = state.get(virtual_id, {}).get("last_notified_price")
                logger.info(
                    "Anti-spam: '%s' en %s ya fue notificado a $%.2f MXN (actual: $%.2f MXN).",
                    name,
                    match.store_name,
                    float(last_price),
                    match.price,
                )

    if test_mode:
        print("\n=== Resultados del modo prueba ===")
        for line in summary_lines:
            print(line)
        print("==================================\n")

        try:
            sent = send_test_message(summary_lines)
        except TelegramConfigError as exc:
            logger.error(
                "%s\nCrea un archivo .env basado en .env.example con TELEGRAM_TOKEN "
                "y TELEGRAM_CHAT_ID para probar Telegram.",
                exc,
            )
            return 1

        if sent:
            logger.info("Mensaje de prueba enviado correctamente a Telegram.")
            return 0

        logger.error("Falló el envío del mensaje de prueba a Telegram.")
        return 1

    if state_changed:
        save_state(state_path, state)
        logger.info("state.json actualizado correctamente.")
    else:
        logger.info("Sin cambios en state.json.")

    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Define y procesa los argumentos de línea de comandos."""
    parser = argparse.ArgumentParser(
        description=(
            "Bot de Telegram para monitorear caídas de precio de perfumes "
            "en Amazon México y Mercado Libre México."
        )
    )
    parser.add_argument(
        "--test",
        action="store_true",
        help=(
            "Imprime los precios actuales en consola, no modifica state.json "
            "y envía un mensaje de prueba a Telegram."
        ),
    )
    parser.add_argument(
        "--products",
        type=Path,
        default=DEFAULT_PRODUCTS_PATH,
        help="Ruta al archivo JSON de productos (por defecto: products.json).",
    )
    parser.add_argument(
        "--state",
        type=Path,
        default=DEFAULT_STATE_PATH,
        help="Ruta al archivo de estado anti-spam (por defecto: state.json).",
    )
    parser.add_argument(
        "--trusted-sellers",
        type=Path,
        default=DEFAULT_TRUSTED_SELLERS_PATH,
        help="Ruta al archivo de vendedores confiables (por defecto: trusted_sellers.json).",
    )
    parser.add_argument(
        "--wishlist",
        type=Path,
        default=DEFAULT_WISHLIST_PATH,
        help="Ruta al archivo de búsqueda automática (por defecto: wishlist.json).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Función principal CLI."""
    args = parse_args(argv)
    try:
        return run_check(
            products_path=args.products,
            state_path=args.state,
            test_mode=args.test,
            trusted_sellers_path=args.trusted_sellers,
            wishlist_path=args.wishlist,
        )
    except Exception as exc:
        logger.error("Error fatal: %s", exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
