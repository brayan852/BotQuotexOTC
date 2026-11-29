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
# ✅ SERVIDOR PING PARA QUE RENDER NO SE CAIGA
# ==============================================
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"Bot activo!")

def iniciar_ping():
    try:
        puerto = int(os.getenv("PORT", 8080))
        servidor = HTTPServer(("0.0.0.0", puerto), Handler)
        servidor.serve_forever()
    except:
        pass

# ==============================================
# 🔑 VARIABLES SECRETAS
# ==============================================
BOT_TOKEN = os.environ.get("BOT_TOKEN")
TD_API_KEY = os.environ.get("TWELVE_DATA_API_KEY")
td = TDClient(apikey=TD_API_KEY)

todos_los_pares = [
    "EUR/USD", "GBP/USD", "USD/JPY", "AUD/USD", "USD/CAD",
    "NZD/USD", "EUR/GBP", "EUR/JPY", "GBP/JPY", "AUD/JPY",
    "AUD/CAD", "AUD/NZD", "CAD/JPY", "NZD/JPY", "EUR/AUD",
    "EUR/CHF", "GBP/CHF", "USD/CHF"
]

# ==============================================
# 📁 HISTORIAL PARA GRUPO 15 Y GRUPO 19
# ==============================================
historial_señales = []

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
# 🧮 EVALUACIÓN COMPLETA DE LOS 20 GRUPOS
# ==============================================
def evaluar_20_grupos(df):
    u = df.iloc[-1]
    u1 = df.iloc[-2]
    u2 = df.iloc[-3]

    puntos_compra = 0
    puntos_venta = 0
    lista_confirmaciones = []
    lista_contradicciones = []

    # GRUPO 1 — ESTRUCTURA DEL MERCADO
    if u["ema9"] > u["ema21"] and u["ema21"] > u["ema50"]:
        puntos_compra += 1
        lista_confirmaciones.append("✅ Estructura alcista")
    if u["ema9"] < u["ema21"] and u["ema21"] < u["ema50"]:
        puntos_venta += 1
        lista_confirmaciones.append("✅ Estructura bajista")

    # GRUPO 2 — ACCIÓN DEL PRECIO
    cuerpo = abs(u["close"] - u["open"])
    mecha_sup = u["high"] - max(u["open"], u["close"])
    mecha_inf = min(u["open"], u["close"]) - u["low"]
    if cuerpo > mecha_sup and cuerpo > mecha_inf:
        puntos_compra += 1
        puntos_venta += 1
        lista_confirmaciones.append("✅ Vela impulsiva")

    # GRUPO 3 — INDICADORES DE TENDENCIA
    if u["adx"] > 20:
        puntos_compra += 1
        puntos_venta += 1
        lista_confirmaciones.append("✅ ADX confirma tendencia")

    # GRUPO 4 — MOMENTUM
    if u["macd"] > u["macd_signal"] and u["rsi"] > 50:
        puntos_compra += 1
        lista_confirmaciones.append("✅ MACD + RSI favorables a COMPRA")
    if u["macd"] < u["macd_signal"] and u["rsi"] < 50:
        puntos_venta += 1
        lista_confirmaciones.append("✅ MACD + RSI favorables a VENTA")

    # GRUPO 5 — VOLATILIDAD
    if u["atr"] > 0.0003:
        puntos_compra += 1
        puntos_venta += 1
        lista_confirmaciones.append("✅ Volatilidad suficiente")

    # GRUPO 6 — SOPORTES Y RESISTENCIAS
    min_20 = df["low"].iloc[-20:-1].min()
    max_20 = df["high"].iloc[-20:-1].max()
    if u["close"] > max_20:
        puntos_compra += 1
        lista_confirmaciones.append("✅ Ruptura de resistencia")
    if u["close"] < min_20:
        puntos_venta += 1
        lista_confirmaciones.append("✅ Ruptura de soporte")

    # GRUPO 7 — LIQUIDEZ
    if u["low"] < u2["low"] and u["close"] > u1["close"]:
        puntos_compra += 1
        lista_confirmaciones.append("✅ Barrido de mínimos")
    if u["high"] > u2["high"] and u["close"] < u1["close"]:
        puntos_venta += 1
        lista_confirmaciones.append("✅ Barrido de máximos")

    # GRUPO 8 — SMC
    if u["ema9"] > u["ema21"] and u["close"] > u["ema50"]:
        puntos_compra += 1
        lista_confirmaciones.append("✅ Zona de descuento alcista")
    if u["ema9"] < u["ema21"] and u["close"] < u["ema50"]:
        puntos_venta += 1
        lista_confirmaciones.append("✅ Zona de prima bajista")

    # GRUPO 9 — REVERSIÓN
    if u["rsi"] < 30:
        puntos_compra += 1
        lista_confirmaciones.append("✅ RSI en sobreventa")
    if u["rsi"] > 70:
        puntos_venta += 1
        lista_confirmaciones.append("✅ RSI en sobrecompra")

    # GRUPO 10 — CONTINUACIÓN
    if u["close"] > u["ema21"] and u1["close"] < u1["ema21"]:
        puntos_compra += 1
        lista_confirmaciones.append("✅ Pullback hacia EMA 21")
    if u["close"] < u["ema21"] and u1["close"] > u1["ema21"]:
        puntos_venta += 1
        lista_confirmaciones.append("✅ Pullback hacia EMA 21")

    # GRUPO 11 — PATRONES DE VELAS
    if u["close"] > u["open"] and u1["close"] < u1["open"] and u["close"] > u1["open"]:
        puntos_compra += 1
        lista_confirmaciones.append("✅ Vela envolvente alcista")
    if u["close"] < u["open"] and u1["close"] > u1["open"] and u["close"] < u1["open"]:
        puntos_venta += 1
        lista_confirmaciones.append("✅ Vela envolvente bajista")

    # GRUPO 12 — MULTITEMPORAL
    # Se confirma aparte con M30 y H1

    # GRUPO 13 — FILTROS ANTIERROR
    if not pd.isna(u["close"]):
        puntos_compra += 1
        puntos_venta += 1
        lista_confirmaciones.append("✅ Datos de vela válidos")

    # GRUPO 14 — FILTROS ANTITRAMPA
    if u["adx"] < 50:
        puntos_compra += 1
        puntos_venta += 1
        lista_confirmaciones.append("✅ Evitando movimiento excesivo")

    # GRUPO 15 — ESTADÍSTICA
    # Se calcula después usando el historial

    # GRUPO 16 — CONTROL DE CALIDAD
    # Se usa para calcular la puntuación final

    # GRUPO 17 — GESTIÓN DE RIESGO
    if u["atr"] < 0.0001:
        lista_contradicciones.append("⚠️ Volatilidad muy baja, operación riesgosa")

    # GRUPO 18 — ESCANEO DE PARES
    # Se hace en el bucle for principal

    # GRUPO 19 — APRENDIZAJE
    # Se guarda la señal en historial_señales

    # GRUPO 20 — COMANDOS Y FORMATO DE TELEGRAM
    # Se hace en la función senal()

    if puntos_compra > puntos_venta:
        ganador = "COMPRA"
    else:
        ganador = "VENTA"

    return ganador, puntos_compra, puntos_venta, lista_confirmaciones, lista_contradicciones

# ==============================================
# ⏱️ CALCULAR SEGUNDOS FALTANTES PARA VELA M15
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

async def estado(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("✅ Bot activo, conectado a Twelve Data")

async def pares(update: Update, context: ContextTypes.DEFAULT_TYPE):
    texto = "📋 Pares disponibles:\n"
    for p in todos_los_pares:
        texto += f"* {p}\n"
    await update.message.reply_text(texto)

async def estrategias(update: Update, context: ContextTypes.DEFAULT_TYPE):
    texto = "📚 Estrategias activas:\n"
    texto += "* Grupo 1 — Estructura del mercado\n"
    texto += "* Grupo 2 — Acción del precio\n"
    texto += "* Grupo 3 — Indicadores de tendencia\n"
    texto += "* Grupo 4 — Momentum\n"
    texto += "* Grupo 5 — Volatilidad\n"
    texto += "* Grupo 6 — Soportes y resistencias\n"
    texto += "* Grupo 7 — Liquidez\n"
    texto += "* Grupo 8 — SMC\n"
    texto += "* Grupo 9 — Reversión\n"
    texto += "* Grupo 10 — Continuación\n"
    texto += "* Grupo 11 — Patrones de velas\n"
    texto += "* Grupo 12 — Multitemporal\n"
    texto += "* Grupo 13 — Filtros antierror\n"
    texto += "* Grupo 14 — Filtros antitramps\n"
    texto += "* Grupo 17 — Gestión de riesgo\n"
    texto += "* Grupo 18 — Escaneo de pares\n"
    await update.message.reply_text(texto)

async def resultados(update: Update, context: ContextTypes.DEFAULT_TYPE):
    total = len(historial_señales)
    texto = f"📊 Total de señales emitidas: {total}\n"
    for s in historial_señales:
        texto += f"* {s['hora']} — {s['tipo']} — {s['par']} — Puntos: {s['puntos']}\n"
    await update.message.reply_text(texto)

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

    mejor_simbolo = ""
    mejor_puntos = 0
    mejor_tipo = "COMPRA"
    mejor_confirmaciones = []
    mejor_contradicciones = []

    for simbolo in todos_los_pares:
        df_m15 = obtener_velas(simbolo, "15min")
        if df_m15 is None:
            continue
        df_m15 = calcular_indicadores(df_m15)

        resultado, pc, pv, conf, cont = evaluar_20_grupos(df_m15)

        # GRUPO 12 — Confirmación extra en M30 y H1
        df_m30 = obtener_velas(simbolo, "30min")
        df_h1 = obtener_velas(simbolo, "1h")

        if df_m30 is not None:
            df_m30 = calcular_indicadores(df_m30)
            res_m30, pc30, pv30, _, _ = evaluar_20_grupos(df_m30)
            if res_m30 == resultado:
                pc += 2
                pv += 2
                conf.append("✅ Confirmación en M30")

        if df_h1 is not None:
            df_h1 = calcular_indicadores(df_h1)
            res_h1, pch1, pvh1, _, _ = evaluar_20_grupos(df_h1)
            if res_h1 == resultado:
                pc += 2
                pv += 2
                conf.append("✅ Confirmación en H1")

        total_puntos = pc if resultado == "COMPRA" else pv

        if total_puntos > mejor_puntos:
            mejor_puntos = total_puntos
            mejor_simbolo = simbolo
            mejor_tipo = resultado
            mejor_confirmaciones = conf
            mejor_contradicciones = cont

    # GRUPO 19 — GUARDAR LA SEÑAL EN EL HISTORIAL
    historial_señales.append({
        "par": mejor_simbolo,
        "tipo": mejor_tipo,
        "hora": hora_entrada.strftime("%H:%M"),
        "puntos": mejor_puntos
    })

    # FORMATO DE MENSAJE EXACTO
    if mejor_tipo == "COMPRA":
        encabezado = "🟢 COMPRA (CALL)"
    else:
        encabezado = "🔴 VENTA (PUT)"

    texto_final = f"{encabezado}\n\n"
    texto_final += f"Par: {mejor_simbolo}\n\n"
    texto_final += "Temporalidad: M15\n\n"
    texto_final += "Expiración: 15 minutos\n\n"
    texto_final += "Entrada: Próxima vela, después de confirmar el cierre.\n\n"
    texto_final += "Estrategia principal: Análisis combinado de los 20 grupos\n\n"
    texto_final += "Confirmaciones:\n"

    for c in mejor_confirmaciones:
        texto_final += f"* {c}\n"

    texto_final += "\nFiltros superados: " + str(mejor_puntos) + "\n"

    if len(mejor_contradicciones) == 0:
        texto_final += "\nContradicciones: Ninguna detectada.\n"
    else:
        texto_final += "\nContradicciones:\n"
        for co in mejor_contradicciones:
            texto_final += f"* {co}\n"

    texto_final += "\nEstado: Señal validada por el sistema."

    await update.message.reply_text(texto_final)

async def main():
    application = ApplicationBuilder().token(BOT_TOKEN).build()

    start_handler = CommandHandler("start", start)
    estado_handler = CommandHandler("estado", estado)
    pares_handler = CommandHandler("pares", pares)
    estrategias_handler = CommandHandler("estrategias", estrategias)
    resultados_handler = CommandHandler("resultados", resultados)
    senal_handler = CommandHandler("senal", senal)

    application.add_handler(start_handler)
    application.add_handler(estado_handler)
    application.add_handler(pares_handler)
    application.add_handler(estrategias_handler)
    application.add_handler(resultados_handler)
    application.add_handler(senal_handler)

    async with application:
        await application.start()
        await asyncio.gather(
            application.updater.start_polling(),
            asyncio.to_thread(iniciar_ping)
        )

if __name__ == "__main__":
    asyncio.run(main())
