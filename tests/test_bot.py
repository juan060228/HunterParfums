"""Pruebas unitarias offline para scrapers, notificador y lógica anti-spam."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import main as bot_main
from notifier import format_price_alert
from scrapers.amazon import extract_amazon_price, get_amazon_price
from scrapers.base import (
    CaptchaBlockedError,
    PriceNotFoundError,
    ScraperError,
    parse_price,
)
from scrapers.mercadolibre import extract_mercadolibre_price


class TestParsePrice(unittest.TestCase):
    def test_valid_formats(self) -> None:
        self.assertEqual(parse_price("$2,499.00"), 2499.0)
        self.assertEqual(parse_price("$ 1,899"), 1899.0)
        self.assertEqual(parse_price("999.50"), 999.5)
        self.assertEqual(parse_price("MX$ 3,250.90"), 3250.9)
        self.assertEqual(parse_price("1999,50"), 1999.5)
        self.assertEqual(parse_price(1750), 1750.0)
        self.assertEqual(parse_price(1299.99), 1299.99)

    def test_invalid_values(self) -> None:
        self.assertIsNone(parse_price(None))
        self.assertIsNone(parse_price(""))
        self.assertIsNone(parse_price("Agotado"))
        self.assertIsNone(parse_price(0))
        self.assertIsNone(parse_price(-50))
        self.assertIsNone(parse_price(True))


class TestAmazonScraper(unittest.TestCase):
    def test_primary_price_to_pay_whole_and_fraction(self) -> None:
        html = """
        <html><body>
          <div id="corePriceDisplay_desktop_feature_div">
            <span class="a-price a-text-price"><span class="a-offscreen">$3,999.00</span></span>
            <span class="a-price priceToPay">
              <span class="a-price-whole">2,499<span class="a-price-decimal">.</span></span>
              <span class="a-price-fraction">50</span>
            </span>
          </div>
        </body></html>
        """
        self.assertEqual(extract_amazon_price(html), 2499.5)

    def test_legacy_selector_fallback(self) -> None:
        html = """
        <html><body>
          <span id="priceblock_ourprice">$2,150.00</span>
        </body></html>
        """
        self.assertEqual(extract_amazon_price(html), 2150.0)

    def test_json_ld_fallback(self) -> None:
        html = """
        <html><head>
          <script type="application/ld+json">
            {"@context":"https://schema.org","@type":"Product","offers":{"price":"1890.00"}}
          </script>
        </head><body></body></html>
        """
        self.assertEqual(extract_amazon_price(html), 1890.0)

    def test_ignores_strikethrough_only_raises_not_found(self) -> None:
        html = """
        <html><body>
          <div id="corePriceDisplay_desktop_feature_div">
            <span class="a-price a-text-price"><span class="a-offscreen">$4,000.00</span></span>
          </div>
        </body></html>
        """
        with self.assertRaises(PriceNotFoundError):
            extract_amazon_price(html)

    def test_captcha_detection(self) -> None:
        html = """
        <html><body>
          <form action="/errors/validateCaptcha">
            <p>Ingresa los caracteres que ves en esta imagen</p>
            <input name="captchacharacters" />
          </form>
        </body></html>
        """
        with self.assertRaises(CaptchaBlockedError):
            extract_amazon_price(html)

    def test_http_404_raises_scraper_error_not_captcha(self) -> None:
        html = "<html><body>api-services-support@amazon.com</body></html>"
        with patch("scrapers.amazon.fetch_html", return_value=(404, html)):
            with self.assertRaises(ScraperError) as ctx:
                get_amazon_price("https://www.amazon.com.mx/dp/B07D161S5Y")
        self.assertNotIsInstance(ctx.exception, CaptchaBlockedError)
        self.assertIn("404", str(ctx.exception))


class TestMercadoLibreScraper(unittest.TestCase):
    def test_meta_itemprop_price(self) -> None:
        html = """
        <html><body>
          <div class="ui-pdp-price__second-line">
            <meta itemprop="price" content="1649.99" />
            <span class="andes-money-amount">
              <span class="andes-money-amount__fraction">1,649</span>
              <span class="andes-money-amount__cents">99</span>
            </span>
          </div>
        </body></html>
        """
        self.assertEqual(extract_mercadolibre_price(html), 1649.99)

    def test_andes_amount_ignores_previous_price(self) -> None:
        html = """
        <html><body>
          <div class="ui-pdp-price__main-container">
            <span class="andes-money-amount andes-money-amount--previous">
              <span class="andes-money-amount__fraction">2,400</span>
            </span>
            <span class="andes-money-amount">
              <span class="andes-money-amount__fraction">1,599</span>
              <span class="andes-money-amount__cents">50</span>
            </span>
          </div>
        </body></html>
        """
        self.assertEqual(extract_mercadolibre_price(html), 1599.5)

    def test_json_ld_fallback(self) -> None:
        html = """
        <html><head>
          <script type="application/ld+json">
            {"@type":"Product","offers":[{"price":1450}]}
          </script>
        </head><body></body></html>
        """
        self.assertEqual(extract_mercadolibre_price(html), 1450.0)

    def test_missing_price_raises_not_found(self) -> None:
        html = "<html><body><h1>Producto sin precio visible</h1></body></html>"
        with self.assertRaises(PriceNotFoundError):
            extract_mercadolibre_price(html)


class TestNotifier(unittest.TestCase):
    def test_format_price_alert_contains_fields_and_escapes_markdown(self) -> None:
        product = {
            "id": "p1",
            "nombre": "Perfume_Test [100ml]*",
            "tienda": "amazon",
            "url": "https://www.amazon.com.mx/dp/B000000001",
            "precio_objetivo": 2000.0,
        }
        msg = format_price_alert(product, 1500.0)
        self.assertIn("Perfume\\_Test \\[100ml]\\*", msg)
        self.assertIn("Amazon México", msg)
        self.assertIn("$1,500.00 MXN", msg)
        self.assertIn("$2,000.00 MXN", msg)
        self.assertIn("25.0%", msg)
        self.assertIn("[Ver producto en la tienda](https://www.amazon.com.mx/dp/B000000001)", msg)


class TestAntiSpamAndRunCheck(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tmpdir.name)
        self.products_path = self.root / "products.json"
        self.state_path = self.root / "state.json"

        self.products = [
            {
                "id": "perfume-amazon",
                "nombre": "Dior Sauvage 100ml",
                "tienda": "amazon",
                "url": "https://www.amazon.com.mx/dp/B07D161S5Y",
                "precio_objetivo": 2500.0,
            },
            {
                "id": "perfume-ml",
                "nombre": "Versace Eros 100ml",
                "tienda": "mercadolibre",
                "url": "https://www.mercadolibre.com.mx/p/MLM16146778",
                "precio_objetivo": 1700.0,
            },
        ]
        self.products_path.write_text(json.dumps(self.products), encoding="utf-8")
        self.state_path.write_text("{}", encoding="utf-8")

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_antispam_lifecycle(self) -> None:
        single_product = [self.products[0]]
        self.products_path.write_text(json.dumps(single_product), encoding="utf-8")

        def run_with_price(price: float) -> list[float]:
            sent_prices: list[float] = []

            def fake_alert(product: dict, current_price: float) -> bool:
                sent_prices.append(current_price)
                return True

            with (
                patch("main.get_price", return_value=price),
                patch("main.send_price_alert", side_effect=fake_alert),
            ):
                code = bot_main.run_check(
                    self.products_path,
                    self.state_path,
                    test_mode=False,
                    delay_range=(0.0, 0.0),
                )
            self.assertEqual(code, 0)
            return sent_prices

        # 1. Primera caída <= objetivo -> notifica y guarda estado.
        self.assertEqual(run_with_price(2400.0), [2400.0])
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(state["perfume-amazon"]["last_notified_price"], 2400.0)

        # 2. Mismo precio -> no notifica.
        self.assertEqual(run_with_price(2400.0), [])

        # 3. Subió ligeramente pero sigue <= objetivo -> no notifica y conserva menor precio.
        self.assertEqual(run_with_price(2450.0), [])
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(state["perfume-amazon"]["last_notified_price"], 2400.0)

        # 4. Baja aún más -> notifica y actualiza estado.
        self.assertEqual(run_with_price(2200.0), [2200.0])
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(state["perfume-amazon"]["last_notified_price"], 2200.0)

        # 5. Sube por encima del objetivo -> no notifica y limpia estado.
        self.assertEqual(run_with_price(2800.0), [])
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertNotIn("perfume-amazon", state)

        # 6. Vuelve a caer <= objetivo -> vuelve a notificar.
        self.assertEqual(run_with_price(2490.0), [2490.0])
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(state["perfume-amazon"]["last_notified_price"], 2490.0)

    def test_amazon_captcha_does_not_stop_mercadolibre(self) -> None:
        def fake_get_price(tienda: str, url: str) -> float:
            if tienda == "amazon":
                raise CaptchaBlockedError("CAPTCHA detectado")
            return 1550.0

        sent_products: list[str] = []

        def fake_alert(product: dict, current_price: float) -> bool:
            sent_products.append(product["id"])
            return True

        with (
            patch("main.get_price", side_effect=fake_get_price),
            patch("main.send_price_alert", side_effect=fake_alert),
        ):
            code = bot_main.run_check(
                self.products_path,
                self.state_path,
                test_mode=False,
                delay_range=(0.0, 0.0),
            )

        self.assertEqual(code, 0)
        self.assertEqual(sent_products, ["perfume-ml"])
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertNotIn("perfume-amazon", state)
        self.assertEqual(state["perfume-ml"]["last_notified_price"], 1550.0)

    def test_test_mode_prints_and_does_not_modify_state(self) -> None:
        initial_state = '{"perfume-amazon": {"last_notified_price": 2300.0}}'
        self.state_path.write_text(initial_state, encoding="utf-8")

        stdout_buf = io.StringIO()
        with (
            patch("main.get_price", side_effect=[2200.0, 1800.0]),
            patch("main.send_test_message", return_value=True) as mock_test_msg,
            redirect_stdout(stdout_buf),
        ):
            code = bot_main.run_check(
                self.products_path,
                self.state_path,
                test_mode=True,
                delay_range=(0.0, 0.0),
            )

        self.assertEqual(code, 0)
        mock_test_msg.assert_called_once()
        output = stdout_buf.getvalue()
        self.assertIn("Dior Sauvage 100ml", output)
        self.assertIn("$2,200.00 MXN", output)
        self.assertIn("Versace Eros 100ml", output)
        self.assertEqual(self.state_path.read_text(encoding="utf-8"), initial_state)


if __name__ == "__main__":
    unittest.main()
