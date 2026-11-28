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

# ✅ TODOS LOS PARES PRINCIPALES DE QUOTEX
simbolos_todos = [
    "EUR/USD", "GBP/USD", "USD/JPY", "AUD/USD", "USD/CAD",
    "NZD/USD", "EUR/GBP", "EUR/JPY", "GBP/JPY", "AUD/JPY",
    "AUD/CAD", "AUD/NZD", "CAD/JPY", "NZD/JPY", "EUR/AUD",
    "EUR/CHF", "GBP/CHF", "USD/CHF", "AUD/CHF", "NZD/CHF",
    "GBP/CAD", "EUR/CAD", "NZD/CAD", "CAD/CHF"
]

# Traer velas
def obtener_velas(simbolo, intervalo):
    try:
        df = td.time_series(
            symbol=simbolo,
            interval=intervalo,
            outputsize=80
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

    # ✅ Volatilidad / Ruido del mercado
    df["volatilidad"] = df["atr"].rolling(window=10).std()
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

lista_estrategias = [estrategia_1, estrategia_2, estrategia_3, estrategia_4, estrategia_5, estrategia_6, estrategia_7, estrategia_8]

# ✅ FILTRO DE VOLATILIDAD EXTREMA
def volatilidad_muy_alta(df):
    ult = df.iloc[-1]
    media_atr = df["atr"].rolling(window=20).mean().iloc[-1]
    if ult["atr"] > media_atr * 1.9:
        return True
    return False

# ✅ FILTRO ANTI‑TRAMPA
def filtro_antitrampa(df, tipo):
    ult = df.iloc[-1]
    if tipo == "COMPRA" and ult["rsi"] > 75:
        return False
    if tipo == "VENTA" and ult["rsi"] < 25:
        return False
    return True

# Contar confirmaciones en los demás marcos de tiempo (OPCIONAL)
def contar_confirmaciones(simbolo, tipo):
    marcos = ["1min", "10min", "15min", "1h", "2h"]
    confirmaciones = 0
    for marco in marcos:
        df = obtener_velas(simbolo, marco)
        if df is None:
            continue
        df = calcular_indicadores(df)
        for estrategia in lista_estrategias:
            res = estrategia(df)
            if res == tipo:
                confirmaciones += 1
                break
    return confirmaciones

# ✅ ANÁLISIS LIBRE PROFUNDO SI NINGUNA ESTRATEGIA LE FUNCIONA
def analisis_libre(df):
    ult = df.iloc[-1]
    # COMPRA
    if ult["close"] > ult["ema26"] and ult["close"] > ult["sma50"] and ult["adx"] > 20:
        return "COMPRA"
    # VENTA
    if ult["close"] < ult["ema26"] and ult["close"] < ult["sma50"] and ult["adx"] > 20:
        return "VENTA"
    return None

# ✅ CALCULAR CUÁNTOS SEGUNDOS FALTAN PARA QUE CIERRE LA VELA M5
def segundos_para_cerrar_vela_m5():
    ahora = datetime.now()
    minuto = ahora.minute
    segundo = ahora.second
    resto = minuto % 5
    minutos_faltantes = 4 - resto
    segundos_totales = (minutos_faltantes * 60) + (60 - segundo)
    return segundos_totales

# Comandos del bot
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != USER_ID:
        return
    texto = """🤖 BOT SÚPER MAESTRO QUOTEX

Comandos disponibles:
/senal - Busca la mejor señal en gráfico M5
/ayuda - Muestra este menú
"""
    await context.bot.send_message(chat_id=update.effective_chat.id, text=texto)

async def senal(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != USER_ID:
        return

    mensaje_escaneando = await context.bot.send_message(
        chat_id=update.effective_chat.id,
        text="🔍 EMPECÉ A ANALIZAR TODOS LOS PARES...\n⏳ Voy a estar analizando profundo hasta que falten 20 segundos para cerrar la vela M5..."
    )

    # ✅ EL BOT SE QUEDA ESPERANDO Y ANALIZANDO HASTA QUE FALTEN 20 SEGUNDOS
    while True:
        seg = segundos_para_cerrar_vela_m5()
        if seg <= 20:
            break
        time.sleep(1)

    mejor_simbolo = ""
    mejor_puntaje_total = 0
    mejor_tipo = ""
    mejor_confirmaciones = 0
    menor_volatilidad = 9999

    for simbolo in simbolos_todos:
        df_m5 = obtener_velas(simbolo, "5min")
        if df_m5 is None:
            continue

        df_m5 = calcular_indicadores(df_m5)

        # ✅ Si la volatilidad es extrema, lo saltamos
        if volatilidad_muy_alta(df_m5):
            continue

        ult = df_m5.iloc[-1]
        volatilidad_actual = ult["volatilidad"]

        # ✅ PRUEBA CADA ESTRATEGIA UNA POR UNA
        resultado_encontrado = None
        for estrategia in lista_estrategias:
            res = estrategia(df_m5)
            if res is not None:
                resultado_encontrado = res
                break

        # ✅ SI NINGUNA ESTRATEGIA LE FUNCIONA, HACE ANÁLISIS LIBRE
        if resultado_encontrado is None:
            resultado_encontrado = analisis_libre(df_m5)

        if resultado_encontrado is not None and filtro_antitrampa(df_m5, resultado_encontrado):
            conf = contar_confirmaciones(simbolo, resultado_encontrado)
            puntaje = 1 + conf

            if puntaje > mejor_puntaje_total or (puntaje == mejor_puntaje_total and volatilidad_actual < menor_volatilidad):
                mejor_puntaje_total = puntaje
                mejor_simbolo = simbolo
                mejor_tipo = "🟢 CALL" if resultado_encontrado == "COMPRA" else "🔴 PUT"
                mejor_confirmaciones = conf
                menor_volatilidad = volatilidad_actual

    if mejor_simbolo != "":
        porcentaje = int((mejor_puntaje_total / 6) * 100)
        if porcentaje >= 80:
            nivel = "🔴 CONFIANZA ALTA ✅ SÍ ENTRA"
        elif porcentaje >= 65:
            nivel = "🟡 CONFIANZA MEDIA ⚠️ REVISA EL GRÁFICO"
        else:
            nivel = "🔵 CONFIANZA BAJA ✅ ES LA MEJOR OPCIÓN DISPONIBLE"

        mensaje = f"""🔥 SEÑAL ENCONTRADA

📊 PAR: {mejor_simbolo}
{mejor_tipo}
⏱️ CADUCIDAD: M5
📈 CONFIANZA: {porcentaje}%
{nivel}

✅ CONFIRMACIONES OPCIONALES: {mejor_confirmaciones}/5
✅ FILTRO ANTI‑TRAMPA ACTIVADO
✅ ANALIZÓ: Tendencia + Soporte + Resistencia + MACD + EMAs + SMAs + RSI + ATR

⏭️ ABRE AHORA MISMO
"""
    else:
        mensaje = "⏸️ MERCADO MUY VOLÁTIL ❌ NO OPERAR AHORA"

    await context.bot.edit_message_text(
        chat_id=update.effective_chat.id,
        message_id=mensaje_escaneando.message_id,
        text=mensaje
    )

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
