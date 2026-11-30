import os
import asyncio
from datetime import datetime
from http.server import HTTPServer, BaseHTTPRequestHandler
import threading
import pandas as pd
import numpy as np
import ta
from telegram import Update
from telegram.ext import ApplicationBuilder, ContextTypes, CommandHandler
from twelvedata import TDClient

# ==============================================
# 🔑 VARIABLES
# ==============================================
BOT_TOKEN = os.environ.get("BOT_TOKEN")
TWELVE_DATA_API_KEY = os.environ.get("TWELVE_DATA_API_KEY")
td = TDClient(apikey=TWELVE_DATA_API_KEY)

# ==============================================
# 📋 LISTA DE PARES — EUR/USD AL FINAL
# ==============================================
todos_los_pares = [
    "GBP/USD", "USD/JPY", "AUD/USD", "USD/CAD",
    "NZD/USD", "EUR/GBP", "EUR/JPY", "GBP/JPY", "AUD/JPY",
    "AUD/CAD", "AUD/NZD", "CAD/JPY", "NZD/JPY", "EUR/AUD",
    "EUR/CHF", "GBP/CHF", "USD/CHF", "EUR/USD"
]

# ==============================================
# 📁 HISTORIAL DE SEÑALES
# ==============================================
historial_señales = []

# ==============================================
# ✅ SERVIDOR PING PARA RENDER
# ==============================================
class PingHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-type", "text/plain")
        self.end_headers()
        self.wfile.write(b"Bot activo!")

def iniciar_ping():
    puerto = int(os.environ.get("PORT", 8080))
    servidor = HTTPServer(("0.0.0.0", puerto), PingHandler)
    servidor.serve_forever()

# ==============================================
# 📥 DESCARGAR VELAS
# ==============================================
def obtener_velas(simbolo, intervalo):
    try:
        df = td.time_series(
            symbol=simbolo,
            interval=intervalo,
            outputsize=100,
            timezone="America/Santo_Domingo"
        ).as_pandas()
        df = df.sort_index()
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

    macd = ta.trend.MACD(df["close"])
    df["macd"] = macd.macd()
    df["macd_signal"] = macd.signal_line()
    df["macd_hist"] = macd.macd_diff()

    df["rsi"] = ta.momentum.rsi(df["close"], window=14)
    adx = ta.trend.ADXIndicator(df["high"], df["low"], df["close"], window=14)
    df["adx"] = adx.adx()
    df["plus_di"] = adx.adx_pos()
    df["minus_di"] = adx.adx_neg()

    bollinger = ta.volatility.BollingerBands(df["close"], window=20)
    df["bb_sup"] = bollinger.bollinger_hband()
    df["bb_med"] = bollinger.bollinger_mavg()
    df["bb_inf"] = bollinger.bollinger_lband()

    stoch = ta.momentum.StochasticOscillator(df["high"], df["low"], df["close"], window=14, smooth_window=3)
    df["stoch_k"] = stoch.stoch()
    df["stoch_d"] = stoch.stoch_signal()

    df["atr"] = ta.volatility.average_true_range(df["high"], df["low"], df["close"], window=14)
    df["cci"] = ta.trend.cci(df["high"], df["low"], df["close"], window=20)
    df["williams_r"] = ta.momentum.williams_r(df["high"], df["low"], df["close"], lbp=14)

    df["sma20"] = ta.trend.sma_indicator(df["close"], window=20)
    df["sma50"] = ta.trend.sma_indicator(df["close"], window=50)
    return df

# ==============================================
# 🔎 BUSCAR ESTRATEGIA LIBRE
# ==============================================
def buscar_estrategia_libre(df):
    u = df.iloc[-1]
    u1 = df.iloc[-2]
    u2 = df.iloc[-3]

    estrategias = [
        {"nombre": "Rebote desde banda inferior de Bollinger",
         "compra": u["close"] <= u["bb_inf"] and u["rsi"] < 35,
         "venta": u["close"] >= u["bb_sup"] and u["rsi"] > 65},

        {"nombre": "Cruce de EMA9 sobre EMA21",
         "compra": u["ema9"] > u["ema21"] and u1["ema9"] < u1["ema21"],
         "venta": u["ema9"] < u["ema21"] and u1["ema9"] > u1["ema21"]},

        {"nombre": "Divergencia RSI",
         "compra": u["low"] < u2["low"] and u["rsi"] > u2["rsi"],
         "venta": u["high"] > u2["high"] and u["rsi"] < u2["rsi"]},

        {"nombre": "Stochastic sobreventa / sobrecompra",
         "compra": u["stoch_k"] < 20 and u["stoch_d"] < 20,
         "venta": u["stoch_k"] > 80 and u["stoch_d"] > 80},

        {"nombre": "CCI extremo",
         "compra": u["cci"] < -100,
         "venta": u["cci"] > 100},

        {"nombre": "Cruce de histograma MACD",
         "compra": u["macd_hist"] > 0 and u1["macd_hist"] < 0,
         "venta": u["macd_hist"] < 0 and u1["macd_hist"] > 0},

        {"nombre": "Alta volatilidad ATR",
         "compra": u["atr"] > 0.0004 and u["close"] > u["bb_med"],
         "venta": u["atr"] > 0.0004 and u["close"] < u["bb_med"]}
    ]

    mejor_nombre = "Ninguna estrategia libre activada en esta vela"
    mejor_tipo = None

    for est in estrategias:
        if est["compra"]:
            mejor_nombre = est["nombre"]
            mejor_tipo = "COMPRA"
        if est["venta"]:
            mejor_nombre = est["nombre"]
            mejor_tipo = "VENTA"
    return mejor_nombre, mejor_tipo

# ==============================================
# 🧮 EVALUAR COMPLETO + PUNTOS EXTRA ESTRATEGIA LIBRE
# ==============================================
def evaluar_completo(df):
    u = df.iloc[-1]
    u1 = df.iloc[-2]
    u2 = df.iloc[-3]
    ultimas10 = df.tail(10)
    ultimas50 = df.tail(50)

    pc = 0
    pv = 0
    confirmaciones = []
    contradicciones = []

    # 1. Máximos y mínimos relevantes
    max50 = ultimas50["high"].max()
    min50 = ultimas50["low"].min()

    # 2. Detectar tendencia
    if u["ema9"] > u["ema21"] and u["ema21"] > u["ema50"]:
        confirmaciones.append("✅ Tendencia alcista fuerte")
        pc += 3
    elif u["ema9"] < u["ema21"] and u["ema21"] < u["ema50"]:
        confirmaciones.append("✅ Tendencia bajista fuerte")
        pv += 3
    else:
        confirmaciones.append("✅ Mercado lateral")

    # 3. Fuerza de la vela
    cuerpo = abs(u["close"] - u["open"])
    mecha_sup = u["high"] - max(u["open"], u["close"])
    mecha_inf = min(u["open"], u["close"]) - u["low"]

    if cuerpo > mecha_sup * 2 and cuerpo > mecha_inf * 2:
        confirmaciones.append("✅ Vela impulsiva fuerte")
        pc += 2
        pv += 2

    # 4. Martillo
    if mecha_inf > cuerpo * 2 and mecha_sup < cuerpo * 0.5:
        confirmaciones.append("✅ Patrón Martillo")
        pc += 3

    # 5. Hombre colgado
    if mecha_sup > cuerpo * 2 and mecha_inf < cuerpo * 0.5:
        confirmaciones.append("✅ Patrón Hombre Colgado")
        pv += 3

    # 6. ADX peso alto
    if u["adx"] > 25 and u["plus_di"] > u["minus_di"]:
        confirmaciones.append("✅ ADX fuerte alcista")
        pc += 3
    if u["adx"] > 25 and u["minus_di"] > u["plus_di"]:
        confirmaciones.append("✅ ADX fuerte bajista")
        pv += 3

    # 7. MACD
    if u["macd"] > u["macd_signal"] and u["macd_hist"] > 0 and u["rsi"] > 50:
        confirmaciones.append("✅ MACD alcista")
        pc += 2
    if u["macd"] < u["macd_signal"] and u["macd_hist"] < 0 and u["rsi"] < 50:
        confirmaciones.append("✅ MACD bajista")
        pv += 2

    # 8. RSI
    if u["rsi"] < 30:
        confirmaciones.append("✅ RSI sobreventa")
        pc += 1
    if u["rsi"] > 70:
        confirmaciones.append("✅ RSI sobrecompra")
        pv += 1

    # 9. ATR volatilidad
    if u["atr"] > 0.0004:
        confirmaciones.append("✅ ATR alta volatilidad")
        pc += 2
        pv += 2

    # 10. Barrido de liquidez
    if u["low"] < u2["low"] and u["close"] > u1["close"]:
        confirmaciones.append("✅ Barrido de mínimos")
        pc += 2
    if u["high"] > u2["high"] and u["close"] < u1["close"]:
        confirmaciones.append("✅ Barrido de máximos")
        pv += 2

    # 11. Cercanía a soporte/resistencia
    if abs(u["close"] - min50) < u["atr"]:
        confirmaciones.append("✅ Precio cerca de soporte fuerte")
        pc += 2
    if abs(u["close"] - max50) < u["atr"]:
        confirmaciones.append("✅ Precio cerca de resistencia fuerte")
        pv += 2

    # 12. Volatilidad baja
    if u["atr"] < 0.00015:
        contradicciones.append("⚠️ Volatilidad muy baja")

    # ✅ ESTRATEGIA LIBRE — PUNTOS EXTRA
    nombre_est, tipo_est = buscar_estrategia_libre(df)
    if tipo_est == "COMPRA":
        confirmaciones.append("✨ Estrategia libre ACTIVADA — Puntos extra COMPRA")
        pc += 4
    elif tipo_est == "VENTA":
        confirmaciones.append("✨ Estrategia libre ACTIVADA — Puntos extra VENTA")
        pv += 4

    # Calcular confianza
    total = pc + pv
    if total == 0:
        confianza = 0
        resultado = "COMPRA"
    else:
        if pc >= pv:
            confianza = int((pc / total) * 100)
            resultado = "COMPRA"
        else:
            confianza = int((pv / total) * 100)
            resultado = "VENTA"
    return resultado, pc, pv, confianza, confirmaciones, contradicciones, nombre_est

# ==============================================
# ⏱️ SEGUNDOS PARA CERRAR LA VELA M5
# ==============================================
def segundos_faltantes_vela_m5():
    ahora = datetime.now()
    resto = ahora.minute % 5
    return ((5 - resto) * 60) - ahora.second

# ==============================================
# 🤖 COMANDOS DE TELEGRAM
# ==============================================
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("🤖 BOT M5 ACTIVO\nPulsa /senal para comenzar a analizar")

async def estado(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("✅ Bot conectado y activo")

async def pares(update: Update, context: ContextTypes.DEFAULT_TYPE):
    texto = "📋 Lista de todos los pares que escaneo:\n"
    for p in todos_los_pares:
        texto += f"* {p}\n"
    await update.message.reply_text(texto)

async def resultados(update: Update, context: ContextTypes.DEFAULT_TYPE):
    texto = "📊 Historial de señales:\n"
    for s in historial_señales[-10:]:
        texto += f"* {s['hora']} | {s['tipo']} | {s['par']} | Confianza: {s['confianza']}%\n"
    await update.message.reply_text(texto)

async def senal(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("🔍 Recibido! Me quedo calculando PROFUNDAMENTE TODO el mercado, TODOS los pares, velas, soportes, resistencias, tendencias, patrones...\n⏳ Esperaré hasta que falten 20 segundos para cerrar la vela M5")

    mejor_simbolo = ""
    mejor_confianza = 0
    mejor_tipo = ""
    mejor_confirmaciones = []
    mejor_contradicciones = []
    mejor_estrategia = "Ninguna estrategia libre activada en esta vela"

    while True:
        seg = segundos_faltantes_vela_m5()
        temp_simbolo = ""
        temp_confianza = 0
        temp_tipo = ""
        temp_confirmaciones = []
        temp_contradicciones = []
        temp_estrategia = "Ninguna estrategia libre activada en esta vela"

        for simbolo in todos_los_pares:
            df_m5 = obtener_velas(simbolo, "5min")
            if df_m5 is None:
                continue
            df_m5 = calcular_indicadores(df_m5)
            resultado, pc, pv, confianza, confirmaciones, contradicciones, nombre_est = evaluar_completo(df_m5)

            if confianza > temp_confianza:
                temp_confianza = confianza
                temp_simbolo = simbolo
                temp_tipo = resultado
                temp_confirmaciones = confirmaciones
                temp_contradicciones = contradicciones
                temp_estrategia = nombre_est

        mejor_simbolo = temp_simbolo
        mejor_confianza = temp_confianza
        mejor_tipo = temp_tipo
        mejor_confirmaciones = temp_confirmaciones
        mejor_contradicciones = temp_contradicciones
        mejor_estrategia = temp_estrategia

        if seg <= 20:
            hora_entrada = datetime.now()
            historial_señales.append({
                "hora": hora_entrada.strftime("%H:%M"),
                "par": mejor_simbolo,
                "tipo": mejor_tipo,
                "confianza": mejor_confianza
            })
            break
        await asyncio.sleep(1)

    if mejor_tipo == "COMPRA":
        encabezado = "🟢 COMPRA (CALL)"
    else:
        encabezado = "🔴 VENTA (PUT)"

    texto_final = f"{encabezado}\n\n"
    texto_final += f"Par: {mejor_simbolo}\n"
    texto_final += f"Confianza: {mejor_confianza}%\n"
    texto_final += f"Temporalidad: M5\n"
    texto_final += f"Expiración: 5 minutos\n\n"
    texto_final += f"✨ Estrategia libre: {mejor_estrategia}\n\n"
    texto_final += "✅ Confirmaciones:\n"
    for c in mejor_confirmaciones:
        texto_final += f"{c}\n"
    texto_final += "\n⚠️ Contradicciones:\n"
    for cr in mejor_contradicciones:
        texto_final += f"{cr}\n"
    texto_final += "\n🤖 Bot TODOTERRENO — Siempre operando la mejor señal disponible"
    await update.message.reply_text(texto_final)

# ==============================================
# 🚀 INICIAR — CORREGIDO DEFINITIVO
# ==============================================
def main():
    # Levantamos el servidor ping primero en un hilo aparte
    threading.Thread(target=iniciar_ping, daemon=True).start()

    # Creamos la aplicación de Telegram
    application = ApplicationBuilder().token(BOT_TOKEN).build()

    # Agregamos todos los comandos
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("estado", estado))
    application.add_handler(CommandHandler("pares", pares))
    application.add_handler(CommandHandler("resultados", resultados))
    application.add_handler(CommandHandler("senal", senal))

    # Arrancamos el bot con run_polling() normal
    application.run_polling()

if __name__ == "__main__":
    main()
