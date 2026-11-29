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
PAUSA_ENTRE_CONSULTAS = 0.15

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
    if not votos and respaldo == 0:
        return None

    compras = sum(1 for v in votos if v["direccion"] == 1)
    ventas = sum(1 for v in votos if v["direccion"] == -1)

    if compras > ventas:
        direccion = 1
    elif ventas > compras:
        direccion = -1
    elif respaldo:
        direccion = respaldo
    else:
        return None

    votos_direccion = [v for v in votos if v["direccion"] == direccion]
    votos_contrarios = [v for v in votos if v["direccion"] != direccion]

    if len(votos_direccion) < MIN_VOTOS_ESTRATEGIAS and respaldo != direccion:
        return None
    if len(votos_contrarios) > 0 and len(votos_direccion) <= len(votos_contrarios):
        return None

    cantidad_filtros, aprobados, rechazados = evaluar_filtros(df, direccion)
    if cantidad_filtros < MIN_FILTROS:
        return None

    # Puntuacion interpretable: votos, filtros y fuerza.
    puntuacion = min(
        90,
        48
        + len(votos_direccion) * 7
        + cantidad_filtros * 1.1
        + min(float(df.iloc[-1]["adx"]), 35) * 0.35,
    )

    es_respaldo = False
    if len(votos_direccion) < MIN_VOTOS_ESTRATEGIAS:
        if respaldo != direccion or cantidad_filtros < 16:
            return None
        puntuacion = max(puntuacion, MIN_PUNTUACION_RESPALDO)
        es_respaldo = True

    if puntuacion < MIN_PUNTUACION:
        return None

    return {
        "par": par,
        "direccion": direccion,
        "puntuacion": round(float(puntuacion), 1),
        "votos": votos_direccion,
        "votos_contrarios": votos_contrarios,
        "filtros": cantidad_filtros,
        "filtros_aprobados": aprobados,
        "filtros_rechazados": rechazados,
        "respaldo": es_respaldo,
        "precio": float(df.iloc[-1]["close"]),
        "rsi": float(df.iloc[-1]["rsi"]),
        "adx": float(df.iloc[-1]["adx"]),
        "atr": float(df.iloc[-1]["atr"]),
        "marcos_revisados": 0,
        "marcos_validos": 0,
        "mtf": 0,
    }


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

    # No se acepta un candidato que no haya sido comprobado.
    if revisados < 2 or validos < MIN_CONFIRMACIONES_MTF:
        return None

    candidato["puntuacion"] = min(
        100,
        round(candidato["puntuacion"] + validos * 2.5, 1),
    )
    return candidato


def analizar_todos_los_pares() -> Tuple[Optional[dict], dict]:
    candidatos = []
    errores = 0
    sin_senal = 0

    logger.info("Iniciando escaneo de %s pares en M15", len(PARES))

    for par in PARES:
        try:
            resultado = analizar_par_m15(par)
            if resultado:
                candidatos.append(resultado)
            else:
                sin_senal += 1
        except Exception:
            errores += 1
            logger.exception("Fallo analizando %s", par)

    candidatos.sort(key=lambda x: x["puntuacion"], reverse=True)
    preseleccion = candidatos[:CANTIDAD_CANDIDATOS_MTF]

    confirmados = []
    for candidato in preseleccion:
        try:
            revisado = aplicar_confirmacion_mtf(candidato)
            if revisado:
                confirmados.append(revisado)
        except Exception:
            errores += 1
            logger.exception("Fallo MTF en %s", candidato["par"])

    confirmados.sort(key=lambda x: x["puntuacion"], reverse=True)
    mejor = confirmados[0] if confirmados else None

    resumen = {
        "pares_revisados": len(PARES),
        "candidatos_m15": len(candidatos),
        "candidatos_mtf": len(confirmados),
        "sin_senal": sin_senal,
        "errores": errores,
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
        "â¢ 8 estrategias + estrategia de respaldo\n"
        "â¢ 20 filtros de control\n\n"
        "El bot no ejecuta operaciones. Una seÃ±al no garantiza ganancias."
    )


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not chat_autorizado(update):
        return
    await update.message.reply_text(texto_inicio())


def crear_mensaje_senal(resultado: dict, resumen: dict) -> str:
    direccion = "ð¢ COMPRA" if resultado["direccion"] == 1 else "ð´ VENTA"
    estrategias_texto = "\n".join(
        f"â¢ {v['nombre']}: {v['razon']}"
        for v in resultado["votos"]
    )
    if resultado["respaldo"]:
        estrategias_texto += "\nâ¢ Estrategia de respaldo: 7/8 condiciones alineadas"

    hora = hora_local()
    vencimiento = hora + timedelta(minutes=TIMEFRAME_EXPIRACION)

    return (
        "ð¨ SEÃAL ENCONTRADA\n\n"
        f"ð Par: {resultado['par']}\n"
        f"ð¯ Direccion: {direccion}\n"
        "â± Temporalidad: M15\n"
        "â Expiracion de referencia: 15 minutos\n"
        f"ð° Precio de la ultima vela cerrada: {formato_precio(resultado['precio'])}\n"
        f"ð Puntuacion interna: {resultado['puntuacion']}/100\n"
        f"ð§­ Confirmaciones MTF: {resultado['marcos_validos']}/"
        f"{resultado['marcos_revisados']} marcos revisados\n"
        f"ð Hora del analisis: {hora.strftime('%H:%M:%S')}\n"
        f"ð Referencia +15 min: {vencimiento.strftime('%H:%M:%S')}\n\n"
        "ESTRATEGIAS QUE COINCIDEN:\n"
        f"{estrategias_texto}\n\n"
        f"ð¡ Filtros aprobados: {resultado['filtros']}/20\n"
        f"ð¡ Pares revisados: {resumen['pares_revisados']}/18\n\n"
        "â ï¸ IMPORTANTE: la fuente Twelve Data no garantiza precios "
        "idÃ©nticos al mercado OTC de Quotex. Verifica el grÃ¡fico de Quotex "
        "antes de considerar cualquier operaciÃ³n. No hay garantÃ­a de resultado."
    )


async def senal(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not chat_autorizado(update):
        return

    lock = context.application.bot_data.setdefault("scan_lock", asyncio.Lock())
    if lock.locked():
        await update.message.reply_text(
            "â³ Ya hay un escaneo en curso. Espera a que termine para pedir otra seÃ±al."
        )
        return

    async with lock:
        aviso = await update.message.reply_text(
            "ð Iniciando anÃ¡lisis de los 18 pares en M15.\n"
            "DespuÃ©s revisarÃ© M5, M30 y H1 para los mejores candidatos.\n"
            "Esto puede tardar; no cierres el chat."
        )

        try:
            mejor, resumen = await asyncio.to_thread(analizar_todos_los_pares)

            if mejor is None:
                await aviso.edit_text(
                    "âª NO HAY ENTRADA CONFIRMADA\n\n"
                    f"â¢ Pares revisados: {resumen['pares_revisados']}/18\n"
                    f"â¢ Candidatos M15: {resumen['candidatos_m15']}\n"
                    f"â¢ Candidatos que pasaron MTF: {resumen['candidatos_mtf']}\n"
                    f"â¢ Sin seÃ±al M15: {resumen['sin_senal']}\n"
                    f"â¢ Errores de anÃ¡lisis: {resumen['errores']}\n\n"
                    "No voy a inventar una entrada. Vuelve a intentarlo mÃ¡s tarde."
                )
                return

            await aviso.edit_text(crear_mensaje_senal(mejor, resumen))

        except Exception as exc:
            logger.exception("Error general durante /senal")
            await aviso.edit_text(
                "â OcurriÃ³ un error durante el anÃ¡lisis.\n"
                f"Detalle: {str(exc)[:700]}\n\n"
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
