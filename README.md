# Bot de Telegram — Monitor de Precios de Perfumes (MX)

Bot ligero en Python que revisa periódicamente precios de perfumes en **Amazon México**, **Mercado Libre México** y **tiendas oficiales / perfumerías web confiables**, y envía alertas por Telegram cuando bajan de tu precio objetivo. Está diseñado para ejecutarse gratis cada 15 minutos en **GitHub Actions** sin necesidad de un servidor 24/7.

## Estructura del proyecto

```text
perfume-price-bot/
├── .github/
│   └── workflows/
│       └── check_prices.yml   # Cron cada 15 min + auto-commit de state.json
├── scrapers/
│   ├── __init__.py            # Despacho unificado get_price()
│   ├── base.py                # Encabezados de navegador, fetch y parse_price()
│   ├── amazon.py              # Amazon MX (Keepa API opcional + fallback HTML/CAPTCHA)
│   ├── mercadolibre.py        # Mercado Libre MX (API OAuth opcional + fallback HTML)
│   └── official.py            # Tiendas oficiales (Shopify JSON, JSON-LD, meta, CSS)
├── tests/
│   └── test_bot.py            # Pruebas unitarias offline (sin red)
├── main.py                    # Orquestador, lógica anti-spam y CLI (--test)
├── notifier.py                # Envío de mensajes Markdown vía Telegram API
├── searchers.py               # Búsqueda automática en 7 tiendas confiables
├── sellers.py                 # Filtro de vendedores confiables anti-imitaciones
├── trusted_sellers.json       # Lista Don Michi 5.0 (Amazon MX y Mercado Libre MX)
├── wishlist.json              # Perfumes buscados automáticamente en tiendas confiables
├── products.json              # Lista configurable de URLs directas (ej. Amazon MX)
├── state.json                 # Memoria anti-spam (se versiona en git)
├── requirements.txt
├── .env.example
└── .gitignore
```

## 1. Configurar productos (`products.json`)

Edita `products.json` con los perfumes que quieres monitorear. Campos obligatorios: `id`, `nombre`, `tienda`, `url` y `precio_objetivo`.

Valores válidos para `tienda`:
- `"amazon"`: Amazon México (acepta campo opcional `"asin"`).
- `"mercadolibre"`: Mercado Libre México (acepta campo opcional `"item_id"`).
- `"oficial"` o `"web"`: tiendas oficiales o perfumerías en línea (ej. Shopify, Schema.org JSON-LD, OpenGraph). Acepta campos opcionales:
  - `"tienda_nombre"`: nombre legible para la alerta de Telegram (si se omite, se usa el dominio).
  - `"variant"`: texto para elegir una variante específica en tiendas Shopify (ej. `"100 ml"`).
  - `"selector"`: selector CSS personalizado si el sitio no usa JSON-LD ni Shopify.

Ejemplo:

```json
{
  "id": "ysl-y-edp-100ml-oficial",
  "nombre": "Yves Saint Laurent Y Eau de Parfum 100ml",
  "tienda": "oficial",
  "tienda_nombre": "Perfumes de Marca MX",
  "url": "https://perfumesdemarca.com.mx/products/y-eau-de-parfum-de-yves-saint-laurent-100-ml-edp-para-caballero",
  "precio_objetivo": 3000.0
}
```

## 2. Búsqueda automática multi-tienda (`wishlist.json`)

En [wishlist.json](wishlist.json) puedes definir un perfume una sola vez y el bot lo busca automáticamente cada 15 minutos (en paralelo por tienda) en **7 tiendas web confiables** de la lista **Don Michi 5.0**:

- **Shopify:** Sohrelia Perfumería (`sohrelia.com`), Cazanova Online (`cazanovaonline.mx`), Arome México (`arome.mx`), Aromica (`aromica.mx`).
- **WooCommerce:** Bellaroma (`bellaroma.mx`).
- **Tiendanube:** Amora The Beauty Market (`amoramarket.com.mx`), Starlan Perfumes (`starlanperfumes.com`).

Reglas de precisión automáticas:
- Solo considera productos **con stock disponible** y precio >= `precio_minimo` (default `$400 MXN`).
- Descarta automáticamente `decant`, `tester`, `muestra`, `mini`, `set`, `estuche`, `desodorante`, `refill`, `imitacion`, etc.
- Valida `palabras_requeridas`, `palabras_excluidas` y el tamaño exacto en `ml` para no mezclar versiones (ej. 60ml vs 100ml, EDT vs EDP vs Parfum).
- Cada combinación `perfume + tienda` mantiene su propia memoria anti-spam en `state.json`.

## 3. Filtro de vendedores confiables (`trusted_sellers.json`)

Para evitar alertas de imitaciones en Amazon México y Mercado Libre México, el bot verifica el vendedor contra [trusted_sellers.json](trusted_sellers.json) (lista **Don Michi Ofertas 5.0**):

- **`"solo_vendedores_confiables": true`** *(por defecto)*: solo envía alerta si el vendedor detectado está en la lista confiable de esa tienda. Si no coincide o no se pudo identificar, omite la alerta y lo registra en los logs sin modificar `state.json`.
- **`"permitir_consideracion": false`** *(por defecto)*: los vendedores marcados *"A consideración personal"* (`Protop`, `Compra Increible`) se omiten salvo que pongas `true` en ese producto.
- Las tiendas directas (`"tienda": "oficial"`) se consideran confiables automáticamente y muestran la etiqueta **Tienda directa ✅** en Telegram.

## 3. Evitar bloqueos antibots con APIs oficiales (opcional)

Amazon y Mercado Libre suelen bloquear scraping HTML desde servidores en la nube. Si configuras estas variables en `.env` (local) y en **GitHub Secrets**, el bot usará automáticamente sus APIs sin scraping:

- **Amazon México (Keepa API):**
  - `KEEPA_API_KEY`: consulta el precio en `amazon.com.mx` (`domain=11`) usando el ASIN de la URL (Buy Box → Amazon → Nuevo).
- **Mercado Libre México (API oficial OAuth):**
  - `MELI_ACCESS_TOKEN`: token directo para `api.mercadolibre.com`.
  - Opcionalmente agrega `MELI_CLIENT_ID`, `MELI_CLIENT_SECRET` y `MELI_REFRESH_TOKEN` para que el bot renueve automáticamente el `access_token` cuando expire (`HTTP 401`).

## 3. Obtener credenciales de Telegram

1. **Crear el bot y obtener `TELEGRAM_TOKEN`:**
   - Abre Telegram y busca `@BotFather`.
   - Envía `/newbot`, sigue los pasos y copia el token generado.
2. **Obtener `TELEGRAM_CHAT_ID`:**
   - Envía cualquier mensaje a tu nuevo bot (obligatorio para iniciar la conversación).
   - Abre en el navegador: `https://api.telegram.org/bot<TU_TOKEN>/getUpdates`
   - Copia el valor numérico de `message.chat.id`.

## 4. Instalación y prueba local

### Windows (PowerShell)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
```

### Linux / macOS

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

### Ejecutar pruebas

```bash
# Modo prueba: imprime precios en consola, envía mensaje de prueba y no toca state.json
python main.py --test

# Ejecución normal (evalúa alertas y actualiza state.json si aplica)
python main.py

# Pruebas unitarias offline
python -m unittest discover -s tests -v
```

## 5. Desplegar en GitHub Actions

1. Sube este proyecto a un repositorio de GitHub (público o privado).
2. Ve a **Settings → Secrets and variables → Actions → New repository secret**.
3. Crea los secrets obligatorios:
   - `TELEGRAM_TOKEN`
   - `TELEGRAM_CHAT_ID`
   - *(Opcionales)* `KEEPA_API_KEY`, `MELI_ACCESS_TOKEN`, `MELI_CLIENT_ID`, `MELI_CLIENT_SECRET`, `MELI_REFRESH_TOKEN`
4. Asegúrate de que en **Settings → Actions → General → Workflow permissions** esté habilitado **Read and write permissions**.
5. Ve a la pestaña **Actions**, selecciona **Monitorear precios de perfumes** y pulsa **Run workflow**.

El workflow se ejecutará automáticamente cada 15 minutos (`*/15 * * * *`) y solo hará commit cuando `state.json` cambie.
