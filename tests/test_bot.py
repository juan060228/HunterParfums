"""Pruebas unitarias offline para scrapers, APIs, filtro de vendedores y anti-spam."""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

import main as bot_main
from notifier import format_price_alert
from scrapers.amazon import (
    extract_amazon_asin,
    extract_amazon_price,
    extract_amazon_seller,
    get_amazon_price,
    get_amazon_price_via_keepa,
)
from scrapers.base import (
    CaptchaBlockedError,
    PriceNotFoundError,
    PriceResult,
    ScraperError,
    parse_price,
)
from scrapers.mercadolibre import (
    extract_mercadolibre_id,
    extract_mercadolibre_price,
    extract_mercadolibre_seller,
    get_mercadolibre_offer,
    get_mercadolibre_price,
    get_mercadolibre_price_via_api,
)
from scrapers.official import (
    extract_official_price,
    get_official_price,
)
from searchers import (
    SearchMatch,
    matches_wishlist_item,
    resolve_shopify_ml_variant,
    search_shopify_store,
    search_tiendanube_store,
    search_wishlist_item,
    search_woocommerce_store,
)
from sellers import classify_seller, load_trusted_sellers, normalize_seller_name

TRUSTED_SELLERS_PATH = Path(__file__).resolve().parent.parent / "trusted_sellers.json"
WISHLIST_PATH = Path(__file__).resolve().parent.parent / "wishlist.json"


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


class TestSellers(unittest.TestCase):
    def setUp(self) -> None:
        self.trusted = load_trusted_sellers(TRUSTED_SELLERS_PATH)

    def test_normalize_seller_name(self) -> None:
        self.assertEqual(normalize_seller_name("SOHRELIA PERFUMERÍA"), "sohrelia perfumeria")
        self.assertEqual(normalize_seller_name("NEXU.STORE"), "nexu store")
        self.assertEqual(normalize_seller_name("Kality USA (🇺🇸)"), "kality usa")

    def test_classify_amazon_sellers(self) -> None:
        self.assertEqual(
            classify_seller("amazon", "Vendido y enviado por Amazon México", self.trusted)[0],
            "trusted",
        )
        self.assertEqual(classify_seller("amazon", "NEXU.STORE", self.trusted)[0], "trusted")
        self.assertEqual(classify_seller("amazon", "Arome México", self.trusted)[0], "trusted")
        self.assertEqual(
            classify_seller("amazon", "Perfumes Piratas Baratos", self.trusted)[0],
            "untrusted",
        )
        self.assertEqual(classify_seller("amazon", None, self.trusted)[0], "unknown")

    def test_classify_mercadolibre_sellers(self) -> None:
        self.assertEqual(
            classify_seller("mercadolibre", "SOHRELIA PERFUMERÍA", self.trusted)[0],
            "trusted",
        )
        self.assertEqual(
            classify_seller("mercadolibre", "Kality USA (🇺🇸)", self.trusted)[0],
            "trusted",
        )
        self.assertEqual(
            classify_seller("mercadolibre", "Al Haramain", self.trusted)[0],
            "trusted",
        )
        self.assertEqual(
            classify_seller("mercadolibre", "Protop", self.trusted)[0],
            "caution",
        )
        self.assertEqual(
            classify_seller("mercadolibre", "Compra Increible", self.trusted)[0],
            "caution",
        )
        self.assertEqual(
            classify_seller("mercadolibre", "Vendedor Desconocido XYZ", self.trusted)[0],
            "untrusted",
        )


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

    def test_extract_amazon_seller(self) -> None:
        html_profile = '<a id="sellerProfileTriggerId">NEXU.STORE</a>'
        self.assertEqual(extract_amazon_seller(html_profile), "NEXU.STORE")

        html_merchant = '<div id="merchant-info">Vendido y enviado por Amazon México.</div>'
        self.assertEqual(extract_amazon_seller(html_merchant), "Amazon México")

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
        with (
            patch.dict(os.environ, {}, clear=True),
            patch("scrapers.amazon.fetch_html", return_value=(404, html)),
        ):
            with self.assertRaises(ScraperError) as ctx:
                get_amazon_price("https://www.amazon.com.mx/dp/B07D161S5Y")
        self.assertNotIsInstance(ctx.exception, CaptchaBlockedError)
        self.assertIn("404", str(ctx.exception))

    def test_extract_amazon_asin(self) -> None:
        self.assertEqual(
            extract_amazon_asin("https://www.amazon.com.mx/MANCERA-French-Riviera/dp/b0bw9cq292/ref=sr_1_5"),
            "B0BW9CQ292",
        )
        self.assertEqual(
            extract_amazon_asin("https://www.amazon.com.mx/gp/product/B012345678?th=1"),
            "B012345678",
        )
        self.assertIsNone(extract_amazon_asin("https://www.amazon.com.mx/s?k=perfume"))

    def test_keepa_buybox_and_fallback_and_out_of_stock(self) -> None:
        mock_resp = Mock(status_code=200)
        current = [-1] * 20
        current[0] = 289900
        current[18] = 249950
        mock_resp.json.return_value = {"products": [{"stats": {"current": current}}]}
        with patch("scrapers.amazon.requests.get", return_value=mock_resp):
            self.assertEqual(get_amazon_price_via_keepa("B0BW9CQ292", "fake-key"), 2499.5)

        current_amazon_only = [-1] * 20
        current_amazon_only[0] = 265000
        mock_resp.json.return_value = {
            "products": [{"stats": {"current": current_amazon_only}}]
        }
        with patch("scrapers.amazon.requests.get", return_value=mock_resp):
            self.assertEqual(get_amazon_price_via_keepa("B0BW9CQ292", "fake-key"), 2650.0)

        mock_resp.json.return_value = {"products": [{"stats": {"current": [-1] * 20}}]}
        with patch("scrapers.amazon.requests.get", return_value=mock_resp):
            with self.assertRaises(PriceNotFoundError):
                get_amazon_price_via_keepa("B0BW9CQ292", "fake-key")

    def test_amazon_auto_dispatches_to_keepa_when_key_present(self) -> None:
        with (
            patch.dict(os.environ, {"KEEPA_API_KEY": "test-key"}, clear=False),
            patch("scrapers.amazon.get_amazon_price_via_keepa", return_value=2399.0) as mock_keepa,
        ):
            price = get_amazon_price("https://www.amazon.com.mx/dp/B0BW9CQ292")
        self.assertEqual(price, 2399.0)
        mock_keepa.assert_called_once_with("B0BW9CQ292", "test-key", timeout=15)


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

    def test_extract_mercadolibre_seller(self) -> None:
        html = '<h2 class="ui-pdp-seller__header__title">Vendido por SOHRELIA PERFUMERÍA</h2>'
        self.assertEqual(extract_mercadolibre_seller(html), "SOHRELIA PERFUMERÍA")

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

    def test_extract_mercadolibre_id(self) -> None:
        self.assertEqual(
            extract_mercadolibre_id("https://www.mercadolibre.com.mx/perfume/p/MLM16146778"),
            ("product", "MLM16146778"),
        )
        self.assertEqual(
            extract_mercadolibre_id("https://www.mercadolibre.com.mx/jean-paul-gaultier-le-beau-125-ml-edp-spray/up/MLMU3099852027"),
            ("user_product", "MLMU3099852027"),
        )
        self.assertEqual(
            extract_mercadolibre_id("https://articulo.mercadolibre.com.mx/MLM-1234567890-perfume"),
            ("item", "MLM1234567890"),
        )
        self.assertEqual(
            extract_mercadolibre_id("https://www.mercadolibre.com.mx/"),
            (None, None),
        )

    def test_api_item_and_product(self) -> None:
        item_resp = Mock(status_code=200)
        item_resp.json.return_value = {"id": "MLM123", "price": 1799.5}
        with patch("scrapers.mercadolibre.requests.get", return_value=item_resp):
            self.assertEqual(get_mercadolibre_price_via_api("item", "MLM123", "tok"), 1799.5)

        prod_resp = Mock(status_code=200)
        prod_resp.json.return_value = {"buy_box_winner": {"price": 1650}}
        with patch("scrapers.mercadolibre.requests.get", return_value=prod_resp):
            self.assertEqual(
                get_mercadolibre_price_via_api("product", "MLM16146778", "tok"),
                1650.0,
            )

    def test_api_refreshes_token_once_on_401(self) -> None:
        unauth_resp = Mock(status_code=401)
        ok_resp = Mock(status_code=200)
        ok_resp.json.return_value = {"buy_box_winner": {"price": 1520.0}}
        env = {
            "MELI_ACCESS_TOKEN": "expired-token",
            "MELI_CLIENT_ID": "cid",
            "MELI_CLIENT_SECRET": "csecret",
            "MELI_REFRESH_TOKEN": "rtoken",
        }
        with (
            patch.dict(os.environ, env, clear=False),
            patch("scrapers.mercadolibre.requests.get", side_effect=[unauth_resp, ok_resp]),
            patch(
                "scrapers.mercadolibre.refresh_mercadolibre_token",
                return_value="fresh-token",
            ) as mock_refresh,
        ):
            price = get_mercadolibre_price("https://www.mercadolibre.com.mx/x/p/MLM16146778")
        self.assertEqual(price, 1520.0)
        mock_refresh.assert_called_once()

    def test_client_credentials_fallback_to_html_when_app_not_enabled(self) -> None:
        html = """
        <html><body>
          <h2 class="ui-pdp-seller__header__title">Vendido por BELLAROMA</h2>
          <div class="ui-pdp-price__second-line">
            <meta itemprop="price" content="642.00" />
          </div>
        </body></html>
        """
        env = {
            "MELI_CLIENT_ID": "1234567890123456",
            "MELI_CLIENT_SECRET": "abcdefghijklmnopqrstuvwxyz123456",
        }
        with (
            patch.dict(os.environ, env, clear=True),
            patch(
                "scrapers.mercadolibre.get_mercadolibre_client_credentials_token",
                side_effect=ScraperError("HTTP 400"),
            ),
            patch("scrapers.mercadolibre.fetch_html", return_value=(200, html)),
        ):
            offer = get_mercadolibre_offer(
                "https://www.mercadolibre.com.mx/perfume-rasasi-hawas-verde-100ml/p/MLM62023462"
            )
        self.assertEqual(offer.price, 642.0)
        self.assertEqual(offer.seller, "BELLAROMA")


class TestOfficialScraper(unittest.TestCase):
    def test_shopify_json_default_and_variant(self) -> None:
        mock_resp = Mock(status_code=200)
        mock_resp.json.return_value = {
            "product": {
                "title": "Y EDP",
                "variants": [
                    {"title": "60 ml", "price": "2499.00", "available": False},
                    {"title": "100 ml", "price": "3399.00", "available": True},
                    {"title": "200 ml", "price": "4599.00", "available": True},
                ],
            }
        }
        url = "https://perfumesdemarca.com.mx/products/y-eau-de-parfum"
        with patch("scrapers.official.requests.get", return_value=mock_resp):
            self.assertEqual(get_official_price(url), 3399.0)
            self.assertEqual(get_official_price(url, variant="200 ml"), 4599.0)

    def test_json_ld_graph(self) -> None:
        html = """
        <html><head>
          <script type="application/ld+json">
            {"@context":"https://schema.org","@graph":[
              {"@type":"WebPage","name":"Tienda"},
              {"@type":"Product","name":"French Riviera","offers":{"price":"2399.00"}}
            ]}
          </script>
        </head><body></body></html>
        """
        self.assertEqual(extract_official_price(html), 2399.0)

    def test_opengraph_meta_price(self) -> None:
        html = """
        <html><head>
          <meta property="product:price:amount" content="3199.50" />
        </head><body></body></html>
        """
        self.assertEqual(extract_official_price(html), 3199.5)

    def test_custom_selector_and_strikethrough_exclusion(self) -> None:
        html = """
        <html><body>
          <del class="product-price">$4,500.00</del>
          <span class="product-price">$3,250.00</span>
          <div class="mi-precio-especial">$2,999.00</div>
        </body></html>
        """
        self.assertEqual(extract_official_price(html), 3250.0)
        self.assertEqual(extract_official_price(html, selector=".mi-precio-especial"), 2999.0)

    def test_http_403_raises_captcha_blocked(self) -> None:
        with (
            patch("scrapers.official._try_shopify_json", return_value=None),
            patch("scrapers.official.fetch_html", return_value=(403, "Forbidden")),
        ):
            with self.assertRaises(CaptchaBlockedError):
                get_official_price("https://www.yslbeauty.com.mx/fragancia/y-edp.html")


class TestNotifier(unittest.TestCase):
    def test_format_price_alert_contains_fields_and_escapes_markdown(self) -> None:
        product = {
            "id": "p1",
            "nombre": "Perfume_Test [100ml]*",
            "tienda": "amazon",
            "url": "https://www.amazon.com.mx/dp/B000000001",
            "precio_objetivo": 2000.0,
        }
        msg = format_price_alert(product, 1500.0, seller="Amazon México", seller_status="trusted")
        self.assertIn("Perfume\\_Test \\[100ml]\\*", msg)
        self.assertIn("Amazon México", msg)
        self.assertIn("Confiable ✅", msg)
        self.assertIn("$1,500.00 MXN", msg)
        self.assertIn("$2,000.00 MXN", msg)
        self.assertIn("25.0%", msg)
        self.assertIn("[Ver producto en la tienda](https://www.amazon.com.mx/dp/B000000001)", msg)

    def test_format_price_alert_official_store_labels(self) -> None:
        with_name = {
            "id": "p2",
            "nombre": "YSL Y EDP",
            "tienda": "oficial",
            "tienda_nombre": "Cazanova Online",
            "url": "https://cazanovaonline.mx/products/perfume-1",
            "precio_objetivo": 3500.0,
        }
        msg = format_price_alert(
            with_name, 2790.0, seller="Cazanova Online", seller_status="official"
        )
        self.assertIn("Cazanova Online", msg)
        self.assertIn("Tienda directa ✅", msg)

        without_name = {
            "id": "p3",
            "nombre": "YSL Y EDP",
            "tienda": "oficial",
            "url": "https://www.cazanovaonline.mx/products/perfume-1",
            "precio_objetivo": 3500.0,
        }
        self.assertIn("cazanovaonline.mx", format_price_alert(without_name, 2790.0))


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

            def fake_alert(
                product: dict,
                current_price: float,
                seller: str | None = None,
                seller_status: str | None = None,
            ) -> bool:
                sent_prices.append(current_price)
                return True

            with (
                patch("main.get_offer", return_value=PriceResult(price=price, seller="Amazon México")),
                patch("main.send_price_alert", side_effect=fake_alert),
            ):
                code = bot_main.run_check(
                    self.products_path,
                    self.state_path,
                    test_mode=False,
                    delay_range=(0.0, 0.0),
                    trusted_sellers_path=TRUSTED_SELLERS_PATH,
                    wishlist_path=None,
                )
            self.assertEqual(code, 0)
            return sent_prices

        self.assertEqual(run_with_price(2400.0), [2400.0])
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(state["perfume-amazon"]["last_notified_price"], 2400.0)

        self.assertEqual(run_with_price(2400.0), [])
        self.assertEqual(run_with_price(2450.0), [])
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(state["perfume-amazon"]["last_notified_price"], 2400.0)

        self.assertEqual(run_with_price(2200.0), [2200.0])
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(state["perfume-amazon"]["last_notified_price"], 2200.0)

        self.assertEqual(run_with_price(2800.0), [])
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertNotIn("perfume-amazon", state)

        self.assertEqual(run_with_price(2490.0), [2490.0])
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(state["perfume-amazon"]["last_notified_price"], 2490.0)

    def test_untrusted_seller_skips_alert_and_state(self) -> None:
        self.products_path.write_text(json.dumps([self.products[0]]), encoding="utf-8")
        with (
            patch(
                "main.get_offer",
                return_value=PriceResult(price=1800.0, seller="Perfumes Dudosos MX"),
            ),
            patch("main.send_price_alert") as mock_alert,
        ):
            code = bot_main.run_check(
                self.products_path,
                self.state_path,
                test_mode=False,
                delay_range=(0.0, 0.0),
                trusted_sellers_path=TRUSTED_SELLERS_PATH,
                wishlist_path=None,
            )
        self.assertEqual(code, 0)
        mock_alert.assert_not_called()
        self.assertEqual(json.loads(self.state_path.read_text(encoding="utf-8")), {})

    def test_caution_seller_respects_permitir_consideracion_flag(self) -> None:
        ml_product = dict(self.products[1])
        self.products_path.write_text(json.dumps([ml_product]), encoding="utf-8")

        # Por defecto bloquear "Protop"
        with (
            patch("main.get_offer", return_value=PriceResult(price=1500.0, seller="Protop")),
            patch("main.send_price_alert") as mock_alert,
        ):
            bot_main.run_check(
                self.products_path,
                self.state_path,
                test_mode=False,
                delay_range=(0.0, 0.0),
                trusted_sellers_path=TRUSTED_SELLERS_PATH,
                wishlist_path=None,
            )
        mock_alert.assert_not_called()

        # Con permitir_consideracion=True sí notifica con estado 'caution'
        ml_product["permitir_consideracion"] = True
        self.products_path.write_text(json.dumps([ml_product]), encoding="utf-8")
        with (
            patch("main.get_offer", return_value=PriceResult(price=1500.0, seller="Protop")),
            patch("main.send_price_alert", return_value=True) as mock_alert,
        ):
            bot_main.run_check(
                self.products_path,
                self.state_path,
                test_mode=False,
                delay_range=(0.0, 0.0),
                trusted_sellers_path=TRUSTED_SELLERS_PATH,
                wishlist_path=None,
            )
        mock_alert.assert_called_once_with(
            ml_product, 1500.0, seller="Protop", seller_status="caution"
        )

    def test_amazon_captcha_does_not_stop_mercadolibre(self) -> None:
        def fake_get_offer(tienda: str, url: str, product: dict | None = None) -> PriceResult:
            if tienda == "amazon":
                raise CaptchaBlockedError("CAPTCHA detectado")
            return PriceResult(price=1550.0, seller="Bellaroma")

        sent_products: list[str] = []

        def fake_alert(
            product: dict,
            current_price: float,
            seller: str | None = None,
            seller_status: str | None = None,
        ) -> bool:
            sent_products.append(product["id"])
            return True

        with (
            patch("main.get_offer", side_effect=fake_get_offer),
            patch("main.send_price_alert", side_effect=fake_alert),
        ):
            code = bot_main.run_check(
                self.products_path,
                self.state_path,
                test_mode=False,
                delay_range=(0.0, 0.0),
                trusted_sellers_path=TRUSTED_SELLERS_PATH,
                wishlist_path=None,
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
            patch(
                "main.get_offer",
                side_effect=[
                    PriceResult(price=2200.0, seller="Amazon México"),
                    PriceResult(price=1800.0, seller="Arome México"),
                ],
            ),
            patch("main.send_test_message", return_value=True) as mock_test_msg,
            redirect_stdout(stdout_buf),
        ):
            code = bot_main.run_check(
                self.products_path,
                self.state_path,
                test_mode=True,
                delay_range=(0.0, 0.0),
                trusted_sellers_path=TRUSTED_SELLERS_PATH,
                wishlist_path=None,
            )

        self.assertEqual(code, 0)
        mock_test_msg.assert_called_once()
        output = stdout_buf.getvalue()
        self.assertIn("Dior Sauvage 100ml", output)
        self.assertIn("$2,200.00 MXN", output)
        self.assertIn("Amazon México [confiable]", output)
        self.assertIn("Versace Eros 100ml", output)
        self.assertEqual(self.state_path.read_text(encoding="utf-8"), initial_state)


class TestWishlistSearcher(unittest.TestCase):
    def setUp(self) -> None:
        self.wishlist = {
            item["id"]: item
            for item in json.loads(WISHLIST_PATH.read_text(encoding="utf-8"))
        }

    def test_shopify_search_parsing(self) -> None:
        mock_resp = Mock(status_code=200)
        mock_resp.json.return_value = {
            "resources": {
                "results": {
                    "products": [
                        {
                            "title": "Valentino Uomo born In Roma Coral Fantasy Edt 100 Ml",
                            "price": "2682.00",
                            "url": "/products/coral-fantasy?_pos=1",
                            "available": True,
                        },
                        {
                            "title": "Agotado Coral Fantasy 100 Ml",
                            "price": "1900.00",
                            "url": "/products/agotado",
                            "available": False,
                        },
                    ]
                }
            }
        }
        with patch("searchers.requests.get", return_value=mock_resp):
            matches = search_shopify_store(
                "sohrelia.com", "sohrelia", "Sohrelia Perfumería", "coral fantasy"
            )
        self.assertEqual(len(matches), 2)
        self.assertTrue(matches[0].in_stock)
        self.assertEqual(matches[0].url, "https://sohrelia.com/products/coral-fantasy")
        self.assertFalse(matches[1].in_stock)

    def test_woocommerce_search_parsing(self) -> None:
        mock_resp = Mock(status_code=200)
        mock_resp.json.return_value = [
            {
                "name": "Azzaro The Most Wanted Parfum 100 ml",
                "permalink": "https://www.bellaroma.mx/azzaro-tmw-parfum/",
                "prices": {"price": "219950", "currency_minor_unit": 2},
                "is_in_stock": True,
            },
            {
                "name": "Azzaro Agotado 100 ml",
                "permalink": "https://www.bellaroma.mx/azzaro-agotado/",
                "prices": {"price": "150000", "currency_minor_unit": 2},
                "is_in_stock": False,
            },
        ]
        with patch("searchers.requests.get", return_value=mock_resp):
            matches = search_woocommerce_store(
                "bellaroma.mx", "bellaroma", "Bellaroma", "azzaro"
            )
        self.assertEqual(len(matches), 2)
        self.assertEqual(matches[0].price, 2199.5)
        self.assertTrue(matches[0].in_stock)
        self.assertFalse(matches[1].in_stock)

    def test_tiendanube_search_parsing_and_stock_detection(self) -> None:
        html = """
        <html><body>
          <div class="js-item-product" data-product-id="1">
            <a href="/productos/coral-fantasy-100ml/">
              <span class="js-item-name">Valentino Coral Fantasy 100 ml EDT</span>
            </a>
            <span class="js-price-display">$1,899.00</span>
            <span class="js-item-no-stock">SIN STOCK</span>
          </div>
          <div class="js-item-product" data-product-id="2">
            <a href="/productos/azzaro-parfum-100ml/">
              <span class="js-item-name">Azzaro The Most Wanted Parfum 100 ml</span>
            </a>
            <span class="js-price-display">$1,999.00</span>
          </div>
        </body></html>
        """
        mock_resp = Mock(status_code=200, text=html)
        with patch("searchers.requests.get", return_value=mock_resp):
            matches = search_tiendanube_store(
                "starlanperfumes.com", "starlan", "Starlan Perfumes", "perfume"
            )
        self.assertEqual(len(matches), 2)
        self.assertFalse(matches[0].in_stock)
        self.assertTrue(matches[1].in_stock)
        self.assertEqual(matches[1].price, 1999.0)
        self.assertEqual(
            matches[1].url,
            "https://starlanperfumes.com/productos/azzaro-parfum-100ml/",
        )

    def test_strict_filtering_accepts_real_titles_and_rejects_noise(self) -> None:
        ysl_item = self.wishlist["ysl-y-edp-100ml"]
        mancera_item = self.wishlist["mancera-french-riviera-120ml"]
        coral_item = self.wishlist["valentino-coral-fantasy-100ml"]
        azzaro_item = self.wishlist["azzaro-tmw-parfum-100ml"]

        # Real live titles accepted
        self.assertTrue(
            matches_wishlist_item(
                SearchMatch("arome", "Arome", "Perfume Y para Hombre de Yves Saint Laurent EDP 100ML", 3386.0, "https://arome.mx/products/y-hombre-edp"),
                ysl_item,
            )
        )
        self.assertTrue(
            matches_wishlist_item(
                SearchMatch("cazanova", "Cazanova", "Perfume Azzaro The Most Wanted Parfum", 2338.0, "https://cazanovaonline.mx/products/azzaro-100ml-edp"),
                azzaro_item,
            )
        )
        self.assertTrue(
            matches_wishlist_item(
                SearchMatch("cazanova", "Cazanova", "Perfume Mancera French Riviera EDP", 2790.0, "https://cazanovaonline.mx/products/perfume-1"),
                mancera_item,
            )
        )
        self.assertTrue(
            matches_wishlist_item(
                SearchMatch("sohrelia", "Sohrelia", "Valentino Uomo born In Roma Coral Fantasy Edt 100 Ml", 2682.0, "https://sohrelia.com/products/coral-100"),
                coral_item,
            )
        )

        # Noise rejected
        rejected_cases = [
            (SearchMatch("s", "S", "Decant Mancera French Riviera 10 ml", 450.0, "https://x.com/p"), mancera_item),
            (SearchMatch("s", "S", "Tester Mancera French Riviera 120 ml", 1800.0, "https://x.com/p"), mancera_item),
            (SearchMatch("s", "S", "Set Valentino Coral Fantasy 100 ml", 2100.0, "https://x.com/p"), coral_item),
            (SearchMatch("s", "S", "Perfume French Riviera For Him de Carlo Corinto 100ml", 499.0, "https://x.com/p"), mancera_item),
            (SearchMatch("s", "S", "Perfume Mancera French Riviera 60ml EDP", 2100.0, "https://x.com/p"), mancera_item),
            (SearchMatch("s", "S", "Valentino Donna Born In Roma Coral Fantasy 100 ml", 2200.0, "https://x.com/p"), coral_item),
            (SearchMatch("s", "S", "Azzaro The Most Wanted Intense 100ml EDP", 1800.0, "https://x.com/p"), azzaro_item),
            (SearchMatch("s", "S", "Azzaro The Most Wanted Parfum 100ml", 1900.0, "https://x.com/p", in_stock=False), azzaro_item),
            (SearchMatch("s", "S", "Azzaro The Most Wanted Parfum 100ml", 150.0, "https://x.com/p"), azzaro_item),
        ]
        for match, item in rejected_cases:
            with self.subTest(title=match.title, item=item["id"]):
                self.assertFalse(matches_wishlist_item(match, item))

    def test_search_wishlist_item_survives_store_error(self) -> None:
        stores = [
            {"id": "bad", "nombre": "Falla", "dominio": "bad.example", "plataforma": "shopify"},
            {"id": "ok", "nombre": "Sohrelia", "dominio": "sohrelia.com", "plataforma": "shopify"},
        ]

        def fake_dispatch(store: dict, query: str, timeout: int = 15) -> list[SearchMatch]:
            if store["id"] == "bad":
                raise RuntimeError("timeout")
            return [
                SearchMatch("ok", "Sohrelia", "Azzaro The Most Wanted Parfum 100 ml", 1950.0, "https://sohrelia.com/p/1"),
                SearchMatch("ok", "Sohrelia", "Azzaro The Most Wanted Parfum 100 ml Promo", 1899.0, "https://sohrelia.com/p/2"),
            ]

        with patch("searchers._dispatch_store_search", side_effect=fake_dispatch):
            results = search_wishlist_item(
                self.wishlist["azzaro-tmw-parfum-100ml"],
                stores=stores,
                delay_range=(0.0, 0.0),
            )
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].price, 1899.0)

    def test_run_check_wishlist_alerts_and_antispam(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            products_path = root / "products.json"
            state_path = root / "state.json"
            wishlist_path = root / "wishlist.json"
            products_path.write_text("[]", encoding="utf-8")
            state_path.write_text("{}", encoding="utf-8")
            wishlist_path.write_text(
                json.dumps([self.wishlist["azzaro-tmw-parfum-100ml"]]),
                encoding="utf-8",
            )
            match = SearchMatch(
                "cazanova",
                "Cazanova Online",
                "Azzaro The Most Wanted Parfum 100 ml",
                1950.0,
                "https://cazanovaonline.mx/products/azzaro-tmw-parfum",
            )

            with (
                patch("main.search_wishlist_item", return_value=[match]),
                patch("main.send_price_alert", return_value=True) as mock_alert,
            ):
                bot_main.run_check(
                    products_path,
                    state_path,
                    delay_range=(0.0, 0.0),
                    trusted_sellers_path=TRUSTED_SELLERS_PATH,
                    wishlist_path=wishlist_path,
                )
                self.assertEqual(mock_alert.call_count, 1)

                # Segunda ejecución al mismo precio -> anti-spam omite alerta.
                bot_main.run_check(
                    products_path,
                    state_path,
                    delay_range=(0.0, 0.0),
                    trusted_sellers_path=TRUSTED_SELLERS_PATH,
                    wishlist_path=wishlist_path,
                )
                self.assertEqual(mock_alert.call_count, 1)

            saved_state = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(
                saved_state["wishlist:azzaro-tmw-parfum-100ml:cazanova"]["last_notified_price"],
                1950.0,
            )

    def test_shopify_multivariant_resolves_exact_ml_and_stock(self) -> None:
        base_match = SearchMatch(
            store_id="cazanova",
            store_name="Cazanova Online",
            title="Perfume Mancera French Riviera EDP",
            price=2360.0,
            url="https://cazanovaonline.mx/products/perfume-1",
            in_stock=True,
            has_multiple_prices=True,
        )
        out_resp = Mock(status_code=200)
        out_resp.json.return_value = {
            "variants": [
                {"title": "120 ml", "price": 279000, "available": False},
                {"title": "60 ml", "price": 236000, "available": True},
            ]
        }
        with patch("searchers.requests.get", return_value=out_resp):
            resolved = resolve_shopify_ml_variant(base_match, 120)
        self.assertIsNotNone(resolved)
        assert resolved is not None
        self.assertEqual(resolved.price, 2790.0)
        self.assertFalse(resolved.in_stock)

        # search_wishlist_item debe descartar 120 ml agotado y NO alertar con $2,360 (60 ml).
        stores = [
            {
                "id": "cazanova",
                "nombre": "Cazanova Online",
                "dominio": "cazanovaonline.mx",
                "plataforma": "shopify",
            }
        ]
        with (
            patch("searchers._dispatch_store_search", return_value=[base_match]),
            patch("searchers.requests.get", return_value=out_resp),
        ):
            results = search_wishlist_item(
                self.wishlist["mancera-french-riviera-120ml"],
                stores=stores,
                delay_range=(0.0, 0.0),
            )
        self.assertEqual(results, [])

        # Si 120 ml sí está disponible, devuelve su precio exacto.
        in_resp = Mock(status_code=200)
        in_resp.json.return_value = {
            "variants": [
                {"title": "120 ml", "price": 235000, "available": True},
                {"title": "60 ml", "price": 199000, "available": True},
            ]
        }
        with (
            patch("searchers._dispatch_store_search", return_value=[base_match]),
            patch("searchers.requests.get", return_value=in_resp),
        ):
            results = search_wishlist_item(
                self.wishlist["mancera-french-riviera-120ml"],
                stores=stores,
                delay_range=(0.0, 0.0),
            )
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].price, 2350.0)
        self.assertTrue(results[0].in_stock)

    def test_multi_ml_list_matching_and_shopify_variant_selection(self) -> None:
        le_male = self.wishlist["jpg-le-male-le-parfum-125-200ml"]
        vph = self.wishlist["versace-pour-homme-100ml"]
        hawas = self.wishlist["rasasi-hawas-verde-100ml"]
        halloween = self.wishlist["halloween-man-x-100-125ml"]

        # Le Male Le Parfum acepta 125 y 200 ml, rechaza 75 ml y Elixir.
        self.assertTrue(
            matches_wishlist_item(
                SearchMatch("s", "S", "JPG Le Male Le Parfum 125 ml", 1550.0, "https://x.com/p"),
                le_male,
            )
        )
        self.assertTrue(
            matches_wishlist_item(
                SearchMatch("s", "S", "JPG Le Male Le Parfum 200 ml", 1590.0, "https://x.com/p"),
                le_male,
            )
        )
        self.assertFalse(
            matches_wishlist_item(
                SearchMatch("s", "S", "JPG Le Male Le Parfum 75 ml", 1200.0, "https://x.com/p"),
                le_male,
            )
        )
        self.assertFalse(
            matches_wishlist_item(
                SearchMatch("s", "S", "JPG Le Male Elixir 125 ml", 1500.0, "https://x.com/p"),
                le_male,
            )
        )

        # Versace Pour Homme rechaza Dylan Blue.
        self.assertFalse(
            matches_wishlist_item(
                SearchMatch("s", "S", "Versace Pour Homme Dylan Blue 100 ml", 950.0, "https://x.com/p"),
                vph,
            )
        )

        # Hawas Verde acepta Verde y Green, rechaza Tropical y Duo.
        self.assertTrue(
            matches_wishlist_item(
                SearchMatch("s", "S", "Rasasi Hawas Verde 100 ml", 790.0, "https://x.com/p"),
                hawas,
            )
        )
        self.assertTrue(
            matches_wishlist_item(
                SearchMatch("s", "S", "Perfume Árabe Rasasi Hawas Green Hombre EDP 100ml", 780.0, "https://x.com/p"),
                hawas,
            )
        )
        self.assertFalse(
            matches_wishlist_item(
                SearchMatch("s", "S", "Rasasi Hawas Tropical 100 ml", 700.0, "https://x.com/p"),
                hawas,
            )
        )
        self.assertFalse(
            matches_wishlist_item(
                SearchMatch("s", "S", "Duo Hawas Verde y Odyssey Aqua de 100 ML", 750.0, "https://x.com/p"),
                hawas,
            )
        )

        # Halloween Man X acepta título real 125 ml y rechaza Mystery.
        self.assertTrue(
            matches_wishlist_item(
                SearchMatch("s", "S", "J. Del Pozo Halloween X Eau De Toilette 125 Ml Para Hombre", 590.0, "https://x.com/p"),
                halloween,
            )
        )
        self.assertFalse(
            matches_wishlist_item(
                SearchMatch("s", "S", "Halloween Man Mystery 125 ml", 550.0, "https://x.com/p"),
                halloween,
            )
        )

        # Variante Shopify multi-ml elige la más barata en stock dentro de [125, 200] e ignora 75 ml.
        base_match = SearchMatch(
            store_id="cazanova",
            store_name="Cazanova Online",
            title="JPG Le Male Le Parfum",
            price=1100.0,
            url="https://cazanovaonline.mx/products/le-male-le-parfum",
            in_stock=True,
            has_multiple_prices=True,
        )
        resp = Mock(status_code=200)
        resp.json.return_value = {
            "variants": [
                {"title": "75 ml", "price": 110000, "available": True},
                {"title": "125 ml", "price": 159000, "available": True},
                {"title": "200 ml", "price": 152000, "available": True},
            ]
        }
        with patch("searchers.requests.get", return_value=resp):
            picked = resolve_shopify_ml_variant(base_match, [125, 200])
        self.assertIsNotNone(picked)
        assert picked is not None
        self.assertEqual(picked.price, 1520.0)
        self.assertIn("200 ml", picked.title)


if __name__ == "__main__":
    unittest.main()
