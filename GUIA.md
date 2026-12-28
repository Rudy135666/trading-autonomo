# Guía para ponerlo a andar

Todo corre en GitHub; no necesitas tu laptop ni un servidor. Solo hay 3 pasos que tienes que hacer tú.

**Cómo es un día del bot (hora de Nueva York):**

| Hora | Qué hace |
|---|---|
| 9:18 | Levanta IB Gateway con tu cuenta de práctica y prepara el día |
| 9:35 | Acciones en juego: busca las de volumen anormal (casi siempre con noticias) y pone órdenes stop con protección |
| 10:00-15:30 | Momentum del Nasdaq: cada media hora decide largo, corto o fuera (QQQM) |
| 15:40 | Cierra todo lo intradía (órdenes al cierre) y decide la estrategia diaria de ETFs |
| 16:05 | Registra ejecuciones y valor del día |

## 1. Guardar el usuario y la contraseña de tu cuenta de práctica (5 min)

La cuenta de práctica (paper) de IBKR tiene **su propio usuario**, distinto al de tu cuenta real. Lo ves en
Client Portal → ícono de persona (arriba a la derecha) → Settings → *Paper Trading Account*. Ahí también puedes
cambiarle la contraseña.

En GitHub, en el repositorio `trading-autonomo`:

1. **Settings** → **Secrets and variables** → **Actions** → pestaña **Secrets** → **New repository secret**.
2. Nombre `IBKR_USUARIO`, valor: el usuario de la cuenta de práctica.
3. Otra vez **New repository secret**: nombre `IBKR_CLAVE`, valor: la contraseña de la cuenta de práctica.
4. Para los datos en tiempo real (gratis): `ALPACA_API_KEY` y `ALPACA_SECRET_KEY` de tu cuenta de práctica de Alpaca
   (Paper → API Keys). Alpaca solo da los precios; las órdenes van a IBKR.

Los secretos quedan cifrados: nadie los puede volver a ver (ni tú ni yo), solo los usa el contenedor de IB Gateway.
**No uses tu usuario de la cuenta real**: el bot se niega a operar cualquier cuenta que no empiece con "DU".

Opcional (pestaña **Variables** de la misma página):

| Variable | Para qué | Valor por defecto |
|---|---|---|
| `CAPITAL_USD` | capital virtual que maneja el bot dentro de la cuenta de práctica | 1000 |
| `BOT_PAUSA` | `SI` para que el bot no mande órdenes | (vacío) |
| `INTRADIA` | `NO` apaga el intradía (queda solo la estrategia diaria) | (vacío = encendido) |
| `CORTOS` | `NO` para operar solo compras | (vacío = con cortos) |

## 2. Probar la conexión (2 min)

GitHub → pestaña **Actions** → **Prueba de conexión con IBKR** → **Run workflow**. En 3-5 minutos debe terminar en
verde y mostrar "Conexión OK" con la cuenta `DU***`. No manda órdenes.

Si falla, revisa que el usuario sea el de la cuenta de práctica y que en IBKR tengas permiso para operar acciones y
ETFs de Estados Unidos (Settings → Trading Permissions). Para los ETFs apalancados IBKR puede pedir que aceptes un aviso
de productos complejos.

A partir de ahí el bot opera solo cada día hábil: abre a las 9:35 de Nueva York (8:35 en Ciudad de México en invierno,
7:35 en verano) y cierra lo intradía al cierre. Si un día falla, GitHub te manda un correo.

## 3. Publicar el dashboard (5 min, gratis)

1. Entra a **share.streamlit.io** e inicia sesión con tu cuenta de GitHub (autoriza el acceso a repositorios privados).
2. **Create app** → repositorio `Rudy135666/trading-autonomo`, rama `main`, archivo `app.py` → **Deploy**.
3. El dashboard se actualiza solo con cada commit del bot.

Para guardar la lista de empresas de la pestaña Portafolio directamente en GitHub desde el dashboard (opcional): crea un
token de GitHub de grano fino con permiso *Contents: Read and write* solo para este repositorio y ponlo en la app de
Streamlit (Settings → Secrets) como `GITHUB_TOKEN = "..."`. Sin token, la lista se guarda mientras la app esté encendida.

También lo puedes abrir en tu computadora: `pip install -r requirements.txt` y `streamlit run app.py`.

## Cómo pausarlo o apagarlo

- **Pausa** (sigue calculando, no manda órdenes): variable `BOT_PAUSA` = `SI`. Para reanudar, bórrala.
- **Apagado total**: Actions → **Operar** → botón `···` → *Disable workflow*.

## Qué esperar

- Con 1,000 USD la comisión mínima de IBKR (0.35 USD por orden) se come buena parte de lo que gana el intradía; con
  5,000 USD o más deja de pesar. Revisa la pestaña Intradía del dashboard para ver el efecto del capital.
- La estrategia diaria rindió 15-17 % al año en su historia con caídas de hasta −45 %.
  Unos meses de práctica sirven para confirmar que todo funciona y que las ejecuciones se parecen al backtest, no para
  saber si la estrategia "sirve": para eso hacen falta años.
- La cuenta de práctica trae alrededor de 1 millón de USD; el bot solo usa `CAPITAL_USD` y lleva su propia contabilidad.

## Minutos de GitHub Actions

El bot está conectado casi todo el día (unas 7 horas por día hábil). Eso solo es gratis con el repositorio **público**,
que tiene minutos ilimitados; tus secretos siguen ocultos. Si lo vuelves privado, los 2,000 minutos gratis se acaban en
pocos días: en ese caso crea la variable `INTRADIA` = `NO`.

## Antes de pasar a dinero real

- Al menos 2-3 meses en práctica sin errores y con ejecuciones parecidas al backtest.
- Con 1,000 USD IBKR abre cuenta de efectivo (la de margen pide 2,000): el bot vende y compra el mismo día al cierre,
  lo cual se permite, pero conviene confirmarlo con IBKR.
- Para dinero real hay que cambiar a la cuenta real en los secretos **y** crear la variable `DINERO_REAL` = `SI`.
  Sin las dos cosas el bot no opera. Consulta los impuestos con tu contador.
