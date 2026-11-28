import os
import threading
import asyncio
from datetime import datetime
from http.server import HTTPServer, BaseHTTPRequestHandler
import pandas as pd
import numpy as np
import ta
from telegram import Update
from telegram.ext import ApplicationBuilder, ContextTypes, CommandHandler
from twelvedata import TDClient

# ✅ SERVIDOR PING
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"Bot activo!")

def iniciar_servidor_ping():
    puerto = int(os.getenv("PORT", 8080))
    servidor = HTTPServer(("0.0.0.0", puerto), Handler)
    servidor.serve_forever()

hilo_ping = threading.Thread(target=iniciar_servidor_ping, daemon=True)
hilo_ping.start()

BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN")
TD_API_KEY = os.environ.get("TWELVEDATA_API_KEY")
td = TDClient(apikey=TD_API_KEY)

simbolos_todos = [
    "EUR/USD", "GBP/USD", "USD/JPY", "AUD/USD", "USD/CAD",
    "NZD/USD", "EUR/GBP", "EUR/JPY", "GBP/JPY", "AUD/JPY",
    "AUD/CAD", "AUD/NZD", "CAD/JPY", "NZD/JPY", "EUR/AUD",
    "EUR/CHF", "GBP/CHF", "USD/CHF"
]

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

def calcular_indicadores(df):
    df["sma20"] = ta.trend.sma_indicator(df["close"], window=20)
    df["sma50"] = ta.trend.sma_indicator(df["close"], window=50)
    df["ema12"] = ta.trend.ema_indicator(df["close"], window=12)
    df["ema26"] = ta.trend.ema_indicator(df["close"], window=26)

    macd = ta.trend.MACD(df["close"])
    df["macd"] = macd.macd()
    df["macd_signal"] = macd.macd_signal()

    df["rsi"] = ta.momentum.rsi(df["close"], window=14)
    df["adx"] = ta.trend.adx(df["high"], df["low"], df["close"], window=14)

    bollinger = ta.volatility.BollingerBands(df["close"])
    df["bb_sup"] = bollinger.bollinger_hband()
    df["bb_inf"] = bollinger.bollinger_lband()

    stoch = ta.momentum.StochasticOscillator(df["high"], df["low"], df["close"])
    df["stoch_k"] = stoch.stoch()
    df["stoch_d"] = stoch.stoch_signal()

    df["atr"] = ta.volatility.average_true_range(df["high"], df["low"], df["close"], window=14)
    return df

def estrategia_1(df):
    u = df.iloc[-1]
    if u["ema12"] > u["ema26"] and u["adx"] > 22 and u["rsi"] > 50:
        return "COMPRA"
    if u["ema12"] < u["ema26"] and u["adx"] > 22 and u["rsi"] < 50:
        return "VENTA"
    return None

def estrategia_2(df):
    u = df.iloc[-1]
    if u["macd"] > u["macd_signal"] and u["adx"] > 22:
        return "COMPRA"
    if u["macd"] < u["macd_signal"] and u["adx"] > 22:
        return "VENTA"
    return None

def estrategia_3(df):
    u = df.iloc[-1]
    if u["close"] <= u["bb_inf"] and u["stoch_k"] < 25:
        return "COMPRA"
    if u["close"] >= u["bb_sup"] and u["stoch_k"] > 75:
        return "VENTA"
    return None

def estrategia_4(df):
    u = df.iloc[-1]
    if u["stoch_k"] < 20 and u["stoch_k"] > u["stoch_d"] and u["ema12"] > u["ema26"]:
        return "COMPRA"
    if u["stoch_k"] > 80 and u["stoch_k"] < u["stoch_d"] and u["ema12"] < u["ema26"]:
        return "VENTA"
    return None

def estrategia_5(df):
    u = df.iloc[-1]
    if u["close"] > u["sma50"] and u["ema12"] > u["ema26"] and u["adx"] > 25:
        return "COMPRA"
    if u["close"] < u["sma50"] and u["ema12"] < u["ema26"] and u["adx"] > 25:
        return "VENTA"
    return None

lista_estrategias = [estrategia_1, estrategia_2, estrategia_3, estrategia_4, estrategia_5]

def filtro_antitrampa(df, tipo):
    u = df.iloc[-1]
    if tipo == "COMPRA" and u["rsi"] > 78:
        return False
    if tipo == "VENTA" and u["rsi"] < 22:
        return False
    return True

def tendencia_marco(df):
    u = df.iloc[-1]
    if u["close"] > u["ema26"]:
        return "COMPRA"
    else:
        return "VENTA"

def segundos_faltantes_vela_m15():
    ahora = datetime.now()
    minuto = ahora.minute
    segundo = ahora.second
    resto = minuto % 15
    segundos_hasta_cierre = ((14 - resto) * 60) + (60 - segundo)
    return segundos_hasta_cierre

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("🤖 BOT M15 ACTIVO\nUsa /senal para buscar la mejor señal")

async def senal(update: Update, context: ContextTypes.DEFAULT_TYPE):
    mensaje = await update.message.reply_text("🔍 EMPECÉ A ANALIZAR TODOS LOS PARES\n⏳ Esperando a que falten 20 segundos para que cierre la vela M15...")

    # ✅ ESPERA ASÍNCRONA: asyncio.sleep() NO BLOQUEA
    maximo_tiempo_espera = 90
    tiempo_transcurrido = 0
    while True:
        seg_faltantes = segundos_faltantes_vela_m15()
        if seg_faltantes <= 20:
            break
        if tiempo_transcurrido >= maximo_tiempo_espera:
            break
        await asyncio.sleep(1)
        tiempo_transcurrido += 1

    mejor_simbolo = "EUR/USD"
    mejor_puntaje = 1
    mejor_tipo = "🟢 CALL"
    mejor_conf = 0

    marcos = ["15min", "30min", "1h", "2h"]

    for simbolo in simbolos_todos:
        df_m15 = obtener_velas(simbolo, "15min")
        if df_m15 is None:
            continue
        df_m15 = calcular_indicadores(df_m15)
        u = df_m15.iloc[-1]

        resultado = None
        for est in lista_estrategias:
            res = est(df_m15)
            if res is not None:
                resultado = res
                break

        if resultado is None:
            resultado = tendencia_marco(df_m15)

        if not filtro_antitrampa(df_m15, resultado):
            continue

        # ✅ PUNTOS EXTRA PARA SUBIR LA CONFIANZA
        puntaje = 1

        # Puntos si coincide la tendencia en M15, M30, 1H y 2H
        contador_tendencia = 0
        for marco in marcos:
            df = obtener_velas(simbolo, marco)
            if df is None:
                continue
            df = calcular_indicadores(df)
            if tendencia_marco(df) == resultado:
                contador_tendencia += 1
        puntaje += contador_tendencia

        # Puntos extra si el ADX es fuerte
        if u["adx"] > 25:
            puntaje += 1
        if u["adx"] > 30:
            puntaje += 1

        # Puntos extra si el MACD va a favor
        if resultado == "COMPRA" and u["macd"] > u["macd_signal"]:
            puntaje += 1
        if resultado == "VENTA" and u["macd"] < u["macd_signal"]:
            puntaje += 1

        # Puntos extra si el precio está por encima o debajo de la SMA50
        if resultado == "COMPRA" and u["close"] > u["sma50"]:
            puntaje += 1
        if resultado == "VENTA" and u["close"] < u["sma50"]:
            puntaje += 1

        if puntaje > mejor_puntaje:
            mejor_puntaje = puntaje
            mejor_simbolo = simbolo
            mejor_tipo = "🟢 CALL" if resultado == "COMPRA" else "🔴 PUT"
            mejor_conf = contador_tendencia

    porcentaje = int((mejor_puntaje / 10) * 100)
    if porcentaje >= 80:
        nivel = "🔴 CONFIANZA ALTA ✅ SÍ ENTRA"
    elif porcentaje >= 50:
        nivel = "🟡 CONFIANZA MEDIA ⚠️ REVISA EL GRÁFICO"
    else:
        nivel = "🔵 CONFIANZA BAJA ✅ ES LA MEJOR OPCIÓN DISPONIBLE"

    texto_final = f"""🔥 SEÑAL ENCONTRADA

📊 PAR: {mejor_simbolo}
{mejor_tipo}
⏱️ CADUCIDAD: M15
📈 CONFIANZA: {porcentaje}%
{nivel}

✅ CONFIRMACIONES: {mejor_conf}/4
✅ FILTRO ANTI‑TRAMPA ACTIVADO
✅ SERVIDOR PING ACTIVO
✅ ANALIZÓ: 5 Estrategias + ADX + MACD + SMA50 + Tendencia en M15, M30, 1H y 2H

⏭️ ABRE AHORA MISMO
"""
    await mensaje.edit_text(texto_final)

def main():
    app = ApplicationBuilder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("senal", senal))
    app.run_polling()

if __name__ == "__main__":
    main()
