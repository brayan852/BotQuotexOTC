import os
import threading
import asyncio
from datetime import datetime, timedelta
from http.server import HTTPServer, BaseHTTPRequestHandler
import pandas as pd
import numpy as np
import ta
from telegram import Update
from telegram.ext import ApplicationBuilder, ContextTypes, CommandHandler
from twelvedata import TDClient

# ==============================================
# ✅ SERVIDOR PING CONSTANTE PARA QUE NO SE CAIGA
# ==============================================
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"Bot activo! Ping activo")

def iniciar_servidor_ping():
    puerto = int(os.getenv("PORT", 8080))
    servidor = HTTPServer(("0.0.0.0", puerto), Handler)
    servidor.serve_forever()

hilo_ping = threading.Thread(target=iniciar_servidor_ping, daemon=True)
hilo_ping.start()

# ==============================================
# 🔑 VARIABLES SECRETAS
# ==============================================
BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN")
TD_API_KEY = os.environ.get("TWELVEDATA_API_KEY")
td = TDClient(apikey=TD_API_KEY)

# ==============================================
# 💱 TODOS LOS PARES DE DIVISAS
# ==============================================
simbolos_todos = [
    "EUR/USD", "GBP/USD", "USD/JPY", "AUD/USD", "USD/CAD",
    "NZD/USD", "EUR/GBP", "EUR/JPY", "GBP/JPY", "AUD/JPY",
    "AUD/CAD", "AUD/NZD", "CAD/JPY", "NZD/JPY", "EUR/AUD",
    "EUR/CHF", "GBP/CHF", "USD/CHF"
]

# ==============================================
# 📥 FUNCIÓN PARA DESCARGAR VELAS
# ==============================================
def obtener_velas(simbolo, intervalo):
    try:
        df = td.time_series(
            symbol=simbolo,
            interval=intervalo,
            outputsize=100,
            timezone="America/Santo_Domingo"
        ).as_pandas()
        return df
    except Exception:
        return None

# ==============================================
# 📊 CALCULAR TODOS LOS INDICADORES
# ==============================================
def calcular_indicadores(df):
    df["ema9"] = ta.trend.ema_indicator(df["close"], window=9)
    df["ema21"] = ta.trend.ema_indicator(df["close"], window=21)
    df["ema50"] = ta.trend.ema_indicator(df["close"], window=50)
    df["ema200"] = ta.trend.ema_indicator(df["close"], window=200)

    macd = ta.trend.MACD(df["close"], window_fast=12, window_slow=26, window_sign=9)
    df["macd"] = macd.macd()
    df["macd_signal"] = macd.macd_signal()

    df["rsi"] = ta.momentum.rsi(df["close"], window=14)
    df["adx"] = ta.trend.adx(df["high"], df["low"], df["close"], window=14)

    bollinger = ta.volatility.BollingerBands(df["close"], window=20, window_dev=2)
    df["bb_sup"] = bollinger.bollinger_hband()
    df["bb_inf"] = bollinger.bollinger_lband()

    stoch = ta.momentum.StochasticOscillator(df["high"], df["low"], df["close"], window=14, smooth_window=3)
    df["stoch_k"] = stoch.stoch()
    df["stoch_d"] = stoch.stoch_signal()

    df["atr"] = ta.volatility.average_true_range(df["high"], df["low"], df["close"], window=14)
    df["cci"] = ta.trend.cci(df["high"], df["low"], df["close"], window=20)
    df["williams_r"] = ta.momentum.williams_r(df["high"], df["low"], df["close"], lbp=14)
    return df

# ==============================================
# 🎯 8 ESTRATEGIAS
# ==============================================
def estrategia_1(df):
    u = df.iloc[-1]
    if (u["ema9"] > u["ema21"] and
        u["ema21"] > u["ema50"] and
        u["close"] > u["ema200"] and
        u["macd"] > u["macd_signal"] and
        50 <= u["rsi"] <= 70 and
        u["adx"] > 20):
        return "COMPRA"
    if (u["ema9"] < u["ema21"] and
        u["ema21"] < u["ema50"] and
        u["close"] < u["ema200"] and
        u["macd"] < u["macd_signal"] and
        30 <= u["rsi"] <= 50 and
        u["adx"] > 20):
        return "VENTA"
    return None

def estrategia_2(df):
    u = df.iloc[-1]
    u1 = df.iloc[-2]
    u2 = df.iloc[-3]
    if u2["low"] < u1["low"] and u["close"] > u1["close"] and u["adx"] > 18:
        return "COMPRA"
    if u2["high"] > u1["high"] and u["close"] < u1["close"] and u["adx"] > 18:
        return "VENTA"
    return None

def estrategia_3(df):
    u = df.iloc[-1]
    if (u["close"] <= u["bb_inf"] and
        u["rsi"] < 30 and
        u["stoch_k"] < 25 and
        u["stoch_k"] > u["stoch_d"]):
        return "COMPRA"
    if (u["close"] >= u["bb_sup"] and
        u["rsi"] > 70 and
        u["stoch_k"] > 75 and
        u["stoch_k"] < u["stoch_d"]):
        return "VENTA"
    return None

def estrategia_4(df):
    u = df.iloc[-1]
    max_anteriores = df["high"].iloc[-20:-1].max()
    min_anteriores = df["low"].iloc[-20:-1].min()
    if u["close"] > max_anteriores and u["adx"] > 22:
        return "COMPRA"
    if u["close"] < min_anteriores and u["adx"] > 22:
        return "VENTA"
    return None

def estrategia_5(df):
    u = df.iloc[-1]
    u3 = df.iloc[-4]
    if u["low"] < u3["low"] and u["rsi"] > u3["rsi"] and u["macd"] > u["macd_signal"]:
        return "COMPRA"
    if u["high"] > u3["high"] and u["rsi"] < u3["rsi"] and u["macd"] < u["macd_signal"]:
        return "VENTA"
    return None

def estrategia_6(df):
    u = df.iloc[-1]
    tenkan = (df["high"].iloc[-9:-1].max() + df["low"].iloc[-9:-1].min()) / 2
    kijun = (df["high"].iloc[-26:-1].max() + df["low"].iloc[-26:-1].min()) / 2
    if u["close"] > kijun and tenkan > kijun and u["adx"] > 22:
        return "COMPRA"
    if u["close"] < kijun and tenkan < kijun and u["adx"] > 22:
        return "VENTA"
    return None

def estrategia_7(df):
    u = df.iloc[-1]
    max_reciente = df["high"].iloc[-20:-1].max()
    min_reciente = df["low"].iloc[-20:-1].min()
    nivel_618 = max_reciente - ((max_reciente - min_reciente) * 0.618)
    if u["close"] >= nivel_618 and u["rsi"] > 50 and u["adx"] > 20:
        return "COMPRA"
    if u["close"] <= nivel_618 and u["rsi"] < 50 and u["adx"] > 20:
        return "VENTA"
    return None

def estrategia_8(df):
    u = df.iloc[-1]
    if u["ema9"] > u["ema21"] and u["rsi"] > 50 and u["macd"] > u["macd_signal"] and u["adx"] > 22:
        return "COMPRA"
    if u["ema9"] < u["ema21"] and u["rsi"] < 50 and u["macd"] < u["macd_signal"] and u["adx"] > 22:
        return "VENTA"
    return None

lista_estrategias = [estrategia_1, estrategia_2, estrategia_3, estrategia_4,
                    estrategia_5, estrategia_6, estrategia_7, estrategia_8]

# ==============================================
# 🛡️ FILTRO ANTI‑TRAMPA
# ==============================================
def filtro_antitrampa(df, tipo):
    u = df.iloc[-1]
    if tipo == "COMPRA" and u["rsi"] > 78:
        return False
    if tipo == "VENTA" and u["rsi"] < 22:
        return False
    return True

# ==============================================
# ⏱️ CALCULAR SEGUNDOS FALTANTES PARA LA VELA M15
# ==============================================
def segundos_faltantes_vela_m15():
    ahora = datetime.now()
    minuto = ahora.minute
    segundo = ahora.second
    resto = minuto % 15
    segundos_hasta_cierre = ((14 - resto) * 60) + (60 - segundo)
    return segundos_hasta_cierre

# ==============================================
# 🤖 COMANDOS DE TELEGRAM
# ==============================================
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("🤖 BOT M15 ACTIVO\nUsa /senal para buscar la mejor señal")

async def senal(update: Update, context: ContextTypes.DEFAULT_TYPE):
    mensaje = await update.message.reply_text("🔍 EMPECÉ A ANALIZAR TODOS LOS PARES\n⏳ Esperando a que falten 20 segundos para que cierre la vela M15...")

    maximo_tiempo_espera = 120
    tiempo_transcurrido = 0
    while True:
        seg_faltantes = segundos_faltantes_vela_m15()
        if seg_faltantes <= 20:
            hora_entrada = datetime.now()
            hora_vencimiento = hora_entrada + timedelta(minutes=15)
            break
        if tiempo_transcurrido >= maximo_tiempo_espera:
            hora_entrada = datetime.now()
            hora_vencimiento = hora_entrada + timedelta(minutes=15)
            break
        await asyncio.sleep(1)
        tiempo_transcurrido += 1

    mejor_simbolo = "EUR/USD"
    mejor_puntaje = 0
    mejor_tipo = "🟢 CALL"
    coincidencias_estrategias = 0
    marcos = ["15min", "30min", "1h"]

    for simbolo in simbolos_todos:
        df_m15 = obtener_velas(simbolo, "15min")
        if df_m15 is None:
            continue
        df_m15 = calcular_indicadores(df_m15)
        u = df_m15.iloc[-1]

        conteo_coincidencias = 0
        resultado_candidato = None
        for est in lista_estrategias:
            res = est(df_m15)
            if res is not None:
                conteo_coincidencias += 1
                resultado_candidato = res

        if resultado_candidato is None:
            continue
        if not filtro_antitrampa(df_m15, resultado_candidato):
            continue

        puntaje = 0
        if resultado_candidato == "COMPRA" and u["ema9"] > u["ema21"] and u["ema21"] > u["ema50"]:
            puntaje += 15
        if resultado_candidato == "VENTA" and u["ema9"] < u["ema21"] and u["ema21"] < u["ema50"]:
            puntaje += 15

        max_20 = df_m15["high"].iloc[-20:-1].max()
        min_20 = df_m15["low"].iloc[-20:-1].min()
        if resultado_candidato == "COMPRA" and u["close"] > max_20:
            puntaje += 15
        if resultado_candidato == "VENTA" and u["close"] < min_20:
            puntaje += 15

        u1 = df_m15.iloc[-2]
        if resultado_candidato == "COMPRA" and u["close"] > u1["close"] and u["low"] < u1["low"]:
            puntaje += 15
        if resultado_candidato == "VENTA" and u["close"] < u1["close"] and u["high"] > u1["high"]:
            puntaje += 15

        if resultado_candidato == "COMPRA" and u["close"] > u["open"]:
            puntaje += 15
        if resultado_candidato == "VENTA" and u["close"] < u["open"]:
            puntaje += 15

        if resultado_candidato == "COMPRA" and u["macd"] > u["macd_signal"] and u["rsi"] > 50:
            puntaje += 10
        if resultado_candidato == "VENTA" and u["macd"] < u["macd_signal"] and u["rsi"] < 50:
            puntaje += 10

        if u["adx"] > 25:
            puntaje += 10

        for marco in marcos:
            df = obtener_velas(simbolo, marco)
            if df is None:
                continue
            df = calcular_indicadores(df)
            v = df.iloc[-1]
            if resultado_candidato == "COMPRA" and v["ema9"] > v["ema21"]:
                puntaje += 3
            if resultado_candidato == "VENTA" and v["ema9"] < v["ema21"]:
                puntaje += 3

        if u["atr"] > 0.0005:
            puntaje += 5

        cuerpo = abs(u["close"] - u["open"])
        mecha_sup = u["high"] - max(u["open"], u["close"])
        mecha_inf = min(u["open"], u["close"]) - u["low"]
        if cuerpo > mecha_sup and cuerpo > mecha_inf:
            puntaje += 5

        if puntaje > mejor_puntaje:
            mejor_puntaje = puntaje
            mejor_simbolo = simbolo
            mejor_tipo = "🟢 CALL" if resultado_candidato == "COMPRA" else "🔴 PUT"
            coincidencias_estrategias = conteo_coincidencias

    if mejor_puntaje >= 90:
        nivel = "🔴 CONFLUENCIA MÁXIMA ✅ SÍ ENTRA"
    elif mejor_puntaje >= 80:
        nivel = "🟠 ALTA CONFLUENCIA ✅ SEÑAL CANDIDATA"
    elif mejor_puntaje >= 70:
        nivel = "🟡 CONFLUENCIA MEDIA ⚠️ REVISA EL GRÁFICO"
    else:
        nivel = "🔵 CONFLUENCIA BAJA ❌ MEJOR ESPERAR"

    texto_final = f"""🔥 ANÁLISIS COMPLETADO

📊 PAR: {mejor_simbolo}
{mejor_tipo}
⏱️ CADUCIDAD: M15
📈 PUNTUACIÓN: {mejor_puntaje}/100
{nivel}

🕒 HORA DE ENTRADA: {hora_entrada.strftime("%H:%M")}
🕕 HORA DE VENCIMIENTO: {hora_vencimiento.strftime("%H:%M")}

✅ ESTRATEGIAS COINCIDENTES: {coincidencias_estrategias}/8
✅ FILTRO ANTI‑TRAMPA ACTIVADO
✅ SERVIDOR PING ACTIVO
✅ ANALIZÓ: TODOS LOS PARES + 8 Estrategias + Tendencia + Estructura + Liquidez + Multi Temporalidad

⏭️ ABRE AHORA MISMO
"""
    await mensaje.edit_text(texto_final)

# ==============================================
# 🚀 EJECUTAR EL BOT
# ==============================================
def main():
    app = ApplicationBuilder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("senal", senal))
    app.run_polling()

if __name__ == "__main__":
    main()
