# Trading autónomo

Sistema de trading que corre solo en GitHub Actions contra una **cuenta de práctica de Interactive Brokers**,
con un dashboard en Streamlit.

- **Estrategia diaria** en ETFs del S&P 500 y del Nasdaq-100 (1x, 2x y 3x), con refugio en bonos del Tesoro.
  Decide a las 15:40 de Nueva York y opera al cierre (órdenes MOC).
- **100 % autónomo**: cada día hábil un workflow levanta IB Gateway en un contenedor, entra con la cuenta de
  práctica, manda las órdenes y guarda todo en `datos/`. Festivos y cierres anticipados se manejan solos.
- **Dashboard**: resumen del bot, estrategia y backtest, operaciones, simulador de portafolios y estado del sistema.

Para ponerlo a andar: **[GUIA.md](GUIA.md)**.

## La estrategia

| Regla | Detalle |
|---|---|
| Tendencia S&P 500 | SPY contra su SMA 200 con banda de 4 % → S&P a 2x (SSO) |
| Tendencia Nasdaq-100 | QQQ contra su SMA 100 con banda de 2 % → 2x (QLD) si la volatilidad de 20 días < 20 %, si no 1x (QQQ) |
| Reversión a la media | RSI(2) del S&P < 10 con el S&P arriba de su SMA 200 → +1x a ambos índices (UPRO / TQQQ) hasta que el S&P cierre arriba del máximo de ayer o pasen 10 días |
| Refugio | Lo que no está en acciones: TLT si está arriba de su SMA 200; si no, BIL |
| Pesos | 50 % S&P / 50 % Nasdaq; opera solo si cambia la señal o algo se desvía más de 5 puntos |

Reglas elegidas **solo con 1986-2009** y congeladas (`investigacion/resultados/finalistas.json`) antes de probarlas en
2010-2026. Resultados con costos de IBKR para 1,000 USD:

| Periodo | Estrategia | Caída máx. | SPY | QQQ |
|---|---|---|---|---|
| Diseño 1986-2009 | 19.1 % | −38.9 % | 8.9 % | 11.3 % |
| Validación 2010-2026 (ETFs reales) | 15.7 % | −43.5 % | 13.9 % | 18.6 % |
| Completo 1986-2026 | 17.4 % | −43.5 % | 10.9 % (−55 %) | 14.2 % (−83 %) |

Decidir a las 15:40 en vez de con el cierre oficial costó cerca de 1 punto al año en 2016-2026
(`investigacion/precio_previo.py`). Los rendimientos pasados no garantizan los futuros.

## Estructura

```
app.py                  dashboard (streamlit run app.py)
sistema/
  estrategia.py         reglas (funciones puras, las mismas para backtest y bot)
  backtest.py           backtest largo con ETFs sintéticos antes de que existieran los reales
  datos.py              precios de Yahoo en CSV (solo se agregan días) y ajuste por dividendos
  operar.py             sesión diaria del bot (señal, órdenes, ejecuciones)
  broker.py             IBKR (ib_async) con candados de seguridad + broker simulado
  libro.py              contabilidad del capital virtual del bot
  horario.py            ¿le toca operar a esta corrida? (sin dependencias)
  calendario.py         calendario de NYSE
  diario.py             trabajo de después del cierre (datos, backtest, valuación)
  portafolio.py         optimización de portafolios (pestaña Portafolio)
datos/
  mercado/              precios diarios
  estrategia/           backtest y señal teórica
  bot/                  estado, operaciones, valor diario y bitácoras del bot
investigacion/          cómo se eligió la estrategia (los datos crudos no se suben)
tests/                  pruebas (python -m pytest)
```

## Comandos

```bash
pip install -r requirements.txt
streamlit run app.py                    # dashboard
python -m sistema.operar --simulado     # una sesión con broker simulado (datos/simulado)
python -m sistema.diario                # actualizar datos y backtest
python -m pytest -q                     # pruebas
```
