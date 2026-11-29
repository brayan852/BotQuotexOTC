import os
import time
import logging
import threading
import asyncio
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from collections import Counter

import pandas as pd
import numpy as np
import ta

from telegram import Update
from telegram.ext import ApplicationBuilder, ContextTypes, CommandHandler
from twelvedata import TDClient


# ============================================================
# CONFIGURACION
# ============================================================

TZ = ZoneInfo("America/Santo_Domingo")

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
TD_API_KEY = os.getenv("TWELVEDATA_API_KEY")

# Opcional: identifica el chat autorizado. Si queda vacío, responde
# a cualquier usuario que pueda escribirle al bot.
TELEGRAM_ALLOWED_CHAT_ID = os.getenv("TELEGRAM_ALLOWED_CHAT_ID")

# En Render Web Service, PORT lo proporciona Render.
PORT = int(os.getenv("PORT", "8080"))

# 300 velas permiten calcular EMA 200 y disponer de historial adicional.
OUTPUTSIZE = 300

# Para evitar consumir llamadas de Twelve Data analizando demasiados
# marcos en todos los pares, MTF se comprueba en los 2 mejores candidatos.
MTF_TOP_CANDIDATES = 2

# El análisis se realiza después del cierre M15, con unos segundos
# de margen para que el proveedor publique la vela cerrada.
ESPERAR_DESPUES_DEL_CIERRE_SEGUNDOS = 3

# Cache corta para no repetir llamadas idénticas inmediatamente.
CACHE_SEGUNDOS = 45

# No se envía señal por debajo de estos umbrales.
PUNTAJE_MINIMO_ESTRATEGIAS = 80
PUNTAJE_MINIMO_LIBRE = 85
FILTROS_MINIMOS = 14
MIN_ESTRATEGIAS_COINCIDENTES = 2

TODOS_LOS_PARES = [
    "EUR/USD", "GBP/USD", "USD/JPY", "AUD/USD", "USD/CAD",
    "NZD/USD", "EUR/GBP", "EUR/JPY", "GBP/JPY", "AUD/JPY",
    "AUD/CAD", "AUD/NZD", "CAD/JPY", "NZD/JPY", "EUR/AUD",
    "EUR/CHF", "GBP/CHF", "USD/CHF"
]

if not BOT_TOKEN:
    raise RuntimeError("Falta la variable TELEGRAM_BOT_TOKEN en Render.")
if not TD_API_KEY:
    raise RuntimeError("Falta la variable TWELVEDATA_API_KEY en Render.")

td = TDClient(apikey=TD_API_KEY)

logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(message)s",
    level=logging.INFO
)
logger = logging.getLogger("bot_m15")

_cache_velas = {}
_cache_lock = threading.Lock()


# ============================================================
# SERVIDOR DE SALUD PARA RENDER
# ============================================================

class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path in ("/", "/health", "/healthz"):
            body = b"Bot Telegram M15 activo"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, format, *args):
        # Evita llenar los registros con cada comprobación de Render.
        return


def iniciar_servidor_salud():
    try:
        servidor = ThreadingHTTPServer(("0.0.0.0", PORT), HealthHandler)
        logger.info("Servidor de salud escuchando en el puerto %s", PORT)
        servidor.serve_forever()
    except Exception:
        logger.exception("No se pudo iniciar el servidor de salud")


# IMPORTANTE:
# Este endpoint permite que Render compruebe que el servicio responde.
# No garantiza impedir que Render suspenda un servicio gratuito.


# ============================================================
# DESCARGA Y LIMPIEZA DE VELAS DESDE TWELVE DATA
# ============================================================

INTERVALOS = {
    "5min": timedelta(minutes=5),
    "15min": timedelta(minutes=15),
    "30min": timedelta(minutes=30),
    "1h": timedelta(hours=1)
}


def _normalizar_dataframe(df):
    if df is None or not isinstance(df, pd.DataFrame) or df.empty:
        return None

    df = df.copy()
    df.columns = [str(c).lower().strip() for c in df.columns]

    requeridas = ["open", "high", "low", "close"]
    if not all(c in df.columns for c in requeridas):
        logger.warning("La respuesta no contiene OHLC. Columnas: %s", list(df.columns))
        return None

    for col in requeridas:
        df[col] = pd.to_numeric(df[col], errors="coerce")

    df = df.dropna(subset=requeridas)

    try:
        indice = pd.to_datetime(df.index, errors="coerce")
        df.index = indice
        df = df[~df.index.isna()]
        if df.index.tz is None:
            df.index = df.index.tz_localize(TZ)
        else:
            df.index = df.index.tz_convert(TZ)
    except Exception:
        logger.exception("No se pudo interpretar la fecha de las velas")
        return None

    df = df.sort_index()
    df = df[~df.index.duplicated(keep="last")]

    # Elimina velas con OHLC imposible o precios no positivos.
    df = df[
        (df["open"] > 0) &
        (df["high"] > 0) &
        (df["low"] > 0) &
        (df["close"] > 0) &
        (df["high"] >= df["low"])
    ]

    return df if not df.empty else None


def _solo_velas_cerradas(df, intervalo):
    """Conserva únicamente velas cuyo tiempo de cierre ya pasó."""
    if df is None or df.empty:
        return None

    duracion = INTERVALOS[intervalo]
    ahora = datetime.now(TZ)
    cierres = df.index + duracion
    resultado = df.loc[cierres <= ahora].copy()

    if resultado.empty:
        return None

    return resultado


def obtener_velas(simbolo, intervalo, forzar=False):
    clave = (simbolo, intervalo)
    ahora = time.time()

    with _cache_lock:
        guardado = _cache_velas.get(clave)
        if not forzar and guardado and ahora - guardado[0] < CACHE_SEGUNDOS:
            return guardado[1].copy()

    try:
        respuesta = td.time_series(
            symbol=simbolo,
            interval=intervalo,
            outputsize=OUTPUTSIZE,
            timezone="America/Santo_Domingo"
        ).as_pandas()

        df = _normalizar_dataframe(respuesta)
        if df is None:
            logger.warning("%s %s: Twelve Data devolvió datos vacíos o inválidos",
                           simbolo, intervalo)
            return None

        df = _solo_velas_cerradas(df, intervalo)
        if df is None:
            logger.warning("%s %s: todavía no hay velas cerradas disponibles",
                           simbolo, intervalo)
            return None

        with _cache_lock:
            _cache_velas[clave] = (ahora, df.copy())

        return df

    except Exception as exc:
        logger.warning("Error Twelve Data para %s %s: %s",
                       simbolo, intervalo, exc)
        return None


# ============================================================
# INDICADORES
# ============================================================

def calcular_indicadores(df):
    if df is None or len(df) < 220:
        return None

    df = df.copy()

    try:
        close = df["close"]
        high = df["high"]
        low = df["low"]

        df["ema9"] = ta.trend.ema_indicator(close, window=9)
        df["ema21"] = ta.trend.ema_indicator(close, window=21)
        df["ema50"] = ta.trend.ema_indicator(close, window=50)
        df["ema200"] = ta.trend.ema_indicator(close, window=200)

        macd = ta.trend.MACD(
            close, window_fast=12, window_slow=26, window_sign=9
        )
        df["macd"] = macd.macd()
        df["macd_signal"] = macd.macd_signal()
        df["macd_hist"] = macd.macd_diff()

        df["rsi"] = ta.momentum.rsi(close, window=14)
        df["adx"] = ta.trend.adx(high, low, close, window=14)

        bollinger = ta.volatility.BollingerBands(
            close, window=20, window_dev=2
        )
        df["bb_sup"] = bollinger.bollinger_hband()
        df["bb_inf"] = bollinger.bollinger_lband()
        df["bb_mid"] = bollinger.bollinger_mavg()

        stoch = ta.momentum.StochasticOscillator(
            high, low, close, window=14, smooth_window=3
        )
        df["stoch_k"] = stoch.stoch()
        df["stoch_d"] = stoch.stoch_signal()

        df["atr"] = ta.volatility.average_true_range(
            high, low, close, window=14
        )
        df["cci"] = ta.trend.cci(high, low, close, window=20)
        df["williams_r"] = ta.momentum.williams_r(
            high, low, close, lbp=14
        )

        df["tenkan"] = (
            high.rolling(9).max() + low.rolling(9).min()
        ) / 2
        df["kijun"] = (
            high.rolling(26).max() + low.rolling(26).min()
        ) / 2
        df["senkou_a"] = (df["tenkan"] + df["kijun"]) / 2
        df["senkou_b"] = (
            high.rolling(52).max() + low.rolling(52).min()
        ) / 2

        # Supertrend calculado sobre ATR. No se desplaza al futuro.
        hl2 = (high + low) / 2
        factor = 3.0
        banda_superior = hl2 + factor * df["atr"]
        banda_inferior = hl2 - factor * df["atr"]
        supertrend = pd.Series(index=df.index, dtype=float)
        direccion = pd.Series(index=df.index, dtype=int)

        for i in range(len(df)):
            if i == 0 or pd.isna(df["atr"].iloc[i]):
                supertrend.iloc[i] = np.nan
                direccion.iloc[i] = 0
                continue

            prev_st = supertrend.iloc[i - 1]
            prev_dir = direccion.iloc[i - 1]

            if pd.isna(prev_st):
                direccion.iloc[i] = 1
                supertrend.iloc[i] = banda_inferior.iloc[i]
                continue

            if close.iloc[i] > prev_st:
                direccion.iloc[i] = 1
                supertrend.iloc[i] = max(
                    banda_inferior.iloc[i],
                    prev_st if prev_dir == 1 else banda_inferior.iloc[i]
                )
            elif close.iloc[i] < prev_st:
                direccion.iloc[i] = -1
                supertrend.iloc[i] = min(
                    banda_superior.iloc[i],
                    prev_st if prev_dir == -1 else banda_superior.iloc[i]
                )
            else:
                direccion.iloc[i] = prev_dir
                supertrend.iloc[i] = prev_st

        df["supertrend"] = supertrend
        df["supertrend_dir"] = direccion

        # SAR: se usa la implementación de ta.
        df["sar"] = ta.trend.PSARIndicator(
            high, low, close, step=0.02, max_step=0.2
        ).psar()

        return df

    except Exception:
        logger.exception("Error calculando indicadores")
        return None


COLUMNAS_CLAVE = [
    "ema9", "ema21", "ema50", "ema200",
    "macd", "macd_signal", "rsi", "adx",
    "bb_sup", "bb_inf", "stoch_k", "stoch_d",
    "atr", "cci", "williams_r", "tenkan", "kijun"
]


def datos_validos(df):
    if df is None or len(df) < 220:
        return False
    u = df.iloc[-1]
    return all(
        col in df.columns and pd.notna(u[col])
        for col in COLUMNAS_CLAVE
    )


# ============================================================
# FUNCIONES AUXILIARES DE ACCION DEL PRECIO
# ============================================================

def vela_alcista(u):
    return u["close"] > u["open"]


def vela_bajista(u):
    return u["close"] < u["open"]


def envolvente_alcista(df):
    if len(df) < 2:
        return False
    a, b = df.iloc[-2], df.iloc[-1]
    return (
        a["close"] < a["open"] and
        b["close"] > b["open"] and
        b["open"] <= a["close"] and
        b["close"] >= a["open"]
    )


def envolvente_bajista(df):
    if len(df) < 2:
        return False
    a, b = df.iloc[-2], df.iloc[-1]
    return (
        a["close"] > a["open"] and
        b["close"] < b["open"] and
        b["open"] >= a["close"] and
        b["close"] <= a["open"]
    )


def rechazo_alcista(u):
    cuerpo = abs(u["close"] - u["open"])
    mecha_inferior = min(u["open"], u["close"]) - u["low"]
    mecha_superior = u["high"] - max(u["open"], u["close"])
    return mecha_inferior > max(cuerpo * 1.5, mecha_superior)


def rechazo_bajista(u):
    cuerpo = abs(u["close"] - u["open"])
    mecha_superior = u["high"] - max(u["open"], u["close"])
    mecha_inferior = min(u["open"], u["close"]) - u["low"]
    return mecha_superior > max(cuerpo * 1.5, mecha_inferior)


def tendencia_alcista(u):
    return (
        u["ema9"] > u["ema21"] > u["ema50"] and
        u["close"] > u["ema200"]
    )


def tendencia_bajista(u):
    return (
        u["ema9"] < u["ema21"] < u["ema50"] and
        u["close"] < u["ema200"]
    )


# ============================================================
# 8 ESTRATEGIAS
# Cada estrategia devuelve COMPRA, VENTA o None.
# ============================================================

def estrategia1_ema_macd_rsi(df):
    u = df.iloc[-1]
    if (
        tendencia_alcista(u) and
        u["macd"] > u["macd_signal"] and
        50 <= u["rsi"] <= 70 and
        u["adx"] > 20
    ):
        return "COMPRA"

    if (
        tendencia_bajista(u) and
        u["macd"] < u["macd_signal"] and
        30 <= u["rsi"] <= 50 and
        u["adx"] > 20
    ):
        return "VENTA"
    return None


def estrategia2_smc(df):
    if len(df) < 10:
        return None

    u = df.iloc[-1]
    prev = df.iloc[-2]
    rango = df.iloc[-8:-2]

    minimo_previo = rango["low"].min()
    maximo_previo = rango["high"].max()

    barrido_bajista = (
        u["low"] < minimo_previo and
        u["close"] > minimo_previo and
        u["close"] > prev["high"]
    )
    barrido_alcista = (
        u["high"] > maximo_previo and
        u["close"] < maximo_previo and
        u["close"] < prev["low"]
    )

    if barrido_bajista and u["adx"] > 15:
        return "COMPRA"
    if barrido_alcista and u["adx"] > 15:
        return "VENTA"
    return None


def estrategia3_bollinger_reversion(df):
    u = df.iloc[-1]
    compra = (
        u["low"] <= u["bb_inf"] and
        u["close"] > u["bb_inf"] and
        u["rsi"] < 35 and
        u["stoch_k"] > u["stoch_d"] and
        (rechazo_alcista(u) or envolvente_alcista(df))
    )
    venta = (
        u["high"] >= u["bb_sup"] and
        u["close"] < u["bb_sup"] and
        u["rsi"] > 65 and
        u["stoch_k"] < u["stoch_d"] and
        (rechazo_bajista(u) or envolvente_bajista(df))
    )
    if compra:
        return "COMPRA"
    if venta:
        return "VENTA"
    return None


def estrategia4_breakout_retest(df):
    if len(df) < 25:
        return None

    u = df.iloc[-1]
    prev = df.iloc[-2]
    nivel_max = df["high"].iloc[-21:-3].max()
    nivel_min = df["low"].iloc[-21:-3].min()

    # Ruptura reciente y retesteo: el precio vuelve a probar el nivel
    # y cierra nuevamente del lado de la ruptura.
    compra = (
        prev["close"] > nivel_max and
        u["low"] <= nivel_max * 1.001 and
        u["close"] > nivel_max and
        u["adx"] > 18
    )
    venta = (
        prev["close"] < nivel_min and
        u["high"] >= nivel_min * 0.999 and
        u["close"] < nivel_min and
        u["adx"] > 18
    )

    if compra:
        return "COMPRA"
    if venta:
        return "VENTA"
    return None


def estrategia5_divergencia_rsi_macd(df):
    if len(df) < 12:
        return None

    u = df.iloc[-1]
    ventana = df.iloc[-10:-2]

    precio_min_previo = ventana["low"].min()
    precio_max_previo = ventana["high"].max()
    rsi_min_previo = ventana["rsi"].min()
    rsi_max_previo = ventana["rsi"].max()

    compra = (
        u["low"] < precio_min_previo and
        u["rsi"] > rsi_min_previo + 2 and
        u["macd_hist"] > df.iloc[-2]["macd_hist"] and
        u["close"] > df.iloc[-2]["close"]
    )
    venta = (
        u["high"] > precio_max_previo and
        u["rsi"] < rsi_max_previo - 2 and
        u["macd_hist"] < df.iloc[-2]["macd_hist"] and
        u["close"] < df.iloc[-2]["close"]
    )

    if compra:
        return "COMPRA"
    if venta:
        return "VENTA"
    return None


def estrategia6_ichimoku_supertrend(df):
    u = df.iloc[-1]
    compra = (
        u["close"] > u["senkou_a"] and
        u["close"] > u["senkou_b"] and
        u["tenkan"] > u["kijun"] and
        u["supertrend_dir"] == 1 and
        u["sar"] < u["close"] and
        u["adx"] > 18
    )
    venta = (
        u["close"] < u["senkou_a"] and
        u["close"] < u["senkou_b"] and
        u["tenkan"] < u["kijun"] and
        u["supertrend_dir"] == -1 and
        u["sar"] > u["close"] and
        u["adx"] > 18
    )
    if compra:
        return "COMPRA"
    if venta:
        return "VENTA"
    return None


def estrategia7_fibonacci_ob(df):
    if len(df) < 25:
        return None

    u = df.iloc[-1]
    tramo = df.iloc[-21:-1]
    maximo = tramo["high"].max()
    minimo = tramo["low"].min()
    amplitud = maximo - minimo

    if amplitud <= 0:
        return None

    nivel_382 = maximo - amplitud * 0.382
    nivel_500 = maximo - amplitud * 0.500
    nivel_618 = maximo - amplitud * 0.618
    zona = min(nivel_382, nivel_618) <= u["close"] <= max(nivel_382, nivel_618)

    compra = (
        tendencia_alcista(u) and zona and
        u["rsi"] > 48 and
        (rechazo_alcista(u) or envolvente_alcista(df))
    )
    venta = (
        tendencia_bajista(u) and
        zona and
        u["rsi"] < 52 and
        (rechazo_bajista(u) or envolvente_bajista(df))
    )

    if compra:
        return "COMPRA"
    if venta:
        return "VENTA"
    return None


def estrategia8_hibrida(df):
    u = df.iloc[-1]
    compra = (
        u["ema9"] > u["ema21"] and
        u["rsi"] > 52 and
        u["macd"] > u["macd_signal"] and
        u["adx"] > 20 and
        u["supertrend_dir"] == 1 and
        u["close"] > u["ema50"]
    )
    venta = (
        u["ema9"] < u["ema21"] and
        u["rsi"] < 48 and
        u["macd"] < u["macd_signal"] and
        u["adx"] > 20 and
        u["supertrend_dir"] == -1 and
        u["close"] < u["ema50"]
    )
    if compra:
        return "COMPRA"
    if venta:
        return "VENTA"
    return None


LISTA_ESTRATEGIAS = [
    estrategia1_ema_macd_rsi,
    estrategia2_smc,
    estrategia3_bollinger_reversion,
    estrategia4_breakout_retest,
    estrategia5_divergencia_rsi_macd,
    estrategia6_ichimoku_supertrend,
    estrategia7_fibonacci_ob,
    estrategia8_hibrida
]


# ============================================================
# ESTRATEGIA DE RESPALDO
# Solo se usa si ninguna estrategia principal da una señal clara.
# Exige varias confirmaciones independientes.
# ============================================================

def estrategia_respaldo(df):
    u = df.iloc[-1]
    compra_checks = [
        u["ema9"] > u["ema21"],
        u["ema21"] > u["ema50"],
        u["close"] > u["ema200"],
        u["macd"] > u["macd_signal"],
        u["rsi"] > 53,
        u["supertrend_dir"] == 1,
        vela_alcista(u),
        u["adx"] > 20
    ]
    venta_checks = [
        u["ema9"] < u["ema21"],
        u["ema21"] < u["ema50"],
        u["close"] < u["ema200"],
        u["macd"] < u["macd_signal"],
        u["rsi"] < 47,
        u["supertrend_dir"] == -1,
        vela_bajista(u),
        u["adx"] > 20
    ]

    pc = sum(bool(x) for x in compra_checks)
    pv = sum(bool(x) for x in venta_checks)

    if pc >= 7 and pc > pv:
        return "COMPRA"
    if pv >= 7 and pv > pc:
        return "VENTA"
    return None


# ============================================================
# 20 FILTROS DE PROTECCION
# Se cuentan por separado. Algunos son informativos y no sustituyen
# las condiciones obligatorias de calidad de datos.
# ============================================================

def aplicar_filtros(df, tipo):
    u = df.iloc[-1]
    prev = df.iloc[-2]

    cuerpo = abs(u["close"] - u["open"])
    rango = max(u["high"] - u["low"], 1e-12)
    mecha_sup = u["high"] - max(u["open"], u["close"])
    mecha_inf = min(u["open"], u["close"]) - u["low"]

    atr_relativo = u["atr"] / max(u["close"], 1e-12)

    filtros = [
        len(df) >= 220,                                      # 1 historial
        all(pd.notna(u[c]) for c in COLUMNAS_CLAVE),         # 2 datos
        u["atr"] > 0,                                        # 3 ATR válido
        0.00005 <= atr_relativo <= 0.03,                     # 4 volatilidad
        u["adx"] > 12,                                       # 5 fuerza mínima
        (u["ema21"] > u["ema50"]) if tipo == "COMPRA"
        else (u["ema21"] < u["ema50"]),                     # 6 tendencia
        (u["macd"] > u["macd_signal"]) if tipo == "COMPRA"
        else (u["macd"] < u["macd_signal"]),                # 7 momentum
        (u["rsi"] < 78) if tipo == "COMPRA"
        else (u["rsi"] > 22),                                # 8 RSI no extremo
        (u["close"] > u["ema50"]) if tipo == "COMPRA"
        else (u["close"] < u["ema50"]),                     # 9 posición
        (u["close"] > prev["close"]) if tipo == "COMPRA"
        else (u["close"] < prev["close"]),                  # 10 avance
        (vela_alcista(u) if tipo == "COMPRA"
         else vela_bajista(u)),                             # 11 color vela
        (mecha_inf >= mecha_sup * 0.5) if tipo == "COMPRA"
        else (mecha_sup >= mecha_inf * 0.5),                 # 12 mecha
        cuerpo / rango >= 0.15,                             # 13 cuerpo mínimo
        not (u["adx"] > 50 and cuerpo > u["atr"] * 2.5),     # 14 vela extrema
        (u["stoch_k"] > u["stoch_d"]) if tipo == "COMPRA"
        else (u["stoch_k"] < u["stoch_d"]),                 # 15 estocástico
        (-100 < u["cci"] < 200) if tipo == "COMPRA"
        else (-200 < u["cci"] < 100),                      # 16 CCI
        (-90 < u["williams_r"] < -5),                       # 17 Williams
        (u["close"] < u["bb_sup"]) if tipo == "COMPRA"
        else (u["close"] > u["bb_inf"]),                    # 18 no extremo
        (u["supertrend_dir"] == 1) if tipo == "COMPRA"
        else (u["supertrend_dir"] == -1),                   # 19 Supertrend
        (u["close"] > u["open"]) if tipo == "COMPRA"
        else (u["close"] < u["open"])                       # 20 dirección vela
    ]

    return sum(bool(x) for x in filtros), len(filtros), filtros


# ============================================================
# PUNTUACION DE CONFLUENCIA: MAXIMO 100
# ============================================================

def calcular_puntuacion(df, tipo):
    u = df.iloc[-1]
    prev = df.iloc[-2]
    puntos = 0
    detalle = []

    # Tendencia: 15
    if tipo == "COMPRA":
        if u["ema9"] > u["ema21"] > u["ema50"]:
            puntos += 10
            detalle.append("alineación EMA alcista")
        if u["close"] > u["ema200"]:
            puntos += 5
            detalle.append("precio sobre EMA 200")
    else:
        if u["ema9"] < u["ema21"] < u["ema50"]:
            puntos += 10
            detalle.append("alineación EMA bajista")
        if u["close"] < u["ema200"]:
            puntos += 5
            detalle.append("precio bajo EMA 200")

    # Estructura: 15
    max_prev = df["high"].iloc[-21:-1].max()
    min_prev = df["low"].iloc[-21:-1].min()
    if tipo == "COMPRA" and u["close"] > max_prev:
        puntos += 15
        detalle.append("ruptura de máximo reciente")
    elif tipo == "VENTA" and u["close"] < min_prev:
        puntos += 15
        detalle.append("ruptura de mínimo reciente")
    elif tipo == "COMPRA" and u["low"] < prev["low"] and u["close"] > prev["high"]:
        puntos += 10
        detalle.append("rechazo y recuperación")
    elif tipo == "VENTA" and u["high"] > prev["high"] and u["close"] < prev["low"]:
        puntos += 10
        detalle.append("rechazo y pérdida de nivel")

    # Liquidez: 15
    rango = df.iloc[-8:-1]
    if tipo == "COMPRA" and u["low"] < rango["low"].min() and u["close"] > rango["low"].min():
        puntos += 15
        detalle.append("posible barrido de mínimos")
    elif tipo == "VENTA" and u["high"] > rango["high"].max() and u["close"] < rango["high"].max():
        puntos += 15
        detalle.append("posible barrido de máximos")

    # Acción del precio: 15
    if tipo == "COMPRA":
        if vela_alcista(u):
            puntos += 5
        if rechazo_alcista(u):
            puntos += 5
        if envolvente_alcista(df):
            puntos += 5
    else:
        if vela_bajista(u):
            puntos += 5
        if rechazo_bajista(u):
            puntos += 5
        if envolvente_bajista(df):
            puntos += 5

    # Momentum: 10
    if tipo == "COMPRA":
        if u["rsi"] > 50:
            puntos += 5
        if u["macd"] > u["macd_signal"]:
            puntos += 5
    else:
        if u["rsi"] < 50:
            puntos += 5
        if u["macd"] < u["macd_signal"]:
            puntos += 5

    # Indicadores: 10
    if tipo == "COMPRA":
        if u["stoch_k"] > u["stoch_d"]:
            puntos += 5
        if u["supertrend_dir"] == 1:
            puntos += 5
    else:
        if u["stoch_k"] < u["stoch_d"]:
            puntos += 5
        if u["supertrend_dir"] == -1:
            puntos += 5

    # Volatilidad: 5
    atr_rel = u["atr"] / max(u["close"], 1e-12)
    if 0.00005 <= atr_rel <= 0.03:
        puntos += 5
        detalle.append("volatilidad dentro del rango configurado")

    # Calidad de vela: 5
    cuerpo = abs(u["close"] - u["open"])
    amplitud = max(u["high"] - u["low"], 1e-12)
    if cuerpo / amplitud >= 0.35:
        puntos += 5
        detalle.append("cuerpo de vela con decisión")

    # MTF se añade después por separado, hasta 10 puntos.
    return min(puntos, 90), detalle


def evaluar_marco_temporal(simbolo, intervalo, tipo):
    df = obtener_velas(simbolo, intervalo)
    df = calcular_indicadores(df)
    if not datos_validos(df):
        return None

    u = df.iloc[-1]
    if tipo == "COMPRA":
        return bool(u["ema9"] > u["ema21"] and u["macd"] > u["macd_signal"])
    return bool(u["ema9"] < u["ema21"] and u["macd"] < u["macd_signal"])


# ============================================================
# ANALISIS DE CADA PAR
# ============================================================

def analizar_par_m15(simbolo):
    df = obtener_velas(simbolo, "15min")
    df = calcular_indicadores(df)

    if not datos_validos(df):
        return None

    resultados = []
    for estrategia in LISTA_ESTRATEGIAS:
        try:
            resultado = estrategia(df)
            if resultado in ("COMPRA", "VENTA"):
                resultados.append(resultado)
        except Exception:
            logger.exception("Error en estrategia %s para %s",
                             estrategia.__name__, simbolo)

    conteo = Counter(resultados)

    if conteo:
        # Si hay empate entre compra y venta, se descarta.
        if conteo.get("COMPRA", 0) == conteo.get("VENTA", 0):
            return None
        tipo = conteo.most_common(1)[0][0]
        coincidencias = conteo[tipo]
        respaldo = False
    else:
        tipo = estrategia_respaldo(df)
        if tipo is None:
            return None
        coincidencias = 0
        respaldo = True

    filtros_ok, total_filtros, lista_filtros = aplicar_filtros(df, tipo)
    puntuacion, razones = calcular_puntuacion(df, tipo)

    # Si hay estrategia principal se exige al menos 2 votos.
    # Si no hay estrategia principal, el respaldo exige más puntuación.
    if respaldo:
        if puntuacion < PUNTAJE_MINIMO_LIBRE:
            return None
    else:
        if coincidencias < MIN_ESTRATEGIAS_COINCIDENTES:
            return None
        if puntuacion < PUNTAJE_MINIMO_ESTRATEGIAS:
            return None

    if filtros_ok < FILTROS_MINIMOS:
        return None

    return {
        "simbolo": simbolo,
        "tipo": tipo,
        "df": df,
        "puntuacion": puntuacion,
        "filtros_ok": filtros_ok,
        "filtros_total": total_filtros,
        "coincidencias": coincidencias,
        "respaldo": respaldo,
        "razones": razones,
        "mtf": 0,
        "puntuacion_final": puntuacion
    }


def analizar_todos_los_pares():
    candidatos = []
    errores = 0

    for simbolo in TODOS_LOS_PARES:
        try:
            candidato = analizar_par_m15(simbolo)
            if candidato:
                candidatos.append(candidato)
        except Exception:
            errores += 1
            logger.exception("Error analizando %s", simbolo)

    # Comprobar M5, M30 y H1 solamente para los mejores candidatos M15.
    candidatos.sort(key=lambda x: x["puntuacion"], reverse=True)

    for candidato in candidatos[:MTF_TOP_CANDIDATES]:
        confirmaciones = 0
        marcos_validos = 0

        for marco in ("5min", "30min", "1h"):
            try:
                resultado = evaluar_marco_temporal(
                    candidato["simbolo"], marco, candidato["tipo"]
                )
                if resultado is not None:
                    marcos_validos += 1
                    if resultado:
                        confirmaciones += 1
            except Exception:
                logger.exception("Error MTF %s %s",
                                 candidato["simbolo"], marco)

        candidato["mtf"] = confirmaciones
        candidato["marcos_validos"] = marcos_validos

        # 10 puntos máximos: 3.33 por cada marco alineado.
        if marcos_validos:
            puntos_mtf = round(10 * confirmaciones / 3)
            candidato["puntuacion_final"] = min(
                100, candidato["puntuacion"] + puntos_mtf
            )

    # Un MTF totalmente contrario es una razón para descartar.
    candidatos = [
        c for c in candidatos
        if c.get("marcos_validos", 0) == 0 or c.get("mtf", 0) >= 2
    ]

    candidatos.sort(key=lambda x: x["puntuacion_final"], reverse=True)

    return candidatos, errores


# ============================================================
# ESPERAR AL PROXIMO CIERRE M15
# ============================================================

def segundos_hasta_proximo_cierre_m15():
    ahora = datetime.now(TZ)
    minuto_bloque = (ahora.minute // 15) * 15
    ultimo_cierre = ahora.replace(
        minute=minuto_bloque, second=0, microsecond=0
    )

    # Si acabamos de pasar un cierre M15, usamos ese cierre y no
    # hacemos esperar al usuario otros 15 minutos.
    segundos_desde_cierre = (ahora - ultimo_cierre).total_seconds()
    if segundos_desde_cierre <= ESPERAR_DESPUES_DEL_CIERRE_SEGUNDOS + 5:
        objetivo = ultimo_cierre + timedelta(
            seconds=ESPERAR_DESPUES_DEL_CIERRE_SEGUNDOS
        )
    else:
        proximo = ultimo_cierre + timedelta(minutes=15)
        objetivo = proximo + timedelta(
            seconds=ESPERAR_DESPUES_DEL_CIERRE_SEGUNDOS
        )

    return max(0, (objetivo - ahora).total_seconds())


# ============================================================
# TELEGRAM
# ============================================================

def chat_autorizado(update):
    if not TELEGRAM_ALLOWED_CHAT_ID:
        return True
    return str(update.effective_chat.id) == str(TELEGRAM_ALLOWED_CHAT_ID)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not chat_autorizado(update):
        return
    await update.effective_message.reply_text(
        "🤖 BOT QUOTEX M15 ACTIVO\n\n"
        "Usa /senal para analizar los pares configurados.\n"
        "El bot solo enviará una señal si encuentra confirmaciones suficientes."
    )


async def senal(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not chat_autorizado(update):
        return

    mensaje = await update.effective_message.reply_text(
        "🔍 INICIANDO ANÁLISIS M15\n\n"
        f"📊 Pares configurados: {len(TODOS_LOS_PARES)}\n"
        "⏳ Esperando el cierre de la vela M15 para analizar velas cerradas..."
    )

    try:
        espera = segundos_hasta_proximo_cierre_m15()
        if espera > 0:
            await asyncio.sleep(espera)

        await mensaje.edit_text(
            "🔎 ANALIZANDO TODOS LOS PARES\n\n"
            "• 8 estrategias principales\n"
            "• Estrategia de respaldo si no hay señal principal\n"
            "• 20 filtros de protección\n"
            "• EMA, MACD, RSI, ADX, ATR y Bollinger\n"
            "• SMC, liquidez, rupturas y divergencias\n"
            "• Confirmación M5, M30 y H1 en los mejores candidatos\n\n"
            "⏳ Consultando Twelve Data..."
        )

        candidatos, errores = await asyncio.to_thread(analizar_todos_los_pares)

        if not candidatos:
            texto = (
                "🛡️ ANÁLISIS COMPLETADO: NO OPERAR\n\n"
                "No se encontró ningún par que superara los filtros mínimos.\n\n"
                "Esto puede ocurrir porque:\n"
                "• No hay dos estrategias coincidentes.\n"
                "• La puntuación no alcanza el mínimo.\n"
                "• Los filtros detectaron contradicciones.\n"
                "• Twelve Data no entregó suficientes velas.\n"
                "• La API alcanzó su límite de consultas.\n\n"
                f"⚠️ Errores de consulta/análisis: {errores}\n"
                "No se inventó un par ni una dirección."
            )
            await mensaje.edit_text(texto)
            return

        mejor = candidatos[0]
        tipo = mejor["tipo"]
        direccion = "🟢 COMPRA / CALL" if tipo == "COMPRA" else "🔴 VENTA / PUT"

        puntaje = mejor["puntuacion_final"]
        if puntaje >= 90:
            nivel = "CONFLUENCIA ALTA"
        elif puntaje >= 80:
            nivel = "CONFLUENCIA ACEPTABLE"
        else:
            nivel = "NO ALCANZA EL UMBRAL DE ENTRADA"

        hora_analisis = datetime.now(TZ)
        hora_vencimiento = hora_analisis + timedelta(minutes=15)

        if mejor["respaldo"]:
            nombre_modo = "Estrategia de respaldo"
            coincidencias_texto = "Sin señal de las 8 estrategias principales"
        else:
            nombre_modo = "Estrategias principales"
            coincidencias_texto = (
                f'{mejor["coincidencias"]}/8 estrategias en la misma dirección'
            )

        razones = mejor["razones"][:6]
        razones_texto = "\n".join(
            f"• {r}" for r in razones
        ) if razones else "• Confluencia de indicadores y filtros"

        texto = (
            "🔥 ANÁLISIS M15 COMPLETADO\n\n"
            f"📊 PAR: {mejor['simbolo']}\n"
            f"🎯 DIRECCIÓN: {direccion}\n"
            "⏱️ TEMPORALIDAD: M15\n"
            "⌛ EXPIRACIÓN OBJETIVO: 15 minutos\n\n"
            f"📈 PUNTUACIÓN: {puntaje}/100\n"
            f"🛡️ FILTROS APROBADOS: {mejor['filtros_ok']}/"
            f"{mejor['filtros_total']}\n"
            f"🧠 MODO: {nombre_modo}\n"
            f"🔬 CONFIRMACIÓN: {coincidencias_texto}\n"
            f"🌐 MTF: {mejor.get('mtf', 0)}/3 marcos alineados\n"
            f"📌 NIVEL: {nivel}\n\n"
            f"RAZONES DETECTADAS:\n{razones_texto}\n\n"
            f"🕒 HORA DEL ANÁLISIS: {hora_analisis.strftime('%H:%M:%S')}\n"
            f"🕕 REFERENCIA +15 MIN: {hora_vencimiento.strftime('%H:%M:%S')}\n\n"
            f"🔎 PARES QUE SUPERARON LOS FILTROS: {len(candidatos)}\n"
            f"⚠️ ERRORES DE CONSULTA: {errores}\n\n"
            "⚠️ Señal técnica candidata, no garantía de resultado. "
            "Verifica que el precio y la vela coincidan con Quotex antes de operar."
        )

        await mensaje.edit_text(texto)

    except Exception as exc:
        logger.exception("Error en el comando /senal")
        await mensaje.edit_text(
            "❌ OCURRIÓ UN ERROR DURANTE EL ANÁLISIS\n\n"
            f"Detalle: {str(exc)[:700]}\n\n"
            "Revisa los registros de Render y las variables de entorno."
        )


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    logger.exception("Error no controlado de Telegram", exc_info=context.error)


# ============================================================
# INICIO
# ============================================================

def main():
    threading.Thread(
        target=iniciar_servidor_salud,
        daemon=True
    ).start()

    application = ApplicationBuilder().token(BOT_TOKEN).build()
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("senal", senal))
    application.add_error_handler(error_handler)

    logger.info("Bot M15 iniciando...")
    application.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
