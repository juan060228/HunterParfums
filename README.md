# Bot de Telegram — Monitor de Precios de Perfumes (MX)

Bot ligero en Python que revisa periódicamente precios de perfumes en **Amazon México** y **Mercado Libre México**, y envía alertas por Telegram cuando bajan de tu precio objetivo. Está diseñado para ejecutarse gratis cada hora en **GitHub Actions** sin necesidad de un servidor 24/7.

## Estructura del proyecto

```text
perfume-price-bot/
├── .github/
│   └── workflows/
│       └── check_prices.yml   # Cron cada hora + auto-commit de state.json
├── scrapers/
│   ├── __init__.py            # Despacho unificado get_price()
│   ├── base.py                # Encabezados de navegador, fetch y parse_price()
│   ├── amazon.py              # Scraper de Amazon México + detección de CAPTCHA
│   └── mercadolibre.py        # Scraper de Mercado Libre México
├── tests/
│   └── test_bot.py            # Pruebas unitarias offline (sin red)
├── main.py                    # Orquestador, lógica anti-spam y CLI (--test)
├── notifier.py                # Envío de mensajes Markdown vía Telegram API
├── products.json              # Lista configurable de perfumes a monitorear
├── state.json                 # Memoria anti-spam (se versiona en git)
├── requirements.txt
├── .env.example
└── .gitignore
```

## 1. Configurar productos (`products.json`)

Edita `products.json` con los perfumes que quieres monitorear. Cada elemento debe incluir:

```json
{
  "id": "identificador-unico",
  "nombre": "Nombre del Perfume 100ml",
  "tienda": "amazon",
  "url": "https://www.amazon.com.mx/dp/XXXXXXXXXX",
  "precio_objetivo": 2500.0
}
```

Valores válidos para `tienda`: `"amazon"` o `"mercadolibre"`.

## 2. Obtener credenciales de Telegram

1. **Crear el bot y obtener `TELEGRAM_TOKEN`:**
   - Abre Telegram y busca `@BotFather`.
   - Envía `/newbot`, sigue los pasos y copia el token generado.
2. **Obtener `TELEGRAM_CHAT_ID`:**
   - Envía cualquier mensaje a tu nuevo bot (obligatorio para iniciar la conversación).
   - Abre en el navegador: `https://api.telegram.org/bot<TU_TOKEN>/getUpdates`
   - Copia el valor numérico de `message.chat.id`.

## 3. Instalación y prueba local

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

Edita `.env` con tus credenciales reales:

```env
TELEGRAM_TOKEN=123456789:ABCdef...
TELEGRAM_CHAT_ID=987654321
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

## 4. Desplegar en GitHub Actions

1. Sube este proyecto a un repositorio de GitHub (público o privado).
2. Ve a **Settings → Secrets and variables → Actions → New repository secret**.
3. Crea los siguientes dos secrets:
   - `TELEGRAM_TOKEN`
   - `TELEGRAM_CHAT_ID`
4. Asegúrate de que en **Settings → Actions → General → Workflow permissions** esté habilitado **Read and write permissions** (necesario para hacer commit automático de `state.json`).
5. Ve a la pestaña **Actions**, selecciona **Monitorear precios de perfumes** y pulsa **Run workflow** para validar la primera ejecución manual.

El workflow se ejecutará automáticamente cada hora (`0 * * * *`) y solo hará commit cuando `state.json` cambie.
