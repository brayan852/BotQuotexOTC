# ============================================================
# BOT DE SENALES - QUOTEX OTC (ANALISIS M15)
# Mantiene compatibilidad con las variables antiguas y nuevas
# de Render. Usa Twelve Data como fuente de velas.
#
# IMPORTANTE: Twelve Data entrega datos Forex convencionales;
# no garantiza que sus precios coincidan con el feed OTC de Quotex.
# El bot analiza esos datos como referencia, no ejecuta operaciones.
# ============================================================

import os
import time
import math
import logging
import threading
import asyncio
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from typing import Optional, Dict, List, Tuple

import numpy as np
import pandas as pd
from twelvedata import TDClient
from telegram import Update
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    ContextTypes,
)

# ---------------- CONFIGURACION ----------------

TZ = ZoneInfo("America/Santo_Domingo")

# Acepta nombres actuales y nombres del bot anterior.
BOT_TOKEN = (
    os.getenv("BOT_TOKEN")
    or os.getenv("TELEGRAM_BOT_TOKEN")
)

TD_API_KEY = (
    os.getenv("TWELVE_DATA_API_KEY")
    or os.getenv("TWELVEDATA_API_KEY")
)

TELEGRAM_ALLOWED_CHAT_ID = os.getenv("TELEGRAM_ALLOWED_CHAT_ID", "").strip()
PORT = int(os.getenv("PORT", "8080"))

if not BOT_TOKEN:
    raise RuntimeError(
        "Falta BOT_TOKEN o TELEGRAM_BOT_TOKEN en las variables de Render."
    )

if not TD_API_KEY:
    raise RuntimeError(
        "Falta TWELVE_DATA_API_KEY o TWELVEDATA_API_KEY en las variables de Render."
    )

td = TDClient(apikey=TD_API_KEY)

# ---------------- PARAMETROS DEL SISTEMA ----------------

TIMEFRAME_PRINCIPAL = "15min"
TIMEFRAME_EXPIRACION = 15
TIMEFRAMES_CONFIRMACION = ["5min", "30min", "1h"]

OUTPUTSIZE = 300
CACHE_SECONDS = 45
PAUSA_ENTRE_CONSULTAS = 8.0  # reduce riesgo de exceder lÃ­mites de Twelve Data
SEGUNDOS_ANTES_DEL_CIERRE = 20
INTERVALO_REESCANEO_SEGUNDOS = 300  # vuelve a revisar cada 5 minutos

# Se revisan todos los pares en M15. Los mejores dos pasan
# a confirmacion M5, M30 y H1.
CANTIDAD_CANDIDATOS_MTF = 2

MIN_VOTOS_ESTRATEGIAS = 2
MIN_FILTROS = 14
MIN_PUNTUACION = 72
MIN_PUNTUACION_RESPALDO = 82
MIN_CONFIRMACIONES_MTF = 2

# Lista de 18 pares.
PARES = [
    "EUR/USD", "GBP/USD", "USD/JPY", "AUD/USD",
    "USD/CAD", "NZD/USD", "EUR/GBP", "EUR/JPY",
    "GBP/JPY", "AUD/JPY", "AUD/CAD", "AUD/NZD",
    "CAD/JPY", "NZD/JPY", "EUR/AUD", "EUR/CHF",
    "GBP/CHF", "USD/CHF",
]

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
)
logger = logging.getLogger("bot_otc")

# ---------------- SERVIDOR DE SALUD PARA RENDER ----------------

class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b"Bot activo"
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        return


def iniciar_servidor_salud():
    try:
        server = ThreadingHTTPServer(("0.0.0.0", PORT), HealthHandler)
        logger.info("Servidor de salud activo en puerto %s", PORT)
        server.serve_forever()
    except Exception:
        logger.exception("No se pudo iniciar el servidor de salud")


threading.Thread(
    target=iniciar_servidor_salud,
    daemon=True,
).start()

# ---------------- UTILIDADES ----------------

def hora_local() -> datetime:
    return datetime.now(TZ)


def chat_autorizado(update: Update) -> bool:
    if not TELEGRAM_ALLOWED_CHAT_ID:
        return True
    return str(update.effective_chat.id) == TELEGRAM_ALLOWED_CHAT_ID


def formato_precio(valor: float) -> str:
    if valor is None or not np.isfinite(valor):
        return "N/D"
    return f"{valor:.5f}"


def normalizar_dataframe(raw) -> Optional[pd.DataFrame]:
    if raw is None:
        return None

    df = raw.copy() if isinstance(raw, pd.DataFrame) else pd.DataFrame(raw)
    if df.empty:
        return None

    # Twelve Data normalmente devuelve el datetime como indice.
    if not isinstance(df.index, pd.DatetimeIndex):
        posibles = ["datetime", "date", "time"]
        columna = next((c for c in posibles if c in df.columns), None)
        if columna is None:
            return None
        df[columna] = pd.to_datetime(df[columna], errors="coerce")
        df = df.set_index(columna)

    df.index = pd.to_datetime(df.index, errors="coerce")
    df = df[~df.index.isna()].copy()

    mapa = {str(c).lower(): c for c in df.columns}
    requeridas = ["open", "high", "low", "close"]
    if not all(k in mapa for k in requeridas):
        return None

    renombrar = {mapa[k]: k for k in requeridas}
    if "volume" in mapa:
        renombrar[mapa["volume"]] = "volume"
    df = df.rename(columns=renombrar)

    for col in ["open", "high", "low", "close"]:
        df[col] = pd.to_numeric(df[col], errors="coerce")

    if "volume" not in df.columns:
        df["volume"] = 0.0
    else:
        df["volume"] = pd.to_numeric(df["volume"], errors="coerce").fillna(0)

    df = df.dropna(subset=["open", "high", "low", "close"])
    df = df.sort_index()
    df = df[~df.index.duplicated(keep="last")]

    if len(df) < 220:
        return None
    return df


def quitar_vela_no_cerrada(df: pd.DataFrame, minutos: int) -> pd.DataFrame:
    if df is None or df.empty:
        return df
    ahora = pd.Timestamp.now(tz=TZ)
    idx = df.index
    if idx.tz is None:
        idx = idx.tz_localize(TZ)
    else:
        idx = idx.tz_convert(TZ)

    # Twelve Data etiqueta las velas con su hora de apertura.
    cerradas = idx + pd.to_timedelta(minutos, unit="m") <= ahora
    resultado = df.loc[cerradas].copy()
    if resultado.empty:
        return resultado
    resultado.index = idx[cerradas]
    return resultado


# ---------------- DATOS Y CACHE ----------------

_cache: Dict[Tuple[str, str], Tuple[float, pd.DataFrame]] = {}
_cache_lock = threading.Lock()


def obtener_velas(par: str, intervalo: str) -> Optional[pd.DataFrame]:
    clave = (par, intervalo)
    ahora = time.time()

    with _cache_lock:
        guardado = _cache.get(clave)
        if guardado and ahora - guardado[0] < CACHE_SECONDS:
            return guardado[1].copy()

    try:
        respuesta = td.time_series(
            symbol=par,
            interval=intervalo,
            outputsize=OUTPUTSIZE,
            timezone="America/Santo_Domingo",
        ).as_pandas()

        df = normalizar_dataframe(respuesta)
        if df is None:
            logger.warning("Datos insuficientes para %s %s", par, intervalo)
            return None

        minutos = {
            "5min": 5,
            "15min": 15,
            "30min": 30,
            "1h": 60,
        }.get(intervalo, 15)

        df = quitar_vela_no_cerrada(df, minutos)
        if df is None or len(df) < 220:
            logger.warning("No hay suficientes velas cerradas para %s %s", par, intervalo)
            return None

        with _cache_lock:
            _cache[clave] = (ahora, df.copy())

        time.sleep(PAUSA_ENTRE_CONSULTAS)
        return df

    except Exception as exc:
        logger.warning("Error consultando %s %s: %s", par, intervalo, exc)
        return None


# ---------------- INDICADORES ----------------

def calcular_indicadores(df: pd.DataFrame) -> Optional[pd.DataFrame]:
    if df is None or len(df) < 220:
        return None

    x = df.copy()
    c = x["close"]
    h = x["high"]
    l = x["low"]

    x["ema9"] = c.ewm(span=9, adjust=False).mean()
    x["ema21"] = c.ewm(span=21, adjust=False).mean()
    x["ema50"] = c.ewm(span=50, adjust=False).mean()
    x["ema200"] = c.ewm(span=200, adjust=False).mean()

    ema12 = c.ewm(span=12, adjust=False).mean()
    ema26 = c.ewm(span=26, adjust=False).mean()
    x["macd"] = ema12 - ema26
    x["macd_signal"] = x["macd"].ewm(span=9, adjust=False).mean()
    x["macd_hist"] = x["macd"] - x["macd_signal"]

    delta = c.diff()
    ganancia = delta.clip(lower=0).ewm(alpha=1/14, adjust=False).mean()
    perdida = (-delta.clip(upper=0)).ewm(alpha=1/14, adjust=False).mean()
    rs = ganancia / perdida.replace(0, np.nan)
    x["rsi"] = (100 - (100 / (1 + rs))).fillna(50)

    tr1 = h - l
    tr2 = (h - c.shift()).abs()
    tr3 = (l - c.shift()).abs()
    x["tr"] = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)
    x["atr"] = x["tr"].ewm(alpha=1/14, adjust=False).mean()

    up = h.diff()
    down = -l.diff()
    plus_dm = up.where((up > down) & (up > 0), 0.0)
    minus_dm = down.where((down > up) & (down > 0), 0.0)
    atr_safe = x["atr"].replace(0, np.nan)
    plus_di = 100 * plus_dm.ewm(alpha=1/14, adjust=False).mean() / atr_safe
    minus_di = 100 * minus_dm.ewm(alpha=1/14, adjust=False).mean() / atr_safe
    dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan)
    x["adx"] = dx.ewm(alpha=1/14, adjust=False).mean().fillna(0)
    x["plus_di"] = plus_di.fillna(0)
    x["minus_di"] = minus_di.fillna(0)

    x["bb_mid"] = c.rolling(20).mean()
    std = c.rolling(20).std()
    x["bb_upper"] = x["bb_mid"] + 2 * std
    x["bb_lower"] = x["bb_mid"] - 2 * std

    low14 = l.rolling(14).min()
    high14 = h.rolling(14).max()
    x["stoch_k"] = 100 * (c - low14) / (high14 - low14).replace(0, np.nan)
    x["stoch_d"] = x["stoch_k"].rolling(3).mean()

    # Ichimoku: lineas calculadas con periodos convencionales.
    tenkan = (h.rolling(9).max() + l.rolling(9).min()) / 2
    kijun = (h.rolling(26).max() + l.rolling(26).min()) / 2
    span_a = (tenkan + kijun) / 2
    span_b = (h.rolling(52).max() + l.rolling(52).min()) / 2
    x["tenkan"] = tenkan
    x["kijun"] = kijun
    x["ichimoku_a"] = span_a
    x["ichimoku_b"] = span_b

    # Supertrend simplificado con bandas ATR y direccion persistente.
    hl2 = (h + l) / 2
    upper = hl2 + 3 * x["atr"]
    lower = hl2 - 3 * x["atr"]
    st_dir = np.ones(len(x), dtype=int)
    st_line = np.full(len(x), np.nan)
    for i in range(1, len(x)):
        if c.iloc[i] > upper.iloc[i - 1]:
            st_dir[i] = 1
        elif c.iloc[i] < lower.iloc[i - 1]:
            st_dir[i] = -1
        else:
            st_dir[i] = st_dir[i - 1]
        st_line[i] = lower.iloc[i] if st_dir[i] == 1 else upper.iloc[i]
    x["supertrend_dir"] = st_dir
    x["supertrend"] = st_line

    # Parabolic SAR aproximado: Ãºtil como apoyo, no como seÃ±al aislada.
    sar = l.copy().astype(float)
    bull = True
    ep = h.iloc[0]
    af = 0.02
    sar_val = l.iloc[0]
    valores = []
    for i in range(len(x)):
        if i == 0:
            valores.append(sar_val)
            continue
        sar_val = sar_val + af * (ep - sar_val)
        if bull:
            sar_val = min(sar_val, l.iloc[i - 1], l.iloc[max(0, i - 2)])
            if l.iloc[i] < sar_val:
                bull = False
                sar_val = ep
                ep = l.iloc[i]
                af = 0.02
            elif h.iloc[i] > ep:
                ep = h.iloc[i]
                af = min(af + 0.02, 0.20)
        else:
            sar_val = max(sar_val, h.iloc[i - 1], h.iloc[max(0, i - 2)])
            if h.iloc[i] > sar_val:
                bull = True
                sar_val = ep
                ep = h.iloc[i]
                af = 0.02
            elif l.iloc[i] < ep:
                ep = l.iloc[i]
                af = min(af + 0.02, 0.20)
        valores.append(sar_val)
    x["sar"] = valores

    # CCI y Williams %R.
    tp = (h + l + c) / 3
    sma_tp = tp.rolling(20).mean()
    mad = tp.rolling(20).apply(
        lambda z: np.mean(np.abs(z - np.mean(z))), raw=True
    )
    x["cci"] = (tp - sma_tp) / (0.015 * mad.replace(0, np.nan))
    hh = h.rolling(14).max()
    ll = l.rolling(14).min()
    x["williams_r"] = -100 * (hh - c) / (hh - ll).replace(0, np.nan)

    return x.replace([np.inf, -np.inf], np.nan)


# ---------------- ESTRUCTURA Y ESTRATEGIAS ----------------

def tendencia(fila) -> int:
    if fila["ema9"] > fila["ema21"] > fila["ema50"] and fila["close"] > fila["ema200"]:
        return 1
    if fila["ema9"] < fila["ema21"] < fila["ema50"] and fila["close"] < fila["ema200"]:
        return -1
    return 0


def vela_alcista(fila) -> bool:
    return fila["close"] > fila["open"]


def vela_bajista(fila) -> bool:
    return fila["close"] < fila["open"]


def estrategias(df: pd.DataFrame) -> Tuple[List[dict], int]:
    """Devuelve votos de ocho estrategias independientes."""
    f = df.iloc[-1]
    p = df.iloc[-2]
    p2 = df.iloc[-3]
    votos: List[dict] = []

    def votar(nombre, direccion, razon):
        if direccion in (1, -1):
            votos.append({
                "nombre": nombre,
                "direccion": direccion,
                "razon": razon,
            })

    # 1. Tendencia EMA + MACD + RSI.
    t = tendencia(f)
    if t == 1 and f["macd"] > f["macd_signal"] and 50 < f["rsi"] < 72:
        votar("EMA + MACD + RSI", 1, "Tendencia alcista y momentum comprador")
    elif t == -1 and f["macd"] < f["macd_signal"] and 28 < f["rsi"] < 50:
        votar("EMA + MACD + RSI", -1, "Tendencia bajista y momentum vendedor")

    # 2. Barrido de liquidez / rechazo de extremos recientes.
    max_prev = df["high"].iloc[-12:-1].max()
    min_prev = df["low"].iloc[-12:-1].min()
    rango = max(f["high"] - f["low"], 1e-10)
    mecha_sup = f["high"] - max(f["open"], f["close"])
    mecha_inf = min(f["open"], f["close"]) - f["low"]
    if f["high"] > max_prev and f["close"] < max_prev and mecha_sup / rango > 0.35:
        votar("Barrido de liquidez", -1, "Ruptura del mÃ¡ximo y cierre de rechazo")
    elif f["low"] < min_prev and f["close"] > min_prev and mecha_inf / rango > 0.35:
        votar("Barrido de liquidez", 1, "Ruptura del mÃ­nimo y cierre de rechazo")

    # 3. Bollinger + RSI: reversiÃ³n solo con rechazo.
    if f["close"] < f["bb_lower"] and f["rsi"] < 32 and vela_alcista(f):
        votar("Bollinger + RSI", 1, "ExtensiÃ³n inferior con vela de rechazo")
    elif f["close"] > f["bb_upper"] and f["rsi"] > 68 and vela_bajista(f):
        votar("Bollinger + RSI", -1, "ExtensiÃ³n superior con vela de rechazo")

    # 4. Ruptura y retesteo de rango.
    techo = df["high"].iloc[-21:-3].max()
    piso = df["low"].iloc[-21:-3].min()
    if p["close"] > techo and f["low"] <= techo and f["close"] > techo and vela_alcista(f):
        votar("Ruptura + retesteo", 1, "Nivel roto y retesteado como soporte")
    elif p["close"] < piso and f["high"] >= piso and f["close"] < piso and vela_bajista(f):
        votar("Ruptura + retesteo", -1, "Nivel roto y retesteado como resistencia")

    # 5. Divergencia RSI aproximada en dos oscilaciones recientes.
    lows_a = df["low"].iloc[-12:-6]
    lows_b = df["low"].iloc[-6:]
    rsi_a = df["rsi"].iloc[-12:-6]
    rsi_b = df["rsi"].iloc[-6:]
    highs_a = df["high"].iloc[-12:-6]
    highs_b = df["high"].iloc[-6:]
    if lows_b.min() < lows_a.min() and rsi_b.iloc[lows_b.argmin()] > rsi_a.iloc[lows_a.argmin()] and f["rsi"] < 48:
        votar("Divergencia RSI", 1, "MÃ­nimo menor en precio y mÃ­nimo mayor en RSI")
    elif highs_b.max() > highs_a.max() and rsi_b.iloc[highs_b.argmax()] < rsi_a.iloc[highs_a.argmax()] and f["rsi"] > 52:
        votar("Divergencia RSI", -1, "MÃ¡ximo mayor en precio y mÃ¡ximo menor en RSI")

    # 6. Ichimoku + Supertrend + SAR.
    nube_sup = max(f["ichimoku_a"], f["ichimoku_b"])
    nube_inf = min(f["ichimoku_a"], f["ichimoku_b"])
    if f["close"] > nube_sup and f["tenkan"] > f["kijun"] and f["supertrend_dir"] == 1 and f["close"] > f["sar"]:
        votar("Ichimoku + Supertrend + SAR", 1, "Precio sobre nube y soportes dinÃ¡micos")
    elif f["close"] < nube_inf and f["tenkan"] < f["kijun"] and f["supertrend_dir"] == -1 and f["close"] < f["sar"]:
        votar("Ichimoku + Supertrend + SAR", -1, "Precio bajo nube y resistencias dinÃ¡micas")

    # 7. Retroceso Fibonacci aproximado en tramo reciente.
    tramo = df.iloc[-35:-2]
    alto = tramo["high"].max()
    bajo = tramo["low"].min()
    amplitud = alto - bajo
    if amplitud > 0:
        nivel_50 = alto - amplitud * 0.50
        nivel_618 = alto - amplitud * 0.618
        if tendencia(f) == 1 and nivel_618 <= f["low"] <= nivel_50 and f["close"] > f["open"]:
            votar("Retroceso Fibonacci", 1, "Retroceso a zona 50%-61.8% con rechazo")
        elif tendencia(f) == -1:
            n50 = bajo + amplitud * 0.50
            n618 = bajo + amplitud * 0.618
            if n50 <= f["high"] <= n618 and f["close"] < f["open"]:
                votar("Retroceso Fibonacci", -1, "Retroceso a zona 50%-61.8% con rechazo")

    # 8. Confluencia hÃ­brida de momentum, fuerza y direcciÃ³n.
    if (
        f["ema9"] > f["ema21"]
        and f["macd_hist"] > 0
        and f["plus_di"] > f["minus_di"]
        and f["adx"] >= 20
        and f["close"] > f["ema50"]
    ):
        votar("Confluencia hÃ­brida", 1, "Momentum y fuerza direccional compradores")
    elif (
        f["ema9"] < f["ema21"]
        and f["macd_hist"] < 0
        and f["minus_di"] > f["plus_di"]
        and f["adx"] >= 20
        and f["close"] < f["ema50"]
    ):
        votar("Confluencia hÃ­brida", -1, "Momentum y fuerza direccional vendedores")

    # Estrategia de respaldo: solo cuando 7 de 8 condiciones
    # tÃ©cnicas apoyan la misma direcciÃ³n.
    condiciones_compra = [
        f["ema9"] > f["ema21"],
        f["ema21"] > f["ema50"],
        f["close"] > f["ema200"],
        f["macd"] > f["macd_signal"],
        f["rsi"] > 50,
        f["plus_di"] > f["minus_di"],
        f["supertrend_dir"] == 1,
        f["close"] > f["sar"],
    ]
    condiciones_venta = [
        f["ema9"] < f["ema21"],
        f["ema21"] < f["ema50"],
        f["close"] < f["ema200"],
        f["macd"] < f["macd_signal"],
        f["rsi"] < 50,
        f["minus_di"] > f["plus_di"],
        f["supertrend_dir"] == -1,
        f["close"] < f["sar"],
    ]

    respaldo = 0
    if sum(condiciones_compra) >= 7:
        respaldo = 1
    elif sum(condiciones_venta) >= 7:
        respaldo = -1

    # 20 estrategias complementarias. Son reglas tÃ©cnicas explÃ­citas;
    # no son 20 "confirmaciones mÃ¡gicas" ni garantizan resultados.
    extras = []

    def extra(nombre, direccion, razon):
        if direccion in (1, -1):
            extras.append({"nombre": nombre, "direccion": direccion, "razon": razon})

    # 9. Cruce EMA 9/21 reciente
    if p["ema9"] <= p["ema21"] and f["ema9"] > f["ema21"]:
        extra("Cruce EMA 9/21", 1, "Cruce reciente de medias rÃ¡pidas")
    elif p["ema9"] >= p["ema21"] and f["ema9"] < f["ema21"]:
        extra("Cruce EMA 9/21", -1, "Cruce reciente de medias rÃ¡pidas")

    # 10. MACD cruza su seÃ±al
    if p["macd"] <= p["macd_signal"] and f["macd"] > f["macd_signal"]:
        extra("Cruce MACD", 1, "MACD cruza al alza")
    elif p["macd"] >= p["macd_signal"] and f["macd"] < f["macd_signal"]:
        extra("Cruce MACD", -1, "MACD cruza a la baja")

    # 11. Momentum RSI
    if p["rsi"] <= 50 < f["rsi"] and f["rsi"] < 70:
        extra("Momentum RSI", 1, "RSI recupera el nivel 50")
    elif p["rsi"] >= 50 > f["rsi"] and f["rsi"] > 30:
        extra("Momentum RSI", -1, "RSI pierde el nivel 50")

    # 12. Cruce estocÃ¡stico
    if p["stoch_k"] <= p["stoch_d"] and f["stoch_k"] > f["stoch_d"] and f["stoch_k"] < 80:
        extra("Cruce estocÃ¡stico", 1, "K cruza sobre D sin estar extremadamente alto")
    elif p["stoch_k"] >= p["stoch_d"] and f["stoch_k"] < f["stoch_d"] and f["stoch_k"] > 20:
        extra("Cruce estocÃ¡stico", -1, "K cruza bajo D sin estar extremadamente bajo")

    # 13. CCI cruza cero
    if p["cci"] <= 0 < f["cci"]:
        extra("Cruce CCI", 1, "CCI pasa a terreno positivo")
    elif p["cci"] >= 0 > f["cci"]:
        extra("Cruce CCI", -1, "CCI pasa a terreno negativo")

    # 14. Williams %R sale de sobreventa/sobrecompra
    if p["williams_r"] <= -80 < f["williams_r"]:
        extra("Williams %R", 1, "Sale de zona de sobreventa")
    elif p["williams_r"] >= -20 > f["williams_r"]:
        extra("Williams %R", -1, "Sale de zona de sobrecompra")

    # 15. Ruptura de canal Donchian
    max20 = df["high"].iloc[-21:-1].max()
    min20 = df["low"].iloc[-21:-1].min()
    if f["close"] > max20:
        extra("Ruptura Donchian", 1, "Cierre por encima del mÃ¡ximo de 20 velas")
    elif f["close"] < min20:
        extra("Ruptura Donchian", -1, "Cierre por debajo del mÃ­nimo de 20 velas")

    # 16. ExpansiÃ³n de bandas Bollinger
    ancho_actual = (f["bb_upper"] - f["bb_lower"]) / max(abs(f["bb_mid"]), 1e-10)
    ancho_prev = (p["bb_upper"] - p["bb_lower"]) / max(abs(p["bb_mid"]), 1e-10)
    if ancho_actual > ancho_prev * 1.08 and f["close"] > f["bb_mid"]:
        extra("ExpansiÃ³n Bollinger", 1, "Bandas se expanden con precio sobre la media")
    elif ancho_actual > ancho_prev * 1.08 and f["close"] < f["bb_mid"]:
        extra("ExpansiÃ³n Bollinger", -1, "Bandas se expanden con precio bajo la media")

    # 17. Rechazo de banda media Bollinger
    if p["close"] <= p["bb_mid"] and f["close"] > f["bb_mid"] and vela_alcista(f):
        extra("Rechazo banda media", 1, "Recupera la media de Bollinger")
    elif p["close"] >= p["bb_mid"] and f["close"] < f["bb_mid"] and vela_bajista(f):
        extra("Rechazo banda media", -1, "Pierde la media de Bollinger")

    # 18. Parabolic SAR cambia de lado
    if p["close"] <= p["sar"] and f["close"] > f["sar"]:
        extra("Giro Parabolic SAR", 1, "Precio pasa por encima del SAR")
    elif p["close"] >= p["sar"] and f["close"] < f["sar"]:
        extra("Giro Parabolic SAR", -1, "Precio pasa por debajo del SAR")

    # 19. Giro Supertrend
    if int(p["supertrend_dir"]) == -1 and int(f["supertrend_dir"]) == 1:
        extra("Giro Supertrend", 1, "Supertrend cambia a alcista")
    elif int(p["supertrend_dir"]) == 1 and int(f["supertrend_dir"]) == -1:
        extra("Giro Supertrend", -1, "Supertrend cambia a bajista")

    # 20. DI/ADX
    if f["plus_di"] > f["minus_di"] and f["adx"] >= 18:
        extra("Fuerza direccional ADX", 1, "DI comprador domina con fuerza")
    elif f["minus_di"] > f["plus_di"] and f["adx"] >= 18:
        extra("Fuerza direccional ADX", -1, "DI vendedor domina con fuerza")

    # 21. Vela envolvente
    if p["close"] < p["open"] and f["close"] > f["open"] and f["close"] >= p["open"] and f["open"] <= p["close"]:
        extra("Envolvente alcista", 1, "Cuerpo actual envuelve el cuerpo previo")
    elif p["close"] > p["open"] and f["close"] < f["open"] and f["close"] <= p["open"] and f["open"] >= p["close"]:
        extra("Envolvente bajista", -1, "Cuerpo actual envuelve el cuerpo previo")

    # 22. Pin bar/rechazo de mecha
    if mecha_inf / rango >= 0.55 and f["close"] > f["open"]:
        extra("Pin bar alcista", 1, "Mecha inferior larga y cierre alcista")
    elif mecha_sup / rango >= 0.55 and f["close"] < f["open"]:
        extra("Pin bar bajista", -1, "Mecha superior larga y cierre bajista")

    # 23. Inside bar y ruptura
    inside_prev = p["high"] < p2["high"] and p["low"] > p2["low"]
    if inside_prev and f["close"] > p2["high"]:
        extra("Ruptura inside bar", 1, "Ruptura del mÃ¡ximo de la vela madre")
    elif inside_prev and f["close"] < p2["low"]:
        extra("Ruptura inside bar", -1, "Ruptura del mÃ­nimo de la vela madre")

    # 24. Tres velas de impulso
    ultimas = df.iloc[-3:]
    if all(ultimas["close"] > ultimas["open"]) and ultimas["close"].is_monotonic_increasing:
        extra("Impulso de tres velas", 1, "Tres cierres alcistas consecutivos")
    elif all(ultimas["close"] < ultimas["open"]) and ultimas["close"].is_monotonic_decreasing:
        extra("Impulso de tres velas", -1, "Tres cierres bajistas consecutivos")

    # 25. Pivot de la sesiÃ³n/ventana reciente
    pivote = (df["high"].iloc[-20:].max() + df["low"].iloc[-20:].min() + df["close"].iloc[-20:].iloc[-1]) / 3
    if p["close"] <= pivote < f["close"]:
        extra("Cruce de pivote", 1, "Precio cruza el pivote al alza")
    elif p["close"] >= pivote > f["close"]:
        extra("Cruce de pivote", -1, "Precio cruza el pivote a la baja")

    # 26. Fibonacci 38.2%-61.8% (retroceso con direcciÃ³n dominante)
    tramo_extra = df.iloc[-40:-1]
    hi = float(tramo_extra["high"].max())
    lo = float(tramo_extra["low"].min())
    rango_extra = hi - lo
    if rango_extra > 0 and tendencia(f) == 1:
        zona_a, zona_b = hi - rango_extra * 0.618, hi - rango_extra * 0.382
        if zona_a <= f["low"] <= zona_b and vela_alcista(f):
            extra("Retroceso Fibonacci extendido", 1, "Rechazo alcista en zona de retroceso")
    elif rango_extra > 0 and tendencia(f) == -1:
        zona_a, zona_b = lo + rango_extra * 0.382, lo + rango_extra * 0.618
        if zona_a <= f["high"] <= zona_b and vela_bajista(f):
            extra("Retroceso Fibonacci extendido", -1, "Rechazo bajista en zona de retroceso")

    # 27. Divergencia MACD simplificada
    if df["low"].iloc[-5:].min() < df["low"].iloc[-10:-5].min() and df["macd_hist"].iloc[-5:].min() > df["macd_hist"].iloc[-10:-5].min():
        extra("Divergencia MACD alcista", 1, "Precio hace mÃ­nimo menor y MACD mÃ­nimo mayor")
    elif df["high"].iloc[-5:].max() > df["high"].iloc[-10:-5].max() and df["macd_hist"].iloc[-5:].max() < df["macd_hist"].iloc[-10:-5].max():
        extra("Divergencia MACD bajista", -1, "Precio hace mÃ¡ximo mayor y MACD mÃ¡ximo menor")

    # 28. Ruptura de microestructura
    swing_hi = df["high"].iloc[-8:-2].max()
    swing_lo = df["low"].iloc[-8:-2].min()
    if f["close"] > swing_hi and f["close"] > f["open"]:
        extra("Cambio de estructura alcista", 1, "Cierre rompe mÃ¡ximo local")
    elif f["close"] < swing_lo and f["close"] < f["open"]:
        extra("Cambio de estructura bajista", -1, "Cierre rompe mÃ­nimo local")

    # 29. ReversiÃ³n de extremo con confirmaciÃ³n de vela
    if f["rsi"] < 35 and f["close"] > f["open"] and mecha_inf > cuerpo:
        extra("ReversiÃ³n de sobreventa", 1, "RSI bajo con rechazo comprador")
    elif f["rsi"] > 65 and f["close"] < f["open"] and mecha_sup > cuerpo:
        extra("ReversiÃ³n de sobrecompra", -1, "RSI alto con rechazo vendedor")

    # 30. Canal ATR / impulso relativo
    if f["close"] > p["high"] and (f["close"] - f["open"]) > 0.35 * f["atr"]:
        extra("Impulso ATR alcista", 1, "Cuerpo comprador supera umbral ATR")
    elif f["close"] < p["low"] and (f["open"] - f["close"]) > 0.35 * f["atr"]:
        extra("Impulso ATR bajista", -1, "Cuerpo vendedor supera umbral ATR")

    votos.extend(extras)
    return votos, respaldo


# ---------------- 20 FILTROS ANTI-TRAMPA ----------------

def evaluar_filtros(df: pd.DataFrame, direccion: int) -> Tuple[int, List[str], List[str]]:
    f = df.iloc[-1]
    p = df.iloc[-2]
    aprobados = []
    rechazados = []

    cuerpo = abs(f["close"] - f["open"])
    rango = max(f["high"] - f["low"], 1e-10)
    mecha_sup = f["high"] - max(f["open"], f["close"])
    mecha_inf = min(f["open"], f["close"]) - f["low"]
    atr = max(f["atr"], 1e-10)

    checks = [
        ("Tendencia EMA alineada", (f["ema9"] > f["ema21"] if direccion == 1 else f["ema9"] < f["ema21"])),
        ("Precio del lado correcto de EMA 50", (f["close"] > f["ema50"] if direccion == 1 else f["close"] < f["ema50"])),
        ("Precio del lado correcto de EMA 200", (f["close"] > f["ema200"] if direccion == 1 else f["close"] < f["ema200"])),
        ("MACD confirma direcciÃ³n", (f["macd"] > f["macd_signal"] if direccion == 1 else f["macd"] < f["macd_signal"])),
        ("Histograma MACD acompaÃ±a", (f["macd_hist"] > 0 if direccion == 1 else f["macd_hist"] < 0)),
        ("RSI no contradice", (45 <= f["rsi"] <= 72 if direccion == 1 else 28 <= f["rsi"] <= 55)),
        ("ADX muestra fuerza mÃ­nima", f["adx"] >= 15),
        ("DI confirma direcciÃ³n", (f["plus_di"] > f["minus_di"] if direccion == 1 else f["minus_di"] > f["plus_di"])),
        ("Supertrend acompaÃ±a", (f["supertrend_dir"] == direccion)),
        ("SAR acompaÃ±a", (f["close"] > f["sar"] if direccion == 1 else f["close"] < f["sar"])),
        ("Ichimoku no contradice", (f["close"] > min(f["ichimoku_a"], f["ichimoku_b"]) if direccion == 1 else f["close"] < max(f["ichimoku_a"], f["ichimoku_b"]))),
        ("Vela cierra en direcciÃ³n", (f["close"] > f["open"] if direccion == 1 else f["close"] < f["open"])),
        ("Cuerpo de vela suficiente", cuerpo / rango >= 0.25),
        ("No hay mecha contraria dominante", (mecha_inf <= cuerpo * 1.8 if direccion == 1 else mecha_sup <= cuerpo * 1.8)),
        ("Rango no excesivo frente ATR", rango <= atr * 2.2),
        ("No estÃ¡ demasiado extendido de EMA 21", abs(f["close"] - f["ema21"]) <= atr * 2.0),
        ("EstocÃ¡stico no extremo contrario", (f["stoch_k"] < 90 if direccion == 1 else f["stoch_k"] > 10)),
        ("CCI no extremo contrario", (f["cci"] < 200 if direccion == 1 else f["cci"] > -200)),
        ("Williams %R no extremo contrario", (f["williams_r"] > -95 if direccion == 1 else f["williams_r"] < -5)),
        ("No hay vela contraria de rango anormal", not (
            (p["close"] < p["open"] if direccion == 1 else p["close"] > p["open"])
            and p["high"] - p["low"] > atr * 2.5
        )),
    ]

    for nombre, ok in checks:
        if bool(ok) and not pd.isna(ok):
            aprobados.append(nombre)
        else:
            rechazados.append(nombre)

    return len(aprobados), aprobados, rechazados


# ---------------- ANALISIS M15 Y MULTITEMPORAL ----------------

def analizar_par_m15(par: str) -> Optional[dict]:
    velas = obtener_velas(par, TIMEFRAME_PRINCIPAL)
    if velas is None:
        return None

    df = calcular_indicadores(velas)
    if df is None or len(df) < 220:
        return None

    votos, respaldo = estrategias(df)
    conteo = {
        1: sum(1 for v in votos if v["direccion"] == 1),
        -1: sum(1 for v in votos if v["direccion"] == -1),
    }

    # Se puntÃºan COMPRA y VENTA por separado; no se descarta el par
    # solo porque ninguna estrategia principal haya dado un voto.
    resultados = []
    for direccion in (1, -1):
        propios = [v for v in votos if v["direccion"] == direccion]
        contrarios = [v for v in votos if v["direccion"] != direccion]
        filtros, aprobados, rechazados = evaluar_filtros(df, direccion)
        f = df.iloc[-1]

        # Respaldo adaptativo: confluencia de indicadores independientes.
        adaptativos = 0
        condiciones = [
            f["ema9"] > f["ema21"] if direccion == 1 else f["ema9"] < f["ema21"],
            f["close"] > f["ema50"] if direccion == 1 else f["close"] < f["ema50"],
            f["close"] > f["ema200"] if direccion == 1 else f["close"] < f["ema200"],
            f["macd_hist"] > 0 if direccion == 1 else f["macd_hist"] < 0,
            f["plus_di"] > f["minus_di"] if direccion == 1 else f["minus_di"] > f["plus_di"],
            f["supertrend_dir"] == direccion,
            f["close"] > f["sar"] if direccion == 1 else f["close"] < f["sar"],
            f["rsi"] >= 50 if direccion == 1 else f["rsi"] <= 50,
            f["close"] > f["bb_mid"] if direccion == 1 else f["close"] < f["bb_mid"],
            f["tenkan"] > f["kijun"] if direccion == 1 else f["tenkan"] < f["kijun"],
        ]
        adaptativos = sum(bool(x) for x in condiciones)

        # Penaliza seÃ±ales opuestas y filtros incumplidos.
        puntuacion = (
            28
            + min(conteo[direccion], 12) * 2.4
            + filtros * 1.05
            + adaptativos * 1.25
            + min(float(f["adx"]), 35) * 0.25
            - min(len(contrarios), 10) * 1.8
        )
        if respaldo == direccion:
            puntuacion += 5
        puntuacion = max(0, min(100, puntuacion))

        resultados.append({
            "par": par,
            "direccion": direccion,
            "puntuacion": round(float(puntuacion), 1),
            "votos": propios,
            "votos_contrarios": contrarios,
            "votos_totales": len(votos),
            "filtros": filtros,
            "filtros_aprobados": aprobados,
            "filtros_rechazados": rechazados,
            "respaldo": respaldo == direccion,
            "adaptativos": adaptativos,
            "precio": float(f["close"]),
            "rsi": float(f["rsi"]),
            "adx": float(f["adx"]),
            "atr": float(f["atr"]),
            "volatilidad_pct": float(f["atr"] / max(abs(f["close"]), 1e-10) * 100),
            "marcos_revisados": 0,
            "marcos_validos": 0,
            "mtf": 0,
        })

    resultados.sort(key=lambda x: x["puntuacion"], reverse=True)
    mejor = resultados[0]
    # Si el mercado no aporta ni datos ni direcciÃ³n tÃ©cnica mÃ­nima,
    # se deja registrado como dÃ©bil; no se inventa una probabilidad.
    if mejor["votos_totales"] == 0 and mejor["adaptativos"] < 4:
        mejor["calidad"] = "MUY BAJA"
    elif mejor["puntuacion"] < 55:
        mejor["calidad"] = "BAJA"
    elif mejor["puntuacion"] < 70:
        mejor["calidad"] = "MODERADA"
    else:
        mejor["calidad"] = "ALTA"
    return mejor


def confirmar_marco(par: str, intervalo: str, direccion: int) -> bool:
    velas = obtener_velas(par, intervalo)
    if velas is None:
        return False
    df = calcular_indicadores(velas)
    if df is None:
        return False
    f = df.iloc[-1]

    if direccion == 1:
        return bool(
            f["ema9"] > f["ema21"]
            and f["macd"] > f["macd_signal"]
            and f["close"] > f["ema50"]
        )
    return bool(
        f["ema9"] < f["ema21"]
        and f["macd"] < f["macd_signal"]
        and f["close"] < f["ema50"]
    )


def aplicar_confirmacion_mtf(candidato: dict) -> Optional[dict]:
    validos = 0
    revisados = 0

    for intervalo in TIMEFRAMES_CONFIRMACION:
        # Si el proveedor no entrega datos, no se cuenta como confirmacion.
        velas = obtener_velas(candidato["par"], intervalo)
        if velas is None:
            continue
        df = calcular_indicadores(velas)
        if df is None:
            continue

        revisados += 1
        f = df.iloc[-1]
        if candidato["direccion"] == 1:
            confirma = (
                f["ema9"] > f["ema21"]
                and f["macd"] > f["macd_signal"]
                and f["close"] > f["ema50"]
            )
        else:
            confirma = (
                f["ema9"] < f["ema21"]
                and f["macd"] < f["macd_signal"]
                and f["close"] < f["ema50"]
            )

        if bool(confirma):
            validos += 1

    candidato["marcos_revisados"] = revisados
    candidato["marcos_validos"] = validos
    candidato["mtf"] = validos

    # La falta de confirmacion MTF resta fuerza, pero no borra
    # automaticamente el mejor candidato de todos los pares.
    if revisados == 0:
        candidato["puntuacion"] = max(0, candidato["puntuacion"] - 8)
    else:
        candidato["puntuacion"] = min(
            100,
            round(candidato["puntuacion"] + validos * 2.0 - (revisados - validos) * 1.5, 1),
        )
    if candidato["puntuacion"] < 55:
        candidato["calidad"] = "BAJA"
    elif candidato["puntuacion"] < 70:
        candidato["calidad"] = "MODERADA"
    else:
        candidato["calidad"] = "ALTA"
    return candidato


def analizar_todos_los_pares(confirmar_mtf: bool = False) -> Tuple[Optional[dict], dict]:
    candidatos = []
    errores = 0
    sin_datos = 0

    logger.info("Iniciando escaneo completo de %s pares en M15", len(PARES))
    for indice, par in enumerate(PARES, start=1):
        try:
            resultado = analizar_par_m15(par)
            if resultado is not None:
                candidatos.append(resultado)
            else:
                sin_datos += 1
            logger.info("Escaneo M15 %s/%s: %s", indice, len(PARES), par)
        except Exception:
            errores += 1
            logger.exception("Fallo analizando %s", par)

    # Favorece volatilidad relativa moderada; evita pares excesivamente errÃ¡ticos.
    if candidatos:
        vols = [c["volatilidad_pct"] for c in candidatos if c.get("volatilidad_pct", 0) > 0]
        mediana_vol = float(np.median(vols)) if vols else 0.0
        for c in candidatos:
            if mediana_vol > 0:
                desviacion = abs(c["volatilidad_pct"] - mediana_vol) / mediana_vol
                c["puntuacion"] = round(max(0, min(100, c["puntuacion"] + 5 - min(desviacion, 2.5) * 3)), 1)
    candidatos.sort(key=lambda x: x["puntuacion"], reverse=True)
    # Las consultas MTF se reservan para el escaneo final para cuidar la cuota.
    confirmados = []
    if confirmar_mtf:
        preseleccion = candidatos[:CANTIDAD_CANDIDATOS_MTF]
        for candidato in preseleccion:
            try:
                revisado = aplicar_confirmacion_mtf(candidato)
                if revisado is not None:
                    confirmados.append(revisado)
            except Exception:
                errores += 1
                logger.exception("Fallo MTF en %s", candidato["par"])

    confirmados.sort(key=lambda x: x["puntuacion"], reverse=True)
    mejor = confirmados[0] if confirmados else (candidatos[0] if candidatos else None)

    resumen = {
        "pares_revisados": len(PARES),
        "pares_con_datos": len(PARES) - sin_datos,
        "candidatos_m15": len(candidatos),
        "candidatos_mtf": len(confirmados),
        "errores": errores,
        # Solo se usa internamente para el Ãºltimo desempate MTF.
        "finalistas": candidatos[:CANTIDAD_CANDIDATOS_MTF],
    }
    return mejor, resumen


# ---------------- MENSAJES TELEGRAM ----------------

def texto_inicio() -> str:
    return (
        "ð¤ BOT DE ANALISIS M15 ACTIVO\n\n"
        "Comando disponible:\n"
        "/senal - Analiza los 18 pares y busca la mejor oportunidad.\n\n"
        "Configuracion:\n"
        "â¢ Temporalidad principal: M15\n"
        "â¢ Expiracion de referencia: 15 minutos\n"
        "â¢ Confirmaciones: M5, M30 y H1\n"
        "â¢ 8 estrategias principales + 22 complementarias\n"
        "â¢ 20 filtros anti-trampa y confluencia adaptativa\n"
        "â¢ Compara COMPRA contra VENTA\n"
        "â¢ Reescaneo periÃ³dico y revisiÃ³n MTF final\n"
        "â¢ SeÃ±al 20 segundos antes del prÃ³ximo cierre M15\n\n"
        "El Ã­ndice es tÃ©cnico, no una probabilidad ni garantÃ­a de ganancias."
    )


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not chat_autorizado(update):
        return
    await update.message.reply_text(texto_inicio())


def crear_mensaje_senal(resultado: dict, resumen: dict, cierre_actual: datetime) -> str:
    direccion = "ð¢ COMPRA" if resultado["direccion"] == 1 else "ð´ VENTA"
    estrategias_texto = "\n".join(
        f"â¢ {v['nombre']}: {v['razon']}" for v in resultado["votos"][:12]
    )
    if not estrategias_texto:
        estrategias_texto = "â¢ No hubo estrategia clÃ¡sica dominante; decisiÃ³n por confluencia adaptativa."
    if resultado["respaldo"]:
        estrategias_texto += "\nâ¢ Respaldo tÃ©cnico de 7/8 condiciones alineadas."

    inicio_objetivo = cierre_actual
    fin_objetivo = cierre_actual + timedelta(minutes=TIMEFRAME_EXPIRACION)
    confianza = resultado["puntuacion"]

    return (
        "ð¨ SEÃAL PARA LA PRÃXIMA VELA M15\n\n"
        f"ð Par seleccionado: {resultado['par']}\n"
        f"ð¯ DIRECCIÃN: {direccion}\n"
        f"â± Vela objetivo: {inicio_objetivo.strftime('%H:%M')}â{fin_objetivo.strftime('%H:%M')}\n"
        f"â ExpiraciÃ³n: 15 minutos\n"
        f"ð° Ãltimo precio recibido: {formato_precio(resultado['precio'])}\n"
        f"ð Ãndice de confluencia: {confianza}/100 ({resultado.get('calidad', 'SIN CLASIFICAR')})\n"
        f"ð§­ Confirmaciones MTF: {resultado['marcos_validos']}/{resultado['marcos_revisados']} marcos disponibles\n"
        f"ð§© Estrategias a favor: {len(resultado['votos'])}\n"
        f"âï¸ Estrategias en contra: {len(resultado['votos_contrarios'])}\n"
        f"ð¡ Volatilidad ATR relativa: {resultado.get('volatilidad_pct', 0):.4f}%\n"
        f"ð¡ Filtros aprobados: {resultado['filtros']}/20\n"
        f"ð¬ Confirmaciones adaptativas: {resultado.get('adaptativos', 0)}/10\n\n"
        "ESTRATEGIAS QUE APOYAN LA DIRECCIÃN:\n"
        f"{estrategias_texto}\n\n"
        f"ð¡ Pares revisados: {resumen['pares_revisados']}/18\n"
        f"ð¥ Pares con datos vÃ¡lidos: {resumen['pares_con_datos']}/18\n"
        f"â ï¸ Errores de consulta: {resumen['errores']}\n\n"
        "NOTA: el Ã­ndice es una puntuaciÃ³n tÃ©cnica, no un porcentaje de probabilidad "
        "ni garantÃ­a de ganar. Twelve Data no garantiza precios idÃ©nticos al OTC de Quotex."
    )


def proximo_cierre_m15(ahora: datetime) -> datetime:
    """Devuelve el prÃ³ximo cierre M15 con al menos 20 s para preparar la seÃ±al."""
    ts = ahora.timestamp()
    siguiente = (math.floor(ts / 900) + 1) * 900
    cierre = datetime.fromtimestamp(siguiente, TZ)
    segundos_restantes = (cierre - ahora).total_seconds()

    # Si el usuario pidiÃ³ la seÃ±al cuando ya quedan menos de 20 s,
    # no se improvisa: se apunta al cierre M15 siguiente.
    if segundos_restantes < SEGUNDOS_ANTES_DEL_CIERRE:
        cierre += timedelta(minutes=15)
    return cierre


async def senal(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not chat_autorizado(update):
        return

    lock = context.application.bot_data.setdefault("scan_lock", asyncio.Lock())
    if lock.locked():
        await update.message.reply_text(
            "â³ Ya hay una solicitud /senal en proceso. Espera a que termine."
        )
        return

    async with lock:
        ahora = hora_local()
        cierre_objetivo = proximo_cierre_m15(ahora)
        hora_envio = cierre_objetivo - timedelta(seconds=SEGUNDOS_ANTES_DEL_CIERRE)
        inicio_objetivo = cierre_objetivo
        fin_objetivo = inicio_objetivo + timedelta(minutes=15)

        aviso = await update.message.reply_text(
            "ð RECIBÃ TU COMANDO.\n\n"
            "Estoy analizando los 18 pares, comparando COMPRA contra VENTA "
            "y evaluando estrategias, filtros, volatilidad y confirmaciones.\n\n"
            f"ð EnviarÃ© la seÃ±al a las {hora_envio.strftime('%H:%M:%S')}.\n"
            f"ð¯ SerÃ¡ para la vela {inicio_objetivo.strftime('%H:%M')}â{fin_objetivo.strftime('%H:%M')}.\n\n"
            "HarÃ© nuevos recorridos durante la espera y una comprobaciÃ³n multitemporal final antes de enviarla."
        )

        mejor_global = None
        resumen_global = {
            "pares_revisados": 0,
            "pares_con_datos": 0,
            "candidatos_m15": 0,
            "candidatos_mtf": 0,
            "errores": 0,
        }

        try:
            # Primer escaneo inmediato.
            mejor_global, resumen_global = await asyncio.to_thread(analizar_todos_los_pares, False)
            ultimo_escaneo = time.monotonic()
            logger.info(
                "Primer escaneo completado; prÃ³ximo envÃ­o programado para %s",
                hora_envio.isoformat(),
            )

            # Durante la espera, vuelve a recorrer los 18 pares cada 5 min.
            # En los Ãºltimos 65 segundos desempata los dos mejores con M5/M30/H1.
            while True:
                ahora = hora_local()
                faltan = (hora_envio - ahora).total_seconds()
                if faltan <= 0:
                    break

                desde_ultimo = time.monotonic() - ultimo_escaneo
                falta_para_reescaneo = max(0, INTERVALO_REESCANEO_SEGUNDOS - desde_ultimo)

                if faltan <= 85:
                    # Desempate final de los dos mejores pares ya analizados
                    # en los 18 instrumentos: M5, M30 y H1.
                    await aviso.edit_text(
                        "ð¬ COMPROBACIÃN FINAL\n\n"
                        "Ya comparÃ© los 18 pares. Ahora estoy verificando los "
                        "dos mejores candidatos en M5, M30 y H1 antes de elegir.\n"
                        f"ð¤ Hora programada: {hora_envio.strftime('%H:%M:%S')}"
                    )
                    finalistas = resumen_global.get("finalistas", [])
                    revisados_finales = []
                    for candidato in finalistas[:CANTIDAD_CANDIDATOS_MTF]:
                        try:
                            confirmado = await asyncio.to_thread(
                                aplicar_confirmacion_mtf, candidato
                            )
                            if confirmado is not None:
                                revisados_finales.append(confirmado)
                        except Exception:
                            logger.exception("Error en desempate MTF de %s", candidato.get("par"))
                    if revisados_finales:
                        revisados_finales.sort(
                            key=lambda x: x["puntuacion"], reverse=True
                        )
                        mejor_global = revisados_finales[0]
                        resumen_global["candidatos_mtf"] = len(revisados_finales)
                    break

                espera = min(10, max(1, falta_para_reescaneo), max(1, faltan - 85))
                await asyncio.sleep(espera)

                if (
                    time.monotonic() - ultimo_escaneo >= INTERVALO_REESCANEO_SEGUNDOS
                    and (hora_envio - hora_local()).total_seconds() > 85
                ):
                    await aviso.edit_text(
                        "ð ANÃLISIS EN CURSO\n\n"
                        "Estoy volviendo a revisar los 18 pares, comparando COMPRA y VENTA "
                        "y actualizando la clasificaciÃ³n de los candidatos.\n"
                        f"ð¯ PrÃ³xima vela: {inicio_objetivo.strftime('%H:%M')}â{fin_objetivo.strftime('%H:%M')}\n"
                        f"ð¤ SeÃ±al programada: {hora_envio.strftime('%H:%M:%S')}"
                    )
                    nuevo, resumen_nuevo = await asyncio.to_thread(analizar_todos_los_pares, False)
                    if nuevo is not None:
                        mejor_global, resumen_global = nuevo, resumen_nuevo
                    else:
                        resumen_global = resumen_nuevo
                    ultimo_escaneo = time.monotonic()

            # La hora objetivo es exacta: si el proveedor tarda y ya pasÃ³
            # HH:MM:40, se omite en vez de mandar una seÃ±al fuera de tiempo.
            ahora_envio = hora_local()
            if ahora_envio > hora_envio:
                await aviso.edit_text(
                    "â ï¸ NO SE ENVÃA: LA COMPROBACIÃN TERMINÃ DESPUÃS DE LA HORA PROGRAMADA.\n\n"
                    f"Hora programada: {hora_envio.strftime('%H:%M:%S')}. "
                    f"FinalizaciÃ³n: {ahora_envio.strftime('%H:%M:%S')}.\n"
                    "No voy a mandar una seÃ±al tarde ni fuera de la apertura de la vela."
                )
                return

            # Espera exacta hasta HH:MM:40, sin enviar antes.
            restantes = (hora_envio - hora_local()).total_seconds()
            if restantes > 0:
                await asyncio.sleep(restantes)

            if mejor_global is None:
                await aviso.edit_text(
                    "â ï¸ NO PUDE FORMAR UNA SELECCIÃN RESPONSABLE.\n\n"
                    f"Datos vÃ¡lidos: {resumen_global.get('pares_con_datos', 0)}/18 pares.\n"
                    f"Errores de consulta: {resumen_global.get('errores', 0)}.\n\n"
                    "No voy a inventar una direcciÃ³n si la fuente no entregÃ³ datos suficientes. "
                    "Revisa la conexiÃ³n y los lÃ­mites de Twelve Data."
                )
                return

            # Nunca mandar tarde una seÃ±al cuya vela objetivo ya comenzÃ³.
            hora_real_envio = hora_local()
            if hora_real_envio >= cierre_objetivo:
                await aviso.edit_text(
                    "â ï¸ EL ANÃLISIS TERMINÃ TARDE PARA ESTA VELA.\n\n"
                    f"La vela objetivo comenzaba a las {cierre_objetivo.strftime('%H:%M:%S')}. "
                    f"El anÃ¡lisis terminÃ³ a las {hora_real_envio.strftime('%H:%M:%S')}.\\n"
                    "No enviarÃ© una seÃ±al atrasada para evitar que entres en una vela que ya pasÃ³."
                )
                return

            # La seÃ±al apunta a la vela que comienza justo en el cierre objetivo.
            await aviso.edit_text(
                crear_mensaje_senal(mejor_global, resumen_global, cierre_objetivo)
            )

        except Exception as exc:
            logger.exception("Error general durante /senal")
            await aviso.edit_text(
                "â Error durante el anÃ¡lisis programado.\n"
                f"Detalle: {str(exc)[:600]}\n\n"
                "Revisa los registros de Render y el lÃ­mite de consultas de Twelve Data."
            )


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    logger.exception("Error no controlado de Telegram", exc_info=context.error)


# ---------------- INICIO DEL BOT ----------------

def main():
    logger.info("Iniciando bot...")
    logger.info("Zona horaria: %s", TZ)
    logger.info("Pares configurados: %s", len(PARES))

    # Python 3.14 ya no crea automaticamente un event loop
    # para el hilo principal. python-telegram-bot run_polling()
    # necesita que exista uno antes de arrancar.
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    application = (
        ApplicationBuilder()
        .token(BOT_TOKEN)
        .build()
    )

    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("senal", senal))
    application.add_error_handler(error_handler)

    logger.info("Bot iniciado y esperando comandos de Telegram")
    application.run_polling(
        drop_pending_updates=True,
        allowed_updates=Update.ALL_TYPES,
        close_loop=True,
    )


if __name__ == "__main__":
    main()
