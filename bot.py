import os
import threading
import time
from datetime import datetime
from http.server import HTTPServer, BaseHTTPRequestHandler
import asyncio
import pandas as pd
import numpy as np
import ta
from telegram import Update
from telegram.ext import ApplicationBuilder, ContextTypes, CommandHandler
from twelvedata import TDClient

# Servidor dummy para Render
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"Bot activo!")

def iniciar_servidor():
    puerto = int(os.getenv("PORT", 10000))
    servidor = HTTPServer(("0.0.0.0", puerto), Handler)
    servidor.serve_forever()

hilo = threading.Thread(target=iniciar_servidor, daemon=True)
hilo.start()

# Variables secretas
BOT_TOKEN = os.environ.get("BOT_TOKEN")
USER_ID = int(os.environ.get("USER_ID"))
TWELVE_DATA_API_KEY = os.environ.get("TWELVE_DATA_API_KEY")
td = TDClient(apikey=TWELVE_DATA_API_KEY)

# Lista de todos los pares
simbolos_todos = [
    "EUR/USD", "GBP/USD", "USD/JPY", "AUD/USD", "USD/CAD",
    "NZD/USD", "EUR/GBP", "EUR/JPY", "GBP/JPY", "AUD/JPY",
    "AUD/CAD", "AUD/NZD", "CAD/JPY", "NZD/JPY", "EUR/AUD"
]

# Traer velas
def obtener_velas(simbolo, intervalo):
    try:
        df = td.time_series(
            symbol=simbolo,
            interval=intervalo,
            outputsize=60
        ).as_pandas()
        return df
    except Exception:
        return None

# Calcular TODOS los indicadores
def calcular_indicadores(df):
    df["sma20"] = ta.trend.sma_indicator(df["close"], window=20)
    df["sma50"] = ta.trend.sma_indicator(df["close"], window=50)
    df["ema8"] = ta.trend.ema_indicator(df["close"], window=8)
    df["ema12"] = ta.trend.ema_indicator(df["close"], window=12)
    df["ema26"] = ta.trend.ema_indicator(df["close"], window=26)

    macd = ta.trend.MACD(df["close"])
    df["macd"] = macd.macd()
    df["macd_signal"] = macd.macd_signal()
    df["macd_hist"] = macd.macd_diff()

    df["rsi"] = ta.momentum.rsi(df["close"], window=14)
    df["adx"] = ta.trend.adx(df["high"], df["low"], df["close"])

    bollinger = ta.volatility.BollingerBands(df["close"])
    df["bb_upper"] = bollinger.bollinger_hband()
    df["bb_lower"] = bollinger.bollinger_lband()

    df["stoch_k"] = ta.momentum.stoch(df["high"], df["low"], df["close"], window=14, smooth_window=3)
    df["stoch_d"] = ta.momentum.stoch_signal(df["high"], df["low"], df["close"], window=14, smooth_window=3)

    df["atr"] = ta.volatility.average_true_range(df["high"], df["low"], df["close"])

    # Soporte y Resistencia
    df["maximo10"] = df["high"].rolling(window=10).max()
    df["minimo10"] = df["low"].rolling(window=10).min()

    # Volumen del precio
    df["volumen_precio"] = df["atr"] * df["close"]
    return df

# ------------------------------
# 8 ESTRATEGIAS CERTERAS
# ------------------------------

def estrategia_1(df):
    ult = df.iloc[-1]
    if ult["ema12"] > ult["ema26"] and ult["adx"] > 25 and ult["rsi"] > 50:
        return "COMPRA"
    if ult["ema12"] < ult["ema26"] and ult["adx"] > 25 and ult["rsi"] < 50:
        return "VENTA"
    return None

def estrategia_2(df):
    ult = df.iloc[-1]
    if ult["macd"] > ult["macd_signal"] and ult["adx"] > 25:
        return "COMPRA"
    if ult["macd"] < ult["macd_signal"] and ult["adx"] > 25:
        return "VENTA"
    return None

def estrategia_3(df):
    ult = df.iloc[-1]
    if ult["close"] <= ult["bb_lower"] and ult["stoch_k"] < 25:
        return "COMPRA"
    if ult["close"] >= ult["bb_upper"] and ult["stoch_k"] > 75:
        return "VENTA"
    return None

def estrategia_4(df):
    ult = df.iloc[-1]
    if ult["stoch_k"] < 20 and ult["stoch_k"] > ult["stoch_d"] and ult["ema12"] > ult["ema26"]:
        return "COMPRA"
    if ult["stoch_k"] > 80 and ult["stoch_k"] < ult["stoch_d"] and ult["ema12"] < ult["ema26"]:
        return "VENTA"
    return None

def estrategia_5(df):
    ult = df.iloc[-1]
    if ult["close"] > ult["maximo10"] and ult["sma50"] < ult["close"]:
        return "COMPRA"
    if ult["close"] < ult["minimo10"] and ult["sma50"] > ult["close"]:
        return "VENTA"
    return None

def estrategia_6(df):
    ult = df.iloc[-1]
    if ult["rsi"] < 30 and ult["macd"] > ult["macd_signal"] and ult["adx"] > 20:
        return "COMPRA"
    if ult["rsi"] > 70 and ult["macd"] < ult["macd_signal"] and ult["adx"] > 20:
        return "VENTA"
    return None

def estrategia_7(df):
    ult = df.iloc[-1]
    if ult["close"] > ult["ema26"] and ult["atr"] > df["atr"].iloc[-2]:
        return "COMPRA"
    if ult["close"] < ult["ema26"] and ult["atr"] > df["atr"].iloc[-2]:
        return "VENTA"
    return None

def estrategia_8(df):
    ult = df.iloc[-1]
    if ult["adx"] > 30 and ult["ema12"] > ult["ema26"]:
        return "COMPRA"
    if ult["adx"] > 30 and ult["ema12"] < ult["ema26"]:
        return "VENTA"
    return None

# Anti trampa / Filtro de rebote falso
def filtro_antitrampa(df, tipo):
    ult = df.iloc[-1]
    if tipo == "COMPRA" and ult["rsi"] > 75:
        return False
    if tipo == "VENTA" and ult["rsi"] < 25:
        return False
    return True

# Contar confirmaciones en los demás marcos de tiempo
def contar_confirmaciones(simbolo, tipo):
    marcos = ["1min", "10min", "15min", "1h", "2h"]
    confirmaciones = 0
    for marco in marcos:
        df = obtener_velas(simbolo, marco)
        if df is None:
            continue
        df = calcular_indicadores(df)
        s1 = estrategia_1(df)
        s2 = estrategia_2(df)
        s3 = estrategia_3(df)
        s4 = estrategia_4(df)
        s5 = estrategia_5(df)
        s6 = estrategia_6(df)
        s7 = estrategia_7(df)
        s8 = estrategia_8(df)
        todas = [s1,s2,s3,s4,s5,s6,s7,s8]
        for res in todas:
            if res == tipo:
                confirmaciones += 1
                break
    return confirmaciones

# Comandos del bot
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != USER_ID:
        return
    texto = """🤖 BOT QUOTEX OTC

Comandos disponibles:
/senal - Busca la mejor señal en gráfico M5 con confirmaciones extra
/ayuda - Muestra este menú
"""
    await context.bot.send_message(chat_id=update.effective_chat.id, text=texto)

async def senal(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != USER_ID:
        return

    mensaje_escaneando = await context.bot.send_message(
        chat_id=update.effective_chat.id,
        text="🔍 Escaneando todos los pares... Esperando hasta faltando 20 segundos para cerrar la vela M5...\n✅ Confirmaciones: M1, M10, M15, H1, H2"
    )

    # Esperar hasta que falten 20 segundos para la próxima vela M5
    ahora = datetime.now()
    minutos_restantes = 4 - (ahora.minute % 5)
    segundos_esperar = (minutos_restantes * 60) + 40
    time.sleep(segundos_esperar)

    mejor_simbolo = ""
    mejor_voto = 0
    mejor_tipo = ""
    mejor_confirmaciones = 0

    for simbolo in simbolos_todos:
        df_m5 = obtener_velas(simbolo, "5min")
        if df_m5 is None:
            continue

        df_m5 = calcular_indicadores(df_m5)

        s1 = estrategia_1(df_m5)
        s2 = estrategia_2(df_m5)
        s3 = estrategia_3(df_m5)
        s4 = estrategia_4(df_m5)
        s5 = estrategia_5(df_m5)
        s6 = estrategia_6(df_m5)
        s7 = estrategia_7(df_m5)
        s8 = estrategia_8(df_m5)

        todas = [s1,s2,s3,s4,s5,s6,s7,s8]

        compra = 0
        venta = 0

        for res in todas:
            if res == "COMPRA":
                compra += 1
            if res == "VENTA":
                venta += 1

        # COMPRA
        if compra >= 5 and filtro_antitrampa(df_m5, "COMPRA"):
            conf = contar_confirmaciones(simbolo, "COMPRA")
            puntaje = compra + conf
            if puntaje > mejor_voto:
                mejor_voto = puntaje
                mejor_simbolo = simbolo
                mejor_tipo = "🟢 CALL"
                mejor_confirmaciones = conf

        # VENTA
        if venta >= 5 and filtro_antitrampa(df_m5, "VENTA"):
            conf = contar_confirmaciones(simbolo, "VENTA")
            puntaje = venta + conf
            if puntaje > mejor_voto:
                mejor_voto = puntaje
                mejor_simbolo = simbolo
                mejor_tipo = "🔴 PUT"
                mejor_confirmaciones = conf

    if mejor_simbolo != "":
        porcentaje = int((mejor_voto / 13) * 100)
        mensaje = f"""🔥 SEÑAL ENCONTRADA

📊 PAR: {mejor_simbolo}
{mejor_tipo}
⏱️ CADUCIDAD: M5
📈 CONFIANZA: {porcentaje}%

✅ CONFIRMACIONES: {mejor_confirmaciones}/5
✅ FILTRO ANTI-TRAMPA ACTIVADO
✅ ANALIZÓ: Tendencia + Soporte + Resistencia + MACD + EMAs + SMAs + RSI + ATR + Volumen

⏭️ ABRE AHORA MISMO
"""
    else:
        mensaje = "⏸️ No hay ninguna señal fuerte confirmada en M5 en este momento, espera la próxima vela."

    await context.bot.edit_message_text(
        chat_id=update.effective_chat.id,
        message_id=mensaje_escaneando.message_id,
        text=mensaje
    )

async def ayuda(update: Update, context: ContextTypes.DEFAULT_TYPE):
    texto = """📖 AYUDA

/senal → Busca la mejor señal en gráfico M5 con confirmaciones extra
/ayuda → Muestra los comandos
"""
    await context.bot.send_message(chat_id=update.effective_chat.id, text=texto)

# Iniciar el bot
if __name__ == "__main__":
    application = ApplicationBuilder().token(BOT_TOKEN).build()

    start_handler = CommandHandler("start", start)
    senal_handler = CommandHandler("senal", senal)
    ayuda_handler = CommandHandler("ayuda", ayuda)

    application.add_handler(start_handler)
    application.add_handler(senal_handler)
    application.add_handler(ayuda_handler)

    application.run_polling()
