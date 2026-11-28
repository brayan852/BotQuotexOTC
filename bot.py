import os
import threading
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

# Lista COMPLETA de activos
simbolos_todos = [
    "EUR/USD", "GBP/USD", "USD/JPY", "AUD/USD", "USD/CAD",
    "NZD/USD", "EUR/GBP", "EUR/JPY", "GBP/JPY", "AUD/JPY",
    "AUD/CAD", "AUD/NZD", "CAD/JPY", "NZD/JPY", "EUR/AUD"
]

# Función para traer las velas M5
def obtener_velas(simbolo):
    try:
        df = td.time_series(
            symbol=simbolo,
            interval="5min",
            outputsize=50
        ).as_pandas()
        return df
    except Exception as e:
        return None

# Calcular indicadores
def calcular_indicadores(df):
    df["sma20"] = ta.trend.sma_indicator(df["close"], window=20)
    df["sma50"] = ta.trend.sma_indicator(df["close"], window=50)
    df["ema12"] = ta.trend.ema_indicator(df["close"], window=12)
    df["ema26"] = ta.trend.ema_indicator(df["close"], window=26)
    df["ema8"] = ta.trend.ema_indicator(df["close"], window=8)
    df["ema13"] = ta.trend.ema_indicator(df["close"], window=13)
    df["ema21"] = ta.trend.ema_indicator(df["close"], window=21)

    macd = ta.trend.MACD(df["close"])
    df["macd"] = macd.macd()
    df["macd_signal"] = macd.macd_signal()

    df["rsi"] = ta.momentum.rsi(df["close"], window=14)
    df["adx"] = ta.trend.adx(df["high"], df["low"], df["close"])

    bollinger = ta.volatility.BollingerBands(df["close"])
    df["bb_mid"] = bollinger.bollinger_mavg()
    df["bb_upper"] = bollinger.bollinger_hband()
    df["bb_lower"] = bollinger.bollinger_lband()

    df["stoch_k"] = ta.momentum.stoch(df["high"], df["low"], df["close"], window=14, smooth_window=3)
    df["stoch_d"] = ta.momentum.stoch_signal(df["high"], df["low"], df["close"], window=14, smooth_window=3)

    df["atr"] = ta.volatility.average_true_range(df["high"], df["low"], df["close"])
    return df

# ------------------------------
# 30 ESTRATEGIAS
# ------------------------------

def estrategia_1(df):
    ult = df.iloc[-1]
    if ult["sma20"] > ult["sma50"] and ult["rsi"] < 30:
        return "COMPRA"
    if ult["sma20"] < ult["sma50"] and ult["rsi"] > 70:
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
    if ult["close"] <= ult["bb_lower"]:
        return "COMPRA"
    if ult["close"] >= ult["bb_upper"]:
        return "VENTA"
    return None

def estrategia_4(df):
    ult = df.iloc[-1]
    if ult["ema12"] > ult["ema26"] and ult["rsi"] > 50:
        return "COMPRA"
    if ult["ema12"] < ult["ema26"] and ult["rsi"] < 50:
        return "VENTA"
    return None

def estrategia_5(df):
    ult = df.iloc[-1]
    if ult["stoch_k"] < 20 and ult["stoch_d"] < 20 and ult["stoch_k"] > ult["stoch_d"]:
        return "COMPRA"
    if ult["stoch_k"] > 80 and ult["stoch_d"] > 80 and ult["stoch_k"] < ult["stoch_d"]:
        return "VENTA"
    return None

def estrategia_6(df):
    ult = df.iloc[-1]
    if ult["ema8"] > ult["ema13"] and ult["ema13"] > ult["ema21"]:
        return "COMPRA"
    if ult["ema8"] < ult["ema13"] and ult["ema13"] < ult["ema21"]:
        return "VENTA"
    return None

def estrategia_7(df):
    ult = df.iloc[-1]
    if ult["rsi"] < 25 and ult["adx"] > 20:
        return "COMPRA"
    if ult["rsi"] > 75 and ult["adx"] > 20:
        return "VENTA"
    return None

def estrategia_8(df):
    ult = df.iloc[-1]
    ant = df.iloc[-2]
    if ult["macd"] > ant["macd"] and ult["macd_signal"] > ant["macd_signal"] and ult["macd"] > ult["macd_signal"]:
        return "COMPRA"
    if ult["macd"] < ant["macd"] and ult["macd_signal"] < ant["macd_signal"] and ult["macd"] < ult["macd_signal"]:
        return "VENTA"
    return None

def estrategia_9(df):
    ult = df.iloc[-1]
    if ult["close"] > ult["bb_mid"] and ult["rsi"] > 50:
        return "COMPRA"
    if ult["close"] < ult["bb_mid"] and ult["rsi"] < 50:
        return "VENTA"
    return None

def estrategia_10(df):
    ult = df.iloc[-1]
    if ult["sma20"] > ult["sma50"] and ult["macd"] > ult["macd_signal"]:
        return "COMPRA"
    if ult["sma20"] < ult["sma50"] and ult["macd"] < ult["macd_signal"]:
        return "VENTA"
    return None

def estrategia_11(df):
    ult = df.iloc[-1]
    if ult["ema12"] > ult["ema26"] and ult["stoch_k"] < 30:
        return "COMPRA"
    if ult["ema12"] < ult["ema26"] and ult["stoch_k"] > 70:
        return "VENTA"
    return None

def estrategia_12(df):
    ult = df.iloc[-1]
    if ult["adx"] > 30 and ult["ema8"] > ult["ema21"]:
        return "COMPRA"
    if ult["adx"] > 30 and ult["ema8"] < ult["ema21"]:
        return "VENTA"
    return None

def estrategia_13(df):
    ult = df.iloc[-1]
    if ult["close"] > ult["sma50"] and ult["rsi"] < 40:
        return "COMPRA"
    if ult["close"] < ult["sma50"] and ult["rsi"] > 60:
        return "VENTA"
    return None

def estrategia_14(df):
    ult = df.iloc[-1]
    if ult["macd"] > ult["macd_signal"] and ult["stoch_k"] < 40:
        return "COMPRA"
    if ult["macd"] < ult["macd_signal"] and ult["stoch_k"] > 60:
        return "VENTA"
    return None

def estrategia_15(df):
    ult = df.iloc[-1]
    if ult["close"] > ult["ema26"] and ult["bb_lower"] < ult["sma20"]:
        return "COMPRA"
    if ult["close"] < ult["ema26"] and ult["bb_upper"] > ult["sma20"]:
        return "VENTA"
    return None

def estrategia_16(df):
    ult = df.iloc[-1]
    if ult["rsi"] > 50 and ult["macd"] > ult["macd_signal"] and ult["adx"] > 20:
        return "COMPRA"
    if ult["rsi"] < 50 and ult["macd"] < ult["macd_signal"] and ult["adx"] > 20:
        return "VENTA"
    return None

def estrategia_17(df):
    ult = df.iloc[-1]
    if ult["stoch_k"] > ult["stoch_d"] and ult["ema12"] > ult["ema26"]:
        return "COMPRA"
    if ult["stoch_k"] < ult["stoch_d"] and ult["ema12"] < ult["ema26"]:
        return "VENTA"
    return None

def estrategia_18(df):
    ult = df.iloc[-1]
    if ult["close"] > ult["bb_mid"] and ult["macd"] > ult["macd_signal"]:
        return "COMPRA"
    if ult["close"] < ult["bb_mid"] and ult["macd"] < ult["macd_signal"]:
        return "VENTA"
    return None

def estrategia_19(df):
    ult = df.iloc[-1]
    if ult["sma20"] > ult["sma50"] and ult["stoch_k"] < 35:
        return "COMPRA"
    if ult["sma20"] < ult["sma50"] and ult["stoch_k"] > 65:
        return "VENTA"
    return None

def estrategia_20(df):
    ult = df.iloc[-1]
    if ult["ema8"] > ult["ema13"] and ult["rsi"] > 50:
        return "COMPRA"
    if ult["ema8"] < ult["ema13"] and ult["rsi"] < 50:
        return "VENTA"
    return None

def estrategia_21(df):
    ult = df.iloc[-1]
    if ult["adx"] > 25 and ult["close"] > ult["sma20"]:
        return "COMPRA"
    if ult["adx"] > 25 and ult["close"] < ult["sma20"]:
        return "VENTA"
    return None

def estrategia_22(df):
    ult = df.iloc[-1]
    if ult["rsi"] < 30 and ult["macd"] > ult["macd_signal"]:
        return "COMPRA"
    if ult["rsi"] > 70 and ult["macd"] < ult["macd_signal"]:
        return "VENTA"
    return None

def estrategia_23(df):
    ult = df.iloc[-1]
    if ult["close"] <= ult["bb_lower"] and ult["stoch_k"] < 25:
        return "COMPRA"
    if ult["close"] >= ult["bb_upper"] and ult["stoch_k"] > 75:
        return "VENTA"
    return None

def estrategia_24(df):
    ult = df.iloc[-1]
    if ult["ema12"] > ult["ema26"] and ult["adx"] > 20:
        return "COMPRA"
    if ult["ema12"] < ult["ema26"] and ult["adx"] > 20:
        return "VENTA"
    return None

def estrategia_25(df):
    ult = df.iloc[-1]
    if ult["sma20"] > ult["sma50"] and ult["close"] > ult["ema12"]:
        return "COMPRA"
    if ult["sma20"] < ult["sma50"] and ult["close"] < ult["ema12"]:
        return "VENTA"
    return None

def estrategia_26(df):
    ult = df.iloc[-1]
    if ult["macd"] > ult["macd_signal"] and ult["rsi"] > 50 and ult["adx"] > 20:
        return "COMPRA"
    if ult["macd"] < ult["macd_signal"] and ult["rsi"] < 50 and ult["adx"] > 20:
        return "VENTA"
    return None

def estrategia_27(df):
    ult = df.iloc[-1]
    if ult["stoch_k"] < 30 and ult["rsi"] < 40 and ult["ema8"] > ult["ema21"]:
        return "COMPRA"
    if ult["stoch_k"] > 70 and ult["rsi"] > 60 and ult["ema8"] < ult["ema21"]:
        return "VENTA"
    return None

def estrategia_28(df):
    ult = df.iloc[-1]
    if ult["close"] > ult["bb_mid"] and ult["sma20"] > ult["sma50"]:
        return "COMPRA"
    if ult["close"] < ult["bb_mid"] and ult["sma20"] < ult["sma50"]:
        return "VENTA"
    return None

def estrategia_29(df):
    ult = df.iloc[-1]
    if ult["ema8"] > ult["ema13"] and ult["macd"] > ult["macd_signal"]:
        return "COMPRA"
    if ult["ema8"] < ult["ema13"] and ult["macd"] < ult["macd_signal"]:
        return "VENTA"
    return None

def estrategia_30(df):
    ult = df.iloc[-1]
    if ult["rsi"] > 50 and ult["stoch_k"] > ult["stoch_d"] and ult["ema12"] > ult["ema26"]:
        return "COMPRA"
    if ult["rsi"] < 50 and ult["stoch_k"] < ult["stoch_d"] and ult["ema12"] < ult["ema26"]:
        return "VENTA"
    return None

# Comandos del bot
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != USER_ID:
        return
    texto = """🤖 BOT QUOTEX OTC

Comandos disponibles:
/senal - Busca la mejor señal en gráfico M5
/ayuda - Muestra este menú
"""
    await context.bot.send_message(chat_id=update.effective_chat.id, text=texto)

async def senal(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != USER_ID:
        return

    await context.bot.send_message(chat_id=update.effective_chat.id, text="🔍 Escaneando todos los pares... Gráfico M5...")

    mejor_simbolo = ""
    mejor_voto = 0
    mejor_tipo = ""

    for simbolo in simbolos_todos:
        df = obtener_velas(simbolo)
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
        s9 = estrategia_9(df)
        s10 = estrategia_10(df)
        s11 = estrategia_11(df)
        s12 = estrategia_12(df)
        s13 = estrategia_13(df)
        s14 = estrategia_14(df)
        s15 = estrategia_15(df)
        s16 = estrategia_16(df)
        s17 = estrategia_17(df)
        s18 = estrategia_18(df)
        s19 = estrategia_19(df)
        s20 = estrategia_20(df)
        s21 = estrategia_21(df)
        s22 = estrategia_22(df)
        s23 = estrategia_23(df)
        s24 = estrategia_24(df)
        s25 = estrategia_25(df)
        s26 = estrategia_26(df)
        s27 = estrategia_27(df)
        s28 = estrategia_28(df)
        s29 = estrategia_29(df)
        s30 = estrategia_30(df)

        todas = [s1,s2,s3,s4,s5,s6,s7,s8,s9,s10,s11,s12,s13,s14,s15,s16,s17,s18,s19,s20,s21,s22,s23,s24,s25,s26,s27,s28,s29,s30]

        compra = 0
        venta = 0

        for res in todas:
            if res == "COMPRA":
                compra += 1
            if res == "VENTA":
                venta += 1

        if compra > venta and compra > mejor_voto:
            mejor_voto = compra
            mejor_simbolo = simbolo
            mejor_tipo = "🟢 CALL"

        if venta > compra and venta > mejor_voto:
            mejor_voto = venta
            mejor_simbolo = simbolo
            mejor_tipo = "🔴 PUT"

    if mejor_simbolo != "" and mejor_voto >= 12:
        porcentaje = int((mejor_voto / 30) * 100)
        mensaje = f"""🔥 SEÑAL ENCONTRADA

📊 PAR: {mejor_simbolo}
{mejor_tipo}
⏱️ CADUCIDAD: M5
📈 CONFIANZA: {porcentaje}%

⏭️ ABRE EN LA SIGUIENTE VELA
"""
    else:
        mensaje = "⏸️ No hay ninguna señal fuerte en M5 en este momento, espera un poco."

    await context.bot.send_message(chat_id=update.effective_chat.id, text=mensaje)

async def ayuda(update: Update, context: ContextTypes.DEFAULT_TYPE):
    texto = """📖 AYUDA

/senal → Busca la mejor señal en gráfico M5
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
