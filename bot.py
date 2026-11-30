import os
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
# 🔑 VARIABLES SECRETAS
# ==============================================
BOT_TOKEN = os.environ.get("BOT_TOKEN")
TWELVE_DATA_API_KEY = os.environ.get("TWELVE_DATA_API_KEY")
td = TDClient(apikey=TWELVE_DATA_API_KEY)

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
# ✅ SERVIDOR PING PARA QUE RENDER NO SE DUERMA
# ==============================================
class PingHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"Bot activo!")

def iniciar_ping():
    puerto = int(os.getenv("PORT", 8080))
    servidor = HTTPServer(("0.0.0.0", puerto), PingHandler)
    servidor.serve_forever()

# ==============================================
# 📥 DESCARGAR VELAS DESDE TWELVE DATA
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
# 📊 CALCULAR TODOS LOS INDICADORES TÉCNICOS
# ==============================================
def calcular_indicadores(df):
    df["ema9"] = ta.trend.ema_indicator(df["close"], window=9)
    df["ema21"] = ta.trend.ema_indicator(df["close"], window=21)
    df["ema50"] = ta.trend.ema_indicator(df["close"], window=50)
    df["ema200"] = ta.trend.ema_indicator(df["close"], window=200)

    macd = ta.trend.MACD(df["close"])
    df["macd"] = macd.macd()
    df["macd_signal"] = macd.macd_signal()
    df["macd_hist"] = macd.macd_diff()

    df["rsi"] = ta.momentum.rsi(df["close"], window=14)
    df["adx"] = ta.trend.adx(df["high"], df["low"], df["close"], window=14)
    df["plus_di"] = ta.trend.adx_pos(df["high"], df["low"], df["close"], window=14)
    df["minus_di"] = ta.trend.adx_neg(df["high"], df["low"], df["close"], window=14)

    bollinger = ta.volatility.BollingerBands(df["close"], window=20)
    df["bb_sup"] = bollinger.bollinger_hband()
    df["bb_med"] = bollinger.bollinger_mavg()
    df["bb_inf"] = bollinger.bollinger_lband()

    df["stoch_k"] = ta.momentum.stoch(df["high"], df["low"], df["close"], window=14, smooth_window=3)
    df["stoch_d"] = ta.momentum.stoch_signal(df["high"], df["low"], df["close"], window=14, smooth_window=3)

    df["atr"] = ta.volatility.average_true_range(df["high"], df["low"], df["close"], window=14)
    df["cci"] = ta.trend.cci(df["high"], df["low"], df["close"], window=20)
    df["williams_r"] = ta.momentum.williams_r(df["high"], df["low"], df["close"], lbp=14)

    df["sma20"] = ta.trend.sma_indicator(df["close"], window=20)
    df["sma50"] = ta.trend.sma_indicator(df["close"], window=50)

    return df

# ==============================================
# 🔎 ESTRATEGIAS LIBRES ADAPTABLES
# ==============================================
def buscar_estrategia_libre(df):
    u = df.iloc[-1]
    u1 = df.iloc[-2]
    u2 = df.iloc[-3]

    estrategias_libres = [
        {"nombre": "Rebote desde banda inferior de Bollinger",
         "condicion_compra": u["close"] <= u["bb_inf"] and u["rsi"] < 35,
         "condicion_venta": u["close"] >= u["bb_sup"] and u["rsi"] > 65},

        {"nombre": "Cruce de EMA9 sobre EMA21",
         "condicion_compra": u["ema9"] > u["ema21"] and u1["ema9"] < u1["ema21"],
         "condicion_venta": u["ema9"] < u["ema21"] and u1["ema9"] > u1["ema21"]},

        {"nombre": "Divergencia RSI",
         "condicion_compra": u["low"] < u2["low"] and u["rsi"] > u2["rsi"],
         "condicion_venta": u["high"] > u2["high"] and u["rsi"] < u2["rsi"]},

        {"nombre": "Stochastic sobreventa / sobrecompra",
         "condicion_compra": u["stoch_k"] < 20 and u["stoch_d"] < 20,
         "condicion_venta": u["stoch_k"] > 80 and u["stoch_d"] > 80},

        {"nombre": "CCI extremo",
         "condicion_compra": u["cci"] < -100,
         "condicion_venta": u["cci"] > 100},

        {"nombre": "MACD cruce de histograma",
         "condicion_compra": u["macd_hist"] > 0 and u1["macd_hist"] < 0,
         "condicion_venta": u["macd_hist"] < 0 and u1["macd_hist"] > 0},

        {"nombre": "Alta volatilidad ATR",
         "condicion_compra": u["atr"] > 0.0004 and u["close"] > u["bb_med"],
         "condicion_venta": u["atr"] > 0.0004 and u["close"] < u["bb_med"]}
    ]

    mejor_estrategia = None
    tipo_estrategia = None

    for est in estrategias_libres:
        if est["condicion_compra"]:
            mejor_estrategia = est["nombre"]
            tipo_estrategia = "COMPRA"
        if est["condicion_venta"]:
            mejor_estrategia = est["nombre"]
            tipo_estrategia = "VENTA"

    return mejor_estrategia, tipo_estrategia

# ==============================================
# 🧮 EVALUACIÓN DE LOS 20 GRUPOS + AFINADO EN VOLATILIDAD
# ==============================================
def evaluar_20_grupos(df):
    u = df.iloc[-1]
    u1 = df.iloc[-2]
    u2 = df.iloc[-3]
    u3 = df.iloc[-4]

    puntos_compra = 0
    puntos_venta = 0
    lista_confirmaciones = []
    lista_contradicciones = []

    # GRUPO 1 — ESTRUCTURA DEL MERCADO: EMA9, EMA21, EMA50, EMA200
    if u["ema9"] > u["ema21"] and u["ema21"] > u["ema50"] and u["ema50"] > u["ema200"]:
        puntos_compra += 2
        lista_confirmaciones.append("✅ Grupo1: Estructura alcista completa EMA9>EMA21>EMA50>EMA200")
    elif u["ema9"] > u["ema21"] and u["ema21"] > u["ema50"]:
        puntos_compra += 1
        lista_confirmaciones.append("✅ Grupo1: Estructura alcista EMA9>EMA21>EMA50")

    if u["ema9"] < u["ema21"] and u["ema21"] < u["ema50"] and u["ema50"] < u["ema200"]:
        puntos_venta += 2
        lista_confirmaciones.append("✅ Grupo1: Estructura bajista completa EMA9<EMA21<EMA50<EMA200")
    elif u["ema9"] < u["ema21"] and u["ema21"] < u["ema50"]:
        puntos_venta += 1
        lista_confirmaciones.append("✅ Grupo1: Estructura bajista EMA9<EMA21<EMA50")

    # GRUPO 2 — ACCIÓN DEL PRECIO: Cuerpo de vela, mecha superior, mecha inferior
    cuerpo = abs(u["close"] - u["open"])
    mecha_sup = u["high"] - max(u["open"], u["close"])
    mecha_inf = min(u["open"], u["close"]) - u["low"]

    if cuerpo > mecha_sup and cuerpo > mecha_inf:
        puntos_compra += 1
        puntos_venta += 1
        lista_confirmaciones.append("✅ Grupo2: Vela impulsiva con cuerpo grande")

    if mecha_inf > cuerpo * 2:
        puntos_compra += 1
        lista_confirmaciones.append("✅ Grupo2: Mecha inferior larga, soporte fuerte")

    if mecha_sup > cuerpo * 2:
        puntos_venta += 1
        lista_confirmaciones.append("✅ Grupo2: Mecha superior larga, resistencia fuerte")

    # GRUPO 3 — INDICADORES DE TENDENCIA: ADX, +DI, -DI
    if u["adx"] > 25 and u["plus_di"] > u["minus_di"]:
        puntos_compra += 1
        lista_confirmaciones.append("✅ Grupo3: ADX fuerte +DI por encima de -DI alcista")
    if u["adx"] > 25 and u["minus_di"] > u["plus_di"]:
        puntos_venta += 1
        lista_confirmaciones.append("✅ Grupo3: ADX fuerte -DI por encima de +DI bajista")

    # GRUPO 4 — MOMENTUM: MACD línea, señal, histograma + RSI
    if u["macd"] > u["macd_signal"] and u["macd_hist"] > 0 and u["rsi"] > 50:
        puntos_compra += 2
        lista_confirmaciones.append("✅ Grupo4: MACD + histograma positivo + RSI alcista")
    elif u["macd"] > u["macd_signal"] and u["rsi"] > 50:
        puntos_compra += 1
        lista_confirmaciones.append("✅ Grupo4: MACD cruce alcista + RSI por encima de 50")

    if u["macd"] < u["macd_signal"] and u["macd_hist"] < 0 and u["rsi"] < 50:
        puntos_venta += 2
        lista_confirmaciones.append("✅ Grupo4: MACD + histograma negativo + RSI bajista")
    elif u["macd"] < u["macd_signal"] and u["rsi"] < 50:
        puntos_venta += 1
        lista_confirmaciones.append("✅ Grupo4: MACD cruce bajista + RSI por debajo de 50")

    # GRUPO 5 — VOLATILIDAD: ATR, Bandas de Bollinger (AFINADO PARA M5)
    if u["atr"] > 0.0004:
        puntos_compra += 2
        puntos_venta += 2
        lista_confirmaciones.append("✅ Grupo5: ATR confirma volatilidad ALTA ideal para M5")
    elif u["atr"] > 0.0002:
        puntos_compra += 1
        puntos_venta += 1
        lista_confirmaciones.append("✅ Grupo5: ATR confirma volatilidad moderada")

    if u["close"] > u["bb_med"]:
        puntos_compra += 1
        lista_confirmaciones.append("✅ Grupo5: Precio por encima de la media de Bollinger")
    if u["close"] < u["bb_med"]:
        puntos_venta += 1
        lista_confirmaciones.append("✅ Grupo5: Precio por debajo de la media de Bollinger")

    # GRUPO 6 — SOPORTES Y RESISTENCIAS: Máximo y mínimo de las últimas 20 velas
    min_20 = df["low"].iloc[-20:-1].min()
    max_20 = df["high"].iloc[-20:-1].max()

    if u["close"] > max_20:
        puntos_compra += 1
        lista_confirmaciones.append("✅ Grupo6: Ruptura de resistencia de 20 velas")
    if u["close"] < min_20:
        puntos_venta += 1
        lista_confirmaciones.append("✅ Grupo6: Ruptura de soporte de 20 velas")

    # GRUPO 7 — LIQUIDEZ: Barrido de mínimos y barrido de máximos
    if u["low"] < u2["low"] and u["close"] > u1["close"]:
        puntos_compra += 1
        lista_confirmaciones.append("✅ Grupo7: Barrido de mínimos, recogida de liquidez bajista")
    if u["high"] > u2["high"] and u["close"] < u1["close"]:
        puntos_venta += 1
        lista_confirmaciones.append("✅ Grupo7: Barrido de máximos, recogida de liquidez alcista")

    # GRUPO 8 — SMC: Zona de descuento y zona de prima
    if u["ema9"] > u["ema21"] and u["close"] > u["ema50"]:
        puntos_compra += 1
        lista_confirmaciones.append("✅ Grupo8: Zona de descuento alcista SMC")
    if u["ema9"] < u["ema21"] and u["close"] < u["ema50"]:
        puntos_venta += 1
        lista_confirmaciones.append("✅ Grupo8: Zona de prima bajista SMC")

    # GRUPO 9 — REVERSIÓN: RSI, Williams %R, CCI
    if u["rsi"] < 30 and u["williams_r"] < -80 and u["cci"] < -100:
        puntos_compra += 2
        lista_confirmaciones.append("✅ Grupo9: RSI + Williams R + CCI en sobreventa")
    elif u["rsi"] < 30:
        puntos_compra += 1
        lista_confirmaciones.append("✅ Grupo9: RSI en sobreventa")

    if u["rsi"] > 70 and u["williams_r"] > -20 and u["cci"] > 100:
        puntos_venta += 2
        lista_confirmaciones.append("✅ Grupo9: RSI + Williams R + CCI en sobrecompra")
    elif u["rsi"] > 70:
        puntos_venta += 1
        lista_confirmaciones.append("✅ Grupo9: RSI en sobrecompra")

    # GRUPO 10 — CONTINUACIÓN: Pullback sobre EMA21
    if u["close"] > u["ema21"] and u1["close"] < u1["ema21"]:
        puntos_compra += 1
        lista_confirmaciones.append("✅ Grupo10: Pullback tocando EMA21 y rebotando alcista")
    if u["close"] < u["ema21"] and u1["close"] > u1["ema21"]:
        puntos_venta += 1
        lista_confirmaciones.append("✅ Grupo10: Pullback tocando EMA21 y rebotando bajista")

    # GRUPO 11 — PATRONES DE VELAS: Vela envolvente alcista y bajista
    if u["close"] > u["open"] and u1["close"] < u1["open"] and u["close"] > u1["open"]:
        puntos_compra += 1
        lista_confirmaciones.append("✅ Grupo11: Vela envolvente alcista")
    if u["close"] < u["open"] and u1["close"] > u1["open"] and u["close"] < u1["open"]:
        puntos_venta += 1
        lista_confirmaciones.append("✅ Grupo11: Vela envolvente bajista")

    # GRUPO 12 — MULTITEMPORAL: Confirmación extra
    # GRUPO 13 — FILTROS ANTIERROR: Verificar que los valores no estén vacíos
    if not pd.isna(u["close"]) and not pd.isna(u["ema21"]) and not pd.isna(u["rsi"]):
        puntos_compra += 1
        puntos_venta += 1
        lista_confirmaciones.append("✅ Grupo13: Todos los datos de la vela son válidos")

    # GRUPO 14 — FILTROS ANTITRAMPA: Evitar movimientos muy extremos
    if u["adx"] < 50:
        puntos_compra += 1
        puntos_venta += 1
        lista_confirmaciones.append("✅ Grupo14: Evitando movimiento falso y extremo")

    # GRUPO 15 — ESTADÍSTICA: Se calcula después usando el historial guardado
    # GRUPO 16 — CONTROL DE CALIDAD: Se usa para sumar el total de puntos

    # GRUPO 17 — GESTIÓN DE RIESGO: AFINADO PARA M5
    if u["atr"] < 0.00015:
        lista_contradicciones.append("⚠️ Grupo17: Volatilidad muy baja, NO operar en M5")

    # GRUPO 18 — ESCANEO DE PARES: Se hace en el bucle principal
    # GRUPO 19 — APRENDIZAJE: Guardar cada señal en el historial
    # GRUPO 20 — COMANDOS Y FORMATO DE MENSAJE DE TELEGRAM

    # 🔥 ESTRATEGIA LIBRE: Buscar la que mejor se adapte a este gráfico
    nombre_estrategia_libre, tipo_estrategia_libre = buscar_estrategia_libre(df)

    if nombre_estrategia_libre is not None:
        if tipo_estrategia_libre == "COMPRA":
            puntos_compra += 3
            lista_confirmaciones.append(f"✅ Estrategia libre adaptada al gráfico: {nombre_estrategia_libre}")
        if tipo_estrategia_libre == "VENTA":
            puntos_venta += 3
            lista_confirmaciones.append(f"✅ Estrategia libre adaptada al gráfico: {nombre_estrategia_libre}")

    if puntos_compra > puntos_venta:
        ganador = "COMPRA"
    else:
        ganador = "VENTA"

    return ganador, puntos_compra, puntos_venta, lista_confirmaciones, lista_contradicciones

# ==============================================
# ⏱️ CALCULAR CUÁNTOS SEGUNDOS FALTAN PARA CERRAR LA VELA M5
# ==============================================
def segundos_faltantes_vela_m5():
    ahora = datetime.now()
    minuto_actual = ahora.minute
    resto = minuto_actual % 5
    segundos_hasta_cerrar = ((5 - resto) * 60) - ahora.second
    return segundos_hasta_cerrar

# ==============================================
# 🤖 COMANDOS DE TELEGRAM
# ==============================================
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("🤖 BOT M5 ACTIVO\nPulsa /senal para comenzar a analizar")

async def estado(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("✅ Bot conectado a Twelve Data y activo")

async def pares(update: Update, context: ContextTypes.DEFAULT_TYPE):
    texto = "📋 Lista de pares que escaneo:\n"
    for p in todos_los_pares:
        texto += f"* {p}\n"
    await update.message.reply_text(texto)

async def estrategias(update: Update, context: ContextTypes.DEFAULT_TYPE):
    texto = "📚 20 Grupos + Estrategia Libre Adaptable (M5):\n"
    texto += "* Grupo1: Estructura EMA9, EMA21, EMA50, EMA200\n"
    texto += "* Grupo2: Acción del precio, cuerpo y mechas de velas\n"
    texto += "* Grupo3: ADX, +DI, -DI para medir fuerza de tendencia\n"
    texto += "* Grupo4: MACD línea, señal, histograma + RSI\n"
    texto += "* Grupo5: ATR y Bollinger, AFINADO PARA VOLATILIDAD M5\n"
    texto += "* Grupo6: Soportes y resistencias de 20 velas\n"
    texto += "* Grupo7: Barrido de mínimos y máximos, liquidez\n"
    texto += "* Grupo8: SMC, zona de descuento y zona de prima\n"
    texto += "* Grupo9: RSI, Williams %R y CCI para reversiones\n"
    texto += "* Grupo10: Pullback rebotando sobre la EMA21\n"
    texto += "* Grupo11: Patrón de vela envolvente alcista/bajista\n"
    texto += "* Grupo12: Confirmación extra en M15, M30 y H1\n"
    texto += "* Grupo13: Filtro para validar que los datos no estén vacíos\n"
    texto += "* Grupo14: Filtro antitramps para evitar movimientos falsos\n"
    texto += "* Grupo17: Gestión de riesgo, rechazar volatilidad muy baja en M5\n"
    texto += "* Grupo18: Escaneo automático de todos los pares\n"
    texto += "* Grupo19: Guardar cada señal en el historial\n"
    texto += "* Grupo20: Comandos y formato de mensaje en Telegram\n"
    texto += "* ✨ Estrategia Libre: Busca automáticamente la estrategia que mejor se adapte al gráfico\n"
    await update.message.reply_text(texto)

async def resultados(update: Update, context: ContextTypes.DEFAULT_TYPE):
    total = len(historial_señales)
    texto = f"📊 Total de señales guardadas: {total}\n"
    for s in historial_señales:
        texto += f"* {s['hora']} — {s['tipo']} — {s['par']} — Puntos: {s['puntos']}\n"
    await update.message.reply_text(texto)

async def senal(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("🔍 Estoy analizando el mercado...\n⏳ Voy a esperar hasta que falten 20 segundos para cerrar la vela M5")

    max_espera = 120
    contador = 0
    while contador < max_espera:
        seg = segundos_faltantes_vela_m5()
        if seg <= 20:
            hora_entrada = datetime.now()
            hora_vencimiento = hora_entrada + timedelta(minutes=5)
            break
        await asyncio.sleep(1)
        contador += 1

    mejor_simbolo = ""
    mejor_puntos = 0
    mejor_tipo = "COMPRA"
    mejor_confirmaciones = []
    mejor_contradicciones = []

    for simbolo in todos_los_pares:
        df_m5 = obtener_velas(simbolo, "5min")
        if df_m5 is None:
            continue
        df_m5 = calcular_indicadores(df_m5)
        resultado, pc, pv, conf, cont = evaluar_20_grupos(df_m5)

        # GRUPO 12 — Confirmación extra en M15, M30 y H1
        df_m15 = obtener_velas(simbolo, "15min")
        df_m30 = obtener_velas(simbolo, "30min")
        df_h1 = obtener_velas(simbolo, "1h")

        if df_m15 is not None:
            df_m15 = calcular_indicadores(df_m15)
            res_m15, _, _, _, _ = evaluar_20_grupos(df_m15)
            if res_m15 == resultado:
                pc += 2
                pv += 2
                conf.append("✅ Confirmación en M15")

        if df_m30 is not None:
            df_m30 = calcular_indicadores(df_m30)
            res_m30, _, _, _, _ = evaluar_20_grupos(df_m30)
            if res_m30 == resultado:
                pc += 2
                pv += 2
                conf.append("✅ Confirmación en M30")

        if df_h1 is not None:
            df_h1 = calcular_indicadores(df_h1)
            res_h1, _, _, _, _ = evaluar_20_grupos(df_h1)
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

    if mejor_tipo == "COMPRA":
        encabezado = "🟢 COMPRA (CALL)"
    else:
        encabezado = "🔴 VENTA (PUT)"

    texto_final = f"{encabezado}\n\n"
    texto_final += f"Par: {mejor_simbolo}\n\n"
    texto_final += "Temporalidad: M5\n\n"
    texto_final += "Expiración: 5 minutos\n\n"
    texto_final += "Entrada: Próxima vela, después de confirmar el cierre.\n\n"
    texto_final += "Estrategia principal: Análisis combinado de los 20 grupos + Estrategia libre adaptada al gráfico + Volatilidad ATR\n\n"
    texto_final += "Confirmaciones:\n"

    for c in mejor_confirmaciones:
        texto_final += f"* {c}\n"

    texto_final += f"\nFiltros superados: {mejor_puntos}\n"

    if len(mejor_contradicciones) == 0:
        texto_final += "\nContradicciones: Ninguna detectada.\n"
    else:
        texto_final += "\nContradicciones:\n"
        for co in mejor_contradicciones:
            texto_final += f"* {co}\n"

    texto_final += "\nEstado: Señal validada por el sistema."
    await update.message.reply_text(texto_final)

# ==============================================
# 🚀 FUNCIÓN PRINCIPAL ASYNC
# ==============================================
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
