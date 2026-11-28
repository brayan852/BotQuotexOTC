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

# Función para traer las velas reales
def obtener_velas(simbolo, intervalo="1min"):
    try:
        df = td.time_series(
            symbol=simbolo,
            interval=intervalo,
            outputsize=30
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
# LAS 30 ESTRATEGIAS
# ------------------------------

def estrategia_1(df):
    ult = df.iloc[-1]
    if ult["sma20"] > ult["sma50"] and ult["rsi"] < 30:
        return "🟢 COMPRA - Estrategia 1"
    if ult["sma20"] < ult["sma50"] and ult["rsi"] > 70:
        return "🔴 VENTA - Estrategia 1"
    return None

def estrategia_2(df):
    ult = df.iloc[-1]
    if ult["macd"] > ult["macd_signal"] and ult["adx"] > 25:
        return "🟢 COMPRA - Estrategia 2"
    if ult["macd"] < ult["macd_signal"] and ult["adx"] > 25:
        return "🔴 VENTA - Estrategia 2"
    return None

def estrategia_3(df):
    ult = df.iloc[-1]
    if ult["close"] <= ult["bb_lower"]:
        return "🟢 COMPRA - Estrategia 3"
    if ult["close"] >= ult["bb_upper"]:
        return "🔴 VENTA - Estrategia 3"
    return None

def estrategia_4(df):
    ult = df.iloc[-1]
    if ult["ema12"] > ult["ema26"] and ult["rsi"] > 50:
        return "🟢 COMPRA - Estrategia 4"
    if ult["ema12"] < ult["ema26"] and ult["rsi"] < 50:
        return "🔴 VENTA - Estrategia 4"
    return None

def estrategia_5(df):
    ult = df.iloc[-1]
    if ult["stoch_k"] < 20 and ult["stoch_d"] < 20 and ult["stoch_k"] > ult["stoch_d"]:
        return "🟢 COMPRA - Estrategia 5"
    if ult["stoch_k"] > 80 and ult["stoch_d"] > 80 and ult["stoch_k"] < ult["stoch_d"]:
        return "🔴 VENTA - Estrategia 5"
    return None

def estrategia_6(df):
    ult = df.iloc[-1]
    if ult["ema8"] > ult["ema13"] and ult["ema13"] > ult["ema21"]:
        return "🟢 COMPRA - Estrategia 6"
    if ult["ema8"] < ult["ema13"] and ult["ema13"] < ult["ema21"]:
        return "🔴 VENTA - Estrategia 6"
    return None

def estrategia_7(df):
    ult = df.iloc[-1]
    if ult["rsi"] < 25 and ult["adx"] > 20:
        return "🟢 COMPRA - Estrategia 7"
    if ult["rsi"] > 75 and ult["adx"] > 20:
        return "🔴 VENTA - Estrategia 7"
    return None

def estrategia_8(df):
    ult = df.iloc[-1]
    ant = df.iloc[-2]
    if ult["macd"] > ant["macd"] and ult["macd_signal"] > ant["macd_signal"] and ult["macd"] > ult["macd_signal"]:
        return "🟢 COMPRA - Estrategia 8"
    if ult["macd"] < ant["macd"] and ult["macd_signal"] < ant["macd_signal"] and ult["macd"] < ult["macd_signal"]:
        return "🔴 VENTA - Estrategia 8"
    return None

def estrategia_9(df):
    ult = df.iloc[-1]
    if ult["close"] > ult["bb_mid"] and ult["rsi"] > 50:
        return "🟢 COMPRA - Estrategia 9"
    if ult["close"] < ult["bb_mid"] and ult["rsi"] < 50:
        return "🔴 VENTA - Estrategia 9"
    return None

def estrategia_10(df):
    ult = df.iloc[-1]
    if ult["sma20"] > ult["sma50"] and ult["macd"] > ult["macd_signal"]:
        return "🟢 COMPRA - Estrategia 10"
    if ult["sma20"] < ult["sma50"] and ult["macd"] < ult["macd_signal"]:
        return "🔴 VENTA - Estrategia 10"
    return None

def estrategia_11(df):
    ult = df.iloc[-1]
    if ult["ema12"] > ult["ema26"] and ult["stoch_k"] < 30:
        return "🟢 COMPRA - Estrategia 11"
    if ult["ema12"] < ult["ema26"] and ult["stoch_k"] > 70:
        return "🔴 VENTA - Estrategia 11"
    return None

def estrategia_12(df):
    ult = df.iloc[-1]
    if ult["adx"] > 30 and ult["ema8"] > ult["ema21"]:
        return "🟢 COMPRA - Estrategia 12"
    if ult["adx"] > 30 and ult["ema8"] < ult["ema21"]:
        return "🔴 VENTA - Estrategia 12"
    return None

def estrategia_13(df):
    ult = df.iloc[-1]
    if ult["close"] > ult["sma50"] and ult["rsi"] < 40:
        return "🟢 COMPRA - Estrategia 13"
    if ult["close"] < ult["sma50"] and ult["rsi"] > 60:
        return "🔴 VENTA - Estrategia 13"
    return None

def estrategia_14(df):
    ult = df.iloc[-1]
    if ult["macd"] > ult["macd_signal"] and ult["stoch_k"] < 40:
        return "🟢 COMPRA - Estrategia 14"
    if ult["macd"] < ult["macd_signal"] and ult["stoch_k"] > 60:
        return "🔴 VENTA - Estrategia 14"
    return None

def estrategia_15(df):
    ult = df.iloc[-1]
    if ult["close"] > ult["ema26"] and ult["bb_lower"] < ult["sma20"]:
        return "🟢 COMPRA - Estrategia 15"
    if ult["close"] < ult["ema26"] and ult["bb_upper"] > ult["sma20"]:
        return "🔴 VENTA - Estrategia 15"
    return None

def estrategia_16(df):
    ult = df.iloc[-1]
    if ult["rsi"] > 50 and ult["macd"] > ult["macd_signal"] and ult["adx"] > 20:
        return "🟢 COMPRA - Estrategia 16"
    if ult["rsi"] < 50 and ult["macd"] < ult["macd_signal"] and ult["adx"] > 20:
        return "🔴 VENTA - Estrategia 16"
    return None

def estrategia_17(df):
    ult = df.iloc[-1]
    if ult["stoch_k"] > ult["stoch_d"] and ult["ema12"] > ult["ema26"]:
        return "🟢 COMPRA - Estrategia 17"
    if ult["stoch_k"] < ult["stoch_d"] and ult["ema12"] < ult["ema26"]:
        return "🔴 VENTA - Estrategia 17"
    return None

def estrategia_18(df):
    ult = df.iloc[-1]
    if ult["close"] > ult["bb_mid"] and ult["macd"] > ult["macd_signal"]:
        return "🟢 COMPRA - Estrategia 18"
    if ult["close"] < ult["bb_mid"] and ult["macd"] < ult["macd_signal"]:
        return "🔴 VENTA - Estrategia 18"
    return None

def estrategia_19(df):
    ult = df.iloc[-1]
    if ult["sma20"] > ult["sma50"] and ult["stoch_k"] < 35:
        return "🟢 COMPRA - Estrategia 19"
    if ult["sma20"] < ult["sma50"] and ult["stoch_k"] > 65:
        return "🔴 VENTA - Estrategia 19"
    return None

def estrategia_20(df):
    ult = df.iloc[-1]
    if ult["ema8"] > ult["ema13"] and ult["rsi"] > 50:
        return "🟢 COMPRA - Estrategia 20"
    if ult["ema8"] < ult["ema13"] and ult["rsi"] < 50:
        return "🔴 VENTA - Estrategia 20"
    return None

def estrategia_21(df):
    ult = df.iloc[-1]
    if ult["adx"] > 25 and ult["close"] > ult["sma20"]:
        return "🟢 COMPRA - Estrategia 21"
    if ult["adx"] > 25 and ult["close"] < ult["sma20"]:
        return "🔴 VENTA - Estrategia 21"
    return None

def estrategia_22(df):
    ult = df.iloc[-1]
    if ult["rsi"] < 30 and ult["macd"] > ult["macd_signal"]:
        return "🟢 COMPRA - Estrategia 22"
    if ult["rsi"] > 70 and ult["macd"] < ult["macd_signal"]:
        return "🔴 VENTA - Estrategia 22"
    return None

def estrategia_23(df):
    ult = df.iloc[-1]
    if ult["close"] <= ult["bb_lower"] and ult["stoch_k"] < 25:
        return "🟢 COMPRA - Estrategia 23"
    if ult["close"] >= ult["bb_upper"] and ult["stoch_k"] > 75:
        return "🔴 VENTA - Estrategia 23"
    return None

def estrategia_24(df):
    ult = df.iloc[-1]
    if ult["ema12"] > ult["ema26"] and ult["adx"] > 20:
        return "🟢 COMPRA - Estrategia 24"
    if ult["ema12"] < ult["ema26"] and ult["adx"] > 20:
        return "🔴 VENTA - Estrategia 24"
    return None

def estrategia_25(df):
    ult = df.iloc[-1]
    if ult["sma20"] > ult["sma50"] and ult["close"] > ult["ema12"]:
        return "🟢 COMPRA - Estrategia 25"
    if ult["sma20"] < ult["sma50"] and ult["close"] < ult["ema12"]:
        return "🔴 VENTA - Estrategia 25"
    return None

def estrategia_26(df):
    ult = df.iloc[-1]
    if ult["macd"] > ult["macd_signal"] and ult["rsi"] > 50 and ult["adx"] > 20:
        return "🟢 COMPRA - Estrategia 26"
    if ult["macd"] < ult["macd_signal"] and ult["rsi"] < 50 and ult["adx"] > 20:
        return "🔴 VENTA - Estrategia 26"
    return None

def estrategia_27(df):
    ult = df.iloc[-1]
    if ult["stoch_k"] < 30 and ult["rsi"] < 40 and ult["ema8"] > ult["ema21"]:
        return "🟢 COMPRA - Estrategia 27"
    if ult["stoch_k"] > 70 and ult["rsi"] > 60 and ult["ema8"] < ult["ema21"]:
        return "🔴 VENTA - Estrategia 27"
    return None

def estrategia_28(df):
    ult = df.iloc[-1]
    if ult["close"] > ult["bb_mid"] and ult["sma20"] > ult["sma50"]:
        return "🟢 COMPRA - Estrategia 28"
    if ult["close"] < ult["bb_mid"] and ult["sma20"] < ult["sma50"]:
        return "🔴 VENTA - Estrategia 28"
    return None

def estrategia_29(df):
    ult = df.iloc[-1]
    if ult["ema8"] > ult["ema13"] and ult["macd"] > ult["macd_signal"]:
        return "🟢 COMPRA - Estrategia 29"
    if ult["ema8"] < ult["ema13"] and ult["macd"] < ult["macd_signal"]:
        return "🔴 VENTA - Estrategia 29"
    return None

def estrategia_30(df):
    ult = df.iloc[-1]
    if ult["rsi"] > 50 and ult["stoch_k"] > ult["stoch_d"] and ult["ema12"] > ult["ema26"]:
        return "🟢 COMPRA - Estrategia 30"
    if ult["rsi"] < 50 and ult["stoch_k"] < ult["stoch_d"] and ult["ema12"] < ult["ema26"]:
        return "🔴 VENTA - Estrategia 30"
    return None

# Comandos del bot
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != USER_ID:
        return
    texto = """🤖 BOT QUOTEX OTC

Comandos disponibles:
/senal - Busca señales en tiempo real con las 30 estrategias
/ayuda - Muestra este menú
"""
    await context.bot.send_message(chat_id=update.effective_chat.id, text=texto)

async def senal(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != USER_ID:
        return

    await context.bot.send_message(chat_id=update.effective_chat.id, text="🔍 Escaneando gráficos OTC con las 30 estrategias...")

    simbolos = ["EUR/USD", "GBP/USD", "USD/JPY", "AUD/USD", "USD/CAD"]
    resultado_final = "✅ Escaneo terminado\n\n"

    for simbolo in simbolos:
        df = obtener_velas(simbolo, "1min")
        if df is None:
            resultado_final += f"⚠️ {simbolo}: No se pudo traer datos\n"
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

        señales = []
        if s1: señales.append(s1)
        if s2: señales.append(s2)
        if s3: señales.append(s3)
        if s4: señales.append(s4)
        if s5: señales.append(s5)
        if s6: señales.append(s6)
        if s7: señales.append(s7)
        if s8: señales.append(s8)
        if s9: señales.append(s9)
        if s10: señales.append(s10)
        if s11: señales.append(s11)
        if s12: señales.append(s12)
        if s13: señales.append(s13)
        if s14: señales.append(s14)
        if s15: señales.append(s15)
        if s16: señales.append(s16)
        if s17: señales.append(s17)
        if s18: señales.append(s18)
        if s19: señales.append(s19)
        if s20: señales.append(s20)
        if s21: señales.append(s21)
        if s22: señales.append(s22)
        if s23: señales.append(s23)
        if s24: señales.append(s24)
        if s25: señales.append(s25)
        if s26: señales.append(s26)
        if s27: señales.append(s27)
        if s28: señales.append(s28)
        if s29: señales.append(s29)
        if s30: señales.append(s30)

        if len(señales) > 0:
            resultado_final += f"📊 {simbolo}:\n"
            for s in señales:
                resultado_final += f"{s}\n"
            resultado_final += "\n"
        else:
            resultado_final += f"⏸️ {simbolo}: Sin señal\n\n"

    await context.bot.send_message(chat_id=update.effective_chat.id, text=resultado_final)

async def ayuda(update: Update, context: ContextTypes.DEFAULT_TYPE):
    texto = """📖 AYUDA

/senal → Escanea todos los pares OTC con las 30 estrategias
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
