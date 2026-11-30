# ================================================================
# BOT DE SENALES TELEGRAM - VERSION MEJORADA DE ESTRATEGIAS
# Mantiene BOT_TOKEN, TWELVE_DATA_API_KEY, pares, comandos y ping.
# ================================================================
import os
import asyncio
import time
import threading
from datetime import datetime
from http.server import HTTPServer, BaseHTTPRequestHandler

import pandas as pd
import numpy as np
from ta.trend import EMAIndicator, MACD, ADXIndicator
from ta.momentum import RSIIndicator, StochasticOscillator, WilliamsRIndicator
from ta.volatility import BollingerBands, AverageTrueRange
from ta.volume import VolumeWeightedAveragePrice
from telegram import Update
from telegram.ext import ApplicationBuilder, ContextTypes, CommandHandler
from twelvedata import TDClient

# ---------------- CONFIGURACION ORIGINAL ----------------
BOT_TOKEN = os.environ.get("BOT_TOKEN")
TWELVE_DATA_API_KEY = os.environ.get("TWELVE_DATA_API_KEY")
td = TDClient(apikey=TWELVE_DATA_API_KEY)

pares = [
    "GBP/USD", "USD/JPY", "AUD/USD", "USD/CAD", "NZD/USD",
    "EUR/GBP", "EUR/JPY", "GBP/JPY", "AUD/JPY", "AUD/CAD",
    "AUD/NZD", "CAD/JPY", "NZD/JPY", "EUR/AUD", "EUR/CHF",
    "GBP/CHF", "USD/CHF", "EUR/USD"
]
historial_seÃ±ales = []

# ---------------- PING / SERVIDOR ----------------
class PingHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"Bot activo")
    def log_message(self, format, *args):
        pass

def iniciar_ping():
    port = int(os.environ.get("PORT", 8080))
    server = HTTPServer(("0.0.0.0", port), PingHandler)
    server.serve_forever()

# ---------------- CACHE PARA LIMITAR CONSULTAS API ----------------
CACHE = {}
CACHE_LOCK = threading.Lock()
M5_TTL = int(os.environ.get("M5_REFRESH_SECONDS", "25"))
HTF_TTL = int(os.environ.get("HTF_REFRESH_SECONDS", "180"))


def obtener_velas(par, intervalo="5min", outputsize=300):
    """Obtiene velas de Twelve Data; devuelve datos ordenados y limpios."""
    try:
        raw = td.time_series(
            symbol=par, interval=interval, outputsize=outputsize,
            timezone="America/Santo_Domingo"
        ).as_pandas()
        if raw is None or raw.empty:
            return None
        df = raw.copy()
        df.columns = [str(c).lower() for c in df.columns]
        columnas = ["open", "high", "low", "close"]
        if not all(c in df.columns for c in columnas):
            return None
        for c in columnas + (["volume"] if "volume" in df.columns else []):
            df[c] = pd.to_numeric(df[c], errors="coerce")
        df = df.dropna(subset=columnas).sort_index()
        if len(df) < 60:
            return None
        return df
    except Exception as e:
        print(f"Error velas {par} {intervalo}: {e}")
        return None


def get_cached_candles(par, intervalo, ttl):
    key = (par, intervalo)
    now = time.time()
    with CACHE_LOCK:
        item = CACHE.get(key)
        if item and now - item["time"] < ttl:
            return item["data"]
    df = obtener_velas(par, intervalo, 300)
    if df is not None:
        with CACHE_LOCK:
            CACHE[key] = {"time": time.time(), "data": df}
    elif item:
        # En caso de fallo de API, conserva el ultimo dato valido en cache.
        return item["data"]
    return df


# ---------------- INDICADORES TECNICOS ----------------
def calcular_indicadores(df):
    if df is None or len(df) < 60:
        return None
    d = df.copy()
    close, high, low = d["close"], d["high"], d["low"]
    d["ema9"] = EMAIndicator(close, 9).ema_indicator()
    d["ema21"] = EMAIndicator(close, 21).ema_indicator()
    d["ema50"] = EMAIndicator(close, 50).ema_indicator()
    d["ema200"] = EMAIndicator(close, 200).ema_indicator() if len(d) >= 210 else np.nan
    macd = MACD(close)
    d["macd"] = macd.macd()
    d["macd_signal"] = macd.macd_signal()
    d["macd_hist"] = macd.macd_diff()
    d["rsi"] = RSIIndicator(close, 14).rsi()
    adx = ADXIndicator(high, low, close, 14)
    d["adx"] = adx.adx()
    d["plus_di"] = adx.adx_pos()
    d["minus_di"] = adx.adx_neg()
    bb = BollingerBands(close, 20, 2)
    d["bb_high"] = bb.bollinger_hband()
    d["bb_low"] = bb.bollinger_lband()
    d["bb_mid"] = bb.bollinger_mavg()
    stoch = StochasticOscillator(high, low, close, 14, 3)
    d["stoch_k"] = stoch.stoch()
    d["stoch_d"] = stoch.stoch_signal()
    d["atr"] = AverageTrueRange(high, low, close, 14).average_true_range()
    d["cci"] = d["close"]
    from ta.trend import CCIIndicator
    d["cci"] = CCIIndicator(high, low, close, 20).cci()
    d["williams"] = WilliamsRIndicator(high, low, 14).williams_r()
    d["sma20"] = close.rolling(20).mean()
    d["sma50"] = close.rolling(50).mean()
    # Supertrend calculado con bandas ATR y estado persistente.
    atr = d["atr"]
    hl2 = (high + low) / 2
    basic_upper = hl2 + 3.0 * atr
    basic_lower = hl2 - 3.0 * atr
    final_upper = basic_upper.copy()
    final_lower = basic_lower.copy()
    for i in range(1, len(d)):
        if pd.isna(atr.iloc[i]) or pd.isna(atr.iloc[i-1]):
            continue
        final_upper.iloc[i] = min(basic_upper.iloc[i], final_upper.iloc[i-1]) if close.iloc[i-1] > final_upper.iloc[i-1] else basic_upper.iloc[i]
        final_lower.iloc[i] = max(basic_lower.iloc[i], final_lower.iloc[i-1]) if close.iloc[i-1] < final_lower.iloc[i-1] else basic_lower.iloc[i]
    direction = pd.Series(1, index=d.index, dtype=float)
    for i in range(1, len(d)):
        if close.iloc[i] > final_upper.iloc[i-1]:
            direction.iloc[i] = 1
        elif close.iloc[i] < final_lower.iloc[i-1]:
            direction.iloc[i] = -1
        else:
            direction.iloc[i] = direction.iloc[i-1]
    d["supertrend_dir"] = direction
    d["supertrend_line"] = np.where(direction > 0, final_lower, final_upper)
    return d

# ---------------- CONTEXTO, PRICE ACTION Y FILTROS ----------------
def detectar_regimen(d):
    r = d.iloc[-1]
    adx = float(r.get("adx", 0) or 0)
    atr = float(r.get("atr", 0) or 0)
    close = float(r["close"])
    atr_pct = atr / close if close else 0
    if adx >= 25:
        regime = "TENDENCIA"
    elif adx <= 18:
        regime = "LATERAL"
    else:
        regime = "TRANSICION"
    if atr_pct > 0.004:
        regime += " / VOLATILIDAD ALTA"
    elif atr_pct < 0.0005:
        regime += " / VOLATILIDAD BAJA"
    return regime


def evaluar_estructura(d):
    """Devuelve puntaje direccional por estructura, ruptura y barrida de extremos."""
    buy = sell = 0
    notas_buy, notas_sell, alertas = [], [], []
    if len(d) < 25:
        return buy, sell, notas_buy, notas_sell, alertas
    r, prev = d.iloc[-1], d.iloc[-2]
    recent = d.iloc[-21:-1]
    hi, lo = recent["high"].max(), recent["low"].min()
    close, open_, high, low = float(r.close), float(r.open), float(r.high), float(r.low)
    prev_close = float(prev.close)
    body = abs(close-open_)
    candle_range = max(high-low, 1e-12)
    upper_wick, lower_wick = high-max(close, open_), min(close, open_)-low
    # Rupturas con cierre, no solo mecha.
    if close > hi:
        buy += 8; notas_buy.append("cierre rompe resistencia reciente")
    if close < lo:
        sell += 8; notas_sell.append("cierre rompe soporte reciente")
    # Barridas de liquidez y recuperaciÃ³n del nivel.
    if low < lo and close > lo:
        buy += 7; notas_buy.append("barrida inferior y recuperaciÃ³n")
    if high > hi and close < hi:
        sell += 7; notas_sell.append("barrida superior y rechazo")
    # Velas con rechazo y cuerpo en direcciÃ³n.
    if lower_wick > body*1.5 and close > open_:
        buy += 4; notas_buy.append("rechazo de precio por abajo")
    if upper_wick > body*1.5 and close < open_:
        sell += 4; notas_sell.append("rechazo de precio por arriba")
    if body/candle_range > 0.65 and close > open_:
        buy += 3; notas_buy.append("vela alcista con cuerpo amplio")
    elif body/candle_range > 0.65 and close < open_:
        sell += 3; notas_sell.append("vela bajista con cuerpo amplio")
    # Aviso de vela excepcional, posible agotamiento.
    if candle_range > float(r.atr)*2.2 if pd.notna(r.atr) else False:
        alertas.append("vela demasiado amplia: posible movimiento agotado")
    # Impulso reciente de 3 velas.
    move3 = close - float(d.iloc[-4].close)
    if move3 > 0:
        buy += 2; notas_buy.append("impulso corto positivo")
    elif move3 < 0:
        sell += 2; notas_sell.append("impulso corto negativo")
    return buy, sell, notas_buy, notas_sell, alertas


# ---------------- PUNTUACION DIRECCIONAL ----------------
def puntuacion_tecnica(d):
    """Evalua COMPRA y VENTA por separado; score tecnico, no probabilidad."""
    r = d.iloc[-1]
    buy = sell = 0
    nb, ns, alerts = [], [], []
    def val(k, default=np.nan):
        try: return float(r[k])
        except Exception: return default
    close = val("close")
    # Tendencia por EMAs cortas y medias.
    if val("ema9") > val("ema21"):
        buy += 8; nb.append("EMA9 sobre EMA21")
    elif val("ema9") < val("ema21"):
        sell += 8; ns.append("EMA9 bajo EMA21")
    if val("ema21") > val("ema50"):
        buy += 8; nb.append("EMA21 sobre EMA50")
    elif val("ema21") < val("ema50"):
        sell += 8; ns.append("EMA21 bajo EMA50")
    if pd.notna(val("ema200")):
        if close > val("ema200"):
            buy += 6; nb.append("precio sobre EMA200")
        elif close < val("ema200"):
            sell += 6; ns.append("precio bajo EMA200")
    # MACD momentum.
    if val("macd_hist") > 0 and val("macd") > val("macd_signal"):
        buy += 9; nb.append("MACD alcista")
    elif val("macd_hist") < 0 and val("macd") < val("macd_signal"):
        sell += 9; ns.append("MACD bajista")
    # RSI sin comprar/vender ciegamente en extremos.
    rsi = val("rsi")
    if 52 <= rsi <= 68:
        buy += 5; nb.append("RSI con fuerza compradora")
    elif 32 <= rsi <= 48:
        sell += 5; ns.append("RSI con fuerza vendedora")
    elif rsi >= 75:
        alerts.append("RSI sobrecomprado")
    elif rsi <= 25:
        alerts.append("RSI sobrevendido")
    # ADX y direccion DI.
    adx, pdi, mdi = val("adx"), val("plus_di"), val("minus_di")
    if adx >= 20:
        if pdi > mdi:
            buy += 8; nb.append("ADX confirma fuerza DI+")
        elif mdi > pdi:
            sell += 8; ns.append("ADX confirma fuerza DI-")
    elif adx < 16:
        alerts.append("ADX bajo: mercado poco tendencial")
    # Supertrend.
    if val("supertrend_dir") > 0:
        buy += 6; nb.append("Supertrend alcista")
    elif val("supertrend_dir") < 0:
        sell += 6; ns.append("Supertrend bajista")
    # Bollinger: posicion y reversa solo en extremos, no asumir por tocar banda.
    if close > val("bb_mid") and close < val("bb_high"):
        buy += 3; nb.append("precio en mitad superior Bollinger")
    elif close < val("bb_mid") and close > val("bb_low"):
        sell += 3; ns.append("precio en mitad inferior Bollinger")
    if close <= val("bb_low") and rsi < 35:
        buy += 3; nb.append("extremo inferior con RSI bajo: rebote posible")
    if close >= val("bb_high") and rsi > 65:
        sell += 3; ns.append("extremo superior con RSI alto: rechazo posible")
    # Stochastic, CCI, Williams: confirmaciones de momentum/agotamiento.
    k, st_d = val("stoch_k"), val("stoch_d")
    if k > st_d and k < 80:
        buy += 4; nb.append("Stochastic cruza/acompaÃ±a al alza")
    elif k < st_d and k > 20:
        sell += 4; ns.append("Stochastic cruza/acompaÃ±a a la baja")
    cci, will = val("cci"), val("williams")
    if cci > 50 and will > -50:
        buy += 3; nb.append("CCI y Williams favorecen compra")
    elif cci < -50 and will < -50:
        sell += 3; ns.append("CCI y Williams favorecen venta")
    # Volatilidad: penalizacion simetrica si demasiado baja/alta.
    atr_pct = val("atr")/close if close else 0
    if atr_pct < 0.00035:
        buy -= 2; sell -= 2; alerts.append("volatilidad muy baja")
    elif atr_pct > 0.006:
        buy -= 4; sell -= 4; alerts.append("volatilidad extrema: riesgo de latigazo")
    # VWAP solo si API aporta volumen real (FX normalmente no lo trae).
    if "volume" in d.columns and d["volume"].notna().sum() > 25 and (d["volume"] > 0).sum() > 25:
        try:
            vwap = VolumeWeightedAveragePrice(d["high"], d["low"], d["close"], d["volume"], window=14).volume_weighted_average_price().iloc[-1]
            if close > vwap:
                buy += 2; nb.append("precio sobre VWAP")
            elif close < vwap:
                sell += 2; ns.append("precio bajo VWAP")
        except Exception:
            pass
    structure_buy, structure_sell, structure_nb, structure_ns, structure_alerts = evaluar_estructura(d)
    buy += structure_buy; sell += structure_sell
    nb.extend(structure_nb); ns.extend(structure_ns); alerts.extend(structure_alerts)
    # Contexto lateral: favorece rechazo en extremos del rango, reduce perseguir rupturas.
    regime = detectar_regimen(d)
    if "LATERAL" in regime:
        if close <= d.iloc[-20:]["low"].min() + val("atr")*0.35:
            buy += 4; nb.append("zona baja del rango lateral")
        if close >= d.iloc[-20:]["high"].max() - val("atr")*0.35:
            sell += 4; ns.append("zona alta del rango lateral")
        # Reducir seÃ±ales de momentum excesivas en rango.
        buy = max(0, buy-2); sell = max(0, sell-2)
    return max(0, min(100, buy)), max(0, min(100, sell)), nb, ns, alerts, regime


# ---------------- MULTI-TEMPORALIDAD / RANKING ----------------
def direccion_tf(df):
    if df is None:
        return None
    d = calcular_indicadores(df)
    if d is None:
        return None
    r = d.iloc[-1]
    if r["ema9"] > r["ema21"] and r["macd_hist"] > 0 and r["plus_di"] >= r["minus_di"]:
        return "COMPRA"
    if r["ema9"] < r["ema21"] and r["macd_hist"] < 0 and r["minus_di"] >= r["plus_di"]:
        return "VENTA"
    if r["ema9"] > r["ema21"]:
        return "COMPRA"
    if r["ema9"] < r["ema21"]:
        return "VENTA"
    return None


async def analizar_par(par):
    m5 = await asyncio.to_thread(get_cached_candles, par, "5min", M5_TTL)
    d5 = calcular_indicadores(m5)
    if d5 is None:
        return None
    buy, sell, nb, ns, alerts, regime = puntuacion_tecnica(d5)
    direction = "COMPRA" if buy >= sell else "VENTA"
    base = buy if direction == "COMPRA" else sell
    opposite = sell if direction == "COMPRA" else buy
    return {"par": par, "m5": d5, "buy": buy, "sell": sell, "direction": direction,
            "base": base, "opposite": opposite, "notes_buy": nb, "notes_sell": ns,
            "alerts": alerts, "regime": regime, "score": base, "mtf": {}}

async def confirmar_mtf(item):
    par, direction = item["par"], item["direction"]
    # Actualiza temporalidades superiores con TTL amplio para evitar sobrecargar API.
    confirmations = {}
    for interval in ("15min", "30min", "1h"):
        df = await asyncio.to_thread(get_cached_candles, par, interval, HTF_TTL)
        confirmations[interval] = direccion_tf(df)
    matches = sum(v == direction for v in confirmations.values())
    opposing = sum(v is not None and v != direction for v in confirmations.values())
    # Peso MTF pequeÃ±o, para que no se sature el puntaje base.
    final = int(round(item["score"] * 0.78 + matches * 5 - opposing * 3))
    item["score_final"] = max(0, min(100, final))
    item["mtf"] = confirmations
    item["mtf_matches"] = matches
    item["mtf_opposing"] = opposing
    return item


# ---------------- FORMATO DE SENAL / HISTORIAL ----------------
def calidad(score, diferencia):
    if score >= 75 and diferencia >= 15:
        return "FUERTE"
    if score >= 60 and diferencia >= 9:
        return "MODERADA"
    return "DEBIL"


def formato_senal(item):
    direction = item["direction"]
    score = item.get("score_final", item["score"])
    diff = abs(item["buy"] - item["sell"])
    quality = calidad(score, diff)
    mtf = item.get("mtf", {})
    mtf_text = " | ".join(f"{tf}: {val or 'NEUTRAL'}" for tf, val in mtf.items()) or "pendiente"
    notas = item["notes_buy"] if direction == "COMPRA" else item["notes_sell"]
    notas = notas[:5]
    alerts = item["alerts"][:4]
    tipo = "CALL (COMPRA)" if direction == "COMPRA" else "PUT (VENTA)"
    return (
        f"ð SENAL TECNICA M5\n\n"
        f"ð± Par: {item['par']}\n"
        f"ð Direccion: {tipo}\n"
        f"â± Expiracion: 5 minutos\n"
        f"ð· Calidad: {quality}\n"
        f"ð Puntuacion tecnica: {score}/100\n"
        f"ð Compra: {item['buy']} | Venta: {item['sell']}\n"
        f"ð Mercado: {item['regime']}\n"
        f"ð§­ Confirmacion MTF: {mtf_text}\n\n"
        f"â Analisis: {', '.join(notas) if notas else 'direccion seleccionada por comparacion tecnica'}\n"
        f"â ï¸ Alertas: {', '.join(alerts) if alerts else 'sin alertas destacadas'}\n\n"
        f"â¹ï¸ Puntuacion tecnica, no representa probabilidad ni garantiza resultado."
    )

# ---------------- COMANDOS TELEGRAM (PRESERVADOS) ----------------
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("ð¤ Bot de seÃ±ales activo. Usa /senal para iniciar el anÃ¡lisis M5.")


async def estado(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("ð¢ Bot activo y conectado. Usa /senal para analizar el mercado.")


async def pares_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("ð Pares disponibles:\n" + "\n".join(pares))


async def estrategias(update: Update, context: ContextTypes.DEFAULT_TYPE):
    texto = (
        "ð§  Estrategias activas:\n"
        "â¢ Tendencia EMA 9/21/50/200\nâ¢ MACD y momentum\nâ¢ RSI, ADX y DI+/DI-\n"
        "â¢ Supertrend y ATR\nâ¢ Bollinger, Stochastic, CCI y Williams %R\n"
        "â¢ Soporte/resistencia, ruptura y rechazo\nâ¢ Barridas de liquidez (sweep)\n"
        "â¢ Price action y contexto de volatilidad\nâ¢ Confirmacion M15, M30 y H1\n"
        "â¢ Seleccion por puntuacion tecnica comparativa\n\n"
        "La puntuacion no es una probabilidad ni una garantia de ganancia."
    )
    await update.message.reply_text(texto)


async def resultados(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not historial_seÃ±ales:
        await update.message.reply_text("Todavia no hay seÃ±ales registradas.")
        return
    ultimas = historial_seÃ±ales[-10:][::-1]
    texto = "ð Ultimas seÃ±ales:\n\n"
    for s in ultimas:
        texto += f"{s['hora']} | {s['par']} | {s['direccion']} | {s['score']}/100\n"
    await update.message.reply_text(texto)


async def senal(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = await update.message.reply_text("ð Analizando los pares y comparando oportunidades...\nLa seÃ±al se enviarÃ¡ al acercarse el cierre de la vela M5.")
    ultima_senal = None
    try:
        while True:
            # Se recalcula el ranking en cada vuelta; las velas se refrescan segÃºn TTL.
            resultados_scan = await asyncio.gather(*(analizar_par(p) for p in pares), return_exceptions=True)
            candidatos = [x for x in resultados_scan if isinstance(x, dict)]
            if candidatos:
                candidatos.sort(key=lambda x: x["score"], reverse=True)
                shortlist = candidatos[:4]
                # Confirma MTF en los mejores 4; cache reduce llamadas repetidas.
                mtf_items = await asyncio.gather(*(confirmar_mtf(x) for x in shortlist), return_exceptions=True)
                validos = [x for x in mtf_items if isinstance(x, dict)]
                if validos:
                    validos.sort(key=lambda x: x.get("score_final", x["score"]), reverse=True)
                    mejor = validos[0]
                    ahora = datetime.now()
                    segundos_restantes = 300 - (ahora.minute * 60 + ahora.second) % 300
                    # Espera hasta los ultimos 20 segundos de la vela M5.
                    if segundos_restantes <= 20:
                        texto = formato_senal(mejor)
                        await update.message.reply_text(texto)
                        historial_seÃ±ales.append({
                            "hora": ahora.strftime("%H:%M:%S"), "par": mejor["par"],
                            "direccion": mejor["direction"], "score": mejor.get("score_final", mejor["score"])
                        })
                        try:
                            await msg.edit_text("â SeÃ±al enviada. Usa /senal nuevamente para otra bÃºsqueda.")
                        except Exception:
                            pass
                        return
                    # Actualiza el usuario sin saturar el chat.
                    if int(segundos_restantes) % 30 == 0:
                        try:
                            await msg.edit_text(f"ð Comparando {len(candidatos)} pares...\nâ³ PrÃ³xima seÃ±al en {segundos_restantes} segundos (ventana de 20 s antes del cierre M5).\nMejor por ahora: {mejor['par']} ({mejor['direction']}, {mejor.get('score_final', mejor['score'])}/100)")
                        except Exception:
                            pass
            await asyncio.sleep(1)
    except Exception as e:
        await update.message.reply_text(f"â ï¸ Error durante el anÃ¡lisis: {e}")


# ---------------- INICIO / DESPLIEGUE ----------------
def main():
    if not BOT_TOKEN:
        raise RuntimeError("Falta la variable BOT_TOKEN")
    if not TWELVE_DATA_API_KEY:
        raise RuntimeError("Falta la variable TWELVE_DATA_API_KEY")
    app = ApplicationBuilder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("estado", estado))
    app.add_handler(CommandHandler("pares", pares_cmd))
    app.add_handler(CommandHandler("estrategias", estrategias))
    app.add_handler(CommandHandler("resultados", resultados))
    app.add_handler(CommandHandler("senal", senal))
    threading.Thread(target=iniciar_ping, daemon=True).start()
    print("Bot iniciado")
    app.run_polling()

if __name__ == "__main__":
    main()
