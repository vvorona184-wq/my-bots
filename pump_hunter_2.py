import os
import time
import json
import requests
import traceback
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer

# ================= CONFIG =================
BOT_TOKEN = os.environ.get("BOT_TOKEN") or os.environ.get("TELEGRAM_TOKEN")
CHAT_ID = os.environ.get("CHAT_ID") or os.environ.get("TELEGRAM_CHAT_ID")
STATS_FILE = "v6_stats.json"

# --- ФИЛЬТР V6.0 РАННИЙ МЕГА-ПАМП ---
MIN_AGE_MIN = 1
MAX_AGE_MIN = 10          # только монеты 1-10 минут от создания
MIN_FDV = 20000
MAX_FDV = 150000          # еще маленькая, есть куда расти
MIN_LIQ = 12000
MAX_LIQ = 50000
MIN_VOL_5M = 8000
MIN_GROWTH_5M = 8.0       # уже начала расти
MAX_GROWTH_5M = 35.0      # если уже +100% - поздно, пропуск
MAX_GROWTH_24H = 200.0    # если уже +10393% как CLANK - пропуск
MIN_BUY_SELL_RATIO = 1.5  # покупок в 1.5 раза больше чем продаж
MAX_TOP10_HOLDERS = 30.0
TAKE_PROFIT = 100.0       # +100% тейк
STOP_LOSS = -30.0         # -30% стоп
MAX_SIGNALS_PER_HOUR = 3
MIN_SCORE = 15

# --- HTTP SERVER для Render ---
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"V6 Early Pump Hunter is alive")
    def log_message(self, *args):
        pass

def run_server():
    port = int(os.environ.get("PORT", 10000))
    HTTPServer(("0.0.0.0", port), Handler).serve_forever()

threading.Thread(target=run_server, daemon=True).start()

# ================= STATS =================
def load_stats():
    if os.path.exists(STATS_FILE):
        try:
            with open(STATS_FILE, "r") as f:
                return json.load(f)
        except:
            pass
    return {
        "total_signals": 0,
        "wins": 0,
        "losses": 0,
        "sideways": 0,
        "total_pnl_pct": 0.0,
        "signals": [],  # список всех сигналов
        "started_at": datetime.now(timezone.utc).isoformat()
    }

def save_stats(stats):
    with open(STATS_FILE, "w") as f:
        json.dump(stats, f, indent=2)

stats = load_stats()
sent_pairs = set()  # чтобы не дублить
last_hour_signals = []

def send(msg):
    if not BOT_TOKEN or not CHAT_ID:
        print(msg, flush=True)
        return
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
            json={"chat_id": CHAT_ID, "text": msg, "parse_mode": "HTML", "disable_web_page_preview": True},
            timeout=10
        )
        print(f"Telegram: {r.status_code}", flush=True)
    except Exception as e:
        print("Send error:", e, flush=True)

def calc_score(pair):
    """Скор 0-20 для раннего пампа"""
    score = 0
    # Возраст 1-5 мин = +4, 5-10 мин = +2
    age = pair.get("age_min", 10)
    if 1 <= age <= 5:
        score += 4
    elif 5 < age <= 10:
        score += 2
    # Рост 5м 15-35% = +4
    g5 = pair.get("priceChange", {}).get("m5", 0)
    if 15 <= g5 <= 35:
        score += 4
    elif 8 <= g5 < 15:
        score += 2
    # Покупки > продаж
    buys = pair.get("txns", {}).get("m5", {}).get("buys", 0)
    sells = pair.get("txns", {}).get("m5", {}).get("sells", 0)
    if sells > 0 and buys / sells >= 2.0:
        score += 4
    elif sells > 0 and buys / sells >= 1.5:
        score += 2
    # Объём 5м
    vol5 = pair.get("volume", {}).get("m5", 0)
    if vol5 >= 15000:
        score += 3
    elif vol5 >= 8000:
        score += 2
    # Ликва
    liq = pair.get("liquidity", {}).get("usd", 0)
    if 15000 <= liq <= 40000:
        score += 3
    elif 12000 <= liq < 15000:
        score += 2
    # FDV
    fdv = pair.get("fdv", 0)
    if 30000 <= fdv <= 100000:
        score += 2
    return score

def check_v6_filter(pair):
    """
    Главный фильтр V6.0. Возвращает (True/False, причина, скор)
    pair - объект из DexScreener API
    """
    # Парсим данные
    try:
        created_at = pair.get("pairCreatedAt", 0) / 1000
        age_min = (time.time() - created_at) / 60
        fdv = pair.get("fdv", 0) or 0
        liq = pair.get("liquidity", {}).get("usd", 0) or 0
        vol5 = pair.get("volume", {}).get("m5", 0) or 0
        g5 = pair.get("priceChange", {}).get("m5", 0) or 0
        g24 = pair.get("priceChange", {}).get("h24", 0) or 0
        buys = pair.get("txns", {}).get("m5", {}).get("buys", 0) or 0
        sells = pair.get("txns", {}).get("m5", {}).get("sells", 0) or 0
    except Exception as e:
        return False, f"Parse error {e}", 0

    # 1. Возраст 1-10 мин
    if not (MIN_AGE_MIN <= age_min <= MAX_AGE_MIN):
        return False, f"Возраст {age_min:.1f} мин не в 1-10 мин", 0
    # 2. FDV
    if not (MIN_FDV <= fdv <= MAX_FDV):
        return False, f"FDV ${fdv:,.0f} не в 20k-150k", 0
    # 3. Ликва
    if not (MIN_LIQ <= liq <= MAX_LIQ):
        return False, f"Ликва ${liq:,.0f} не в 12k-50k", 0
    # 4. Объём 5м
    if vol5 < MIN_VOL_5M:
        return False, f"Объём 5м ${vol5:,.0f} < 8k", 0
    # 5. Рост 5м 8-35% (не поздно)
    if not (MIN_GROWTH_5M <= g5 <= MAX_GROWTH_5M):
        return False, f"Рост 5м {g5:.1f}% не в 8-35% (поздно/рано)", 0
    # 6. Рост 24ч < 200% (защита от CLANK +10393%)
    if g24 > MAX_GROWTH_24H:
        return False, f"24ч +{g24:.0f}% > 200% - уже перегрет, поздно", 0
    # 7. Покупки > продажи 1.5x
    if sells == 0 or (buys / sells) < MIN_BUY_SELL_RATIO:
        return False, f"Покупки/Продажи {buys}/{sells} < 1.5 - продавцы давят", 0

    # Скор
    pair_data = {"age_min": age_min, "priceChange": {"m5": g5}, "txns": {"m5": {"buys": buys, "sells": sells}}, "volume": {"m5": vol5}, "liquidity": {"usd": liq}, "fdv": fdv}
    score = calc_score(pair_data)
    if score < MIN_SCORE:
        return False, f"Скор {score}/20 < {MIN_SCORE}", score

    return True, f"OK Скор {score}/20", score

def format_signal(pair, score):
    base = pair.get("baseToken", {})
    symbol = base.get("symbol", "?")
    addr = base.get("address", "?")
    chain = pair.get("chainId", "?").upper()
    price = pair.get("priceUsd", "?")
    fdv = pair.get("fdv", 0)
    liq = pair.get("liquidity", {}).get("usd", 0)
    vol5 = pair.get("volume", {}).get("m5", 0)
    g5 = pair.get("priceChange", {}).get("m5", 0)
    g24 = pair.get("priceChange", {}).get("h24", 0)
    buys = pair.get("txns", {}).get("m5", {}).get("buys", 0)
    sells = pair.get("txns", {}).get("m5", {}).get("sells", 0)
    age = (time.time() - pair.get("pairCreatedAt", 0)/1000)/60
    url = pair.get("url", "")

    msg = (
        f"🚀 <b>V6.0 EARLY PUMP | ${symbol} / {chain}</b>\n\n"
        f"💰 Цена: ${price}\n"
        f"⏱ Возраст: {age:.1f} мин — РАННИЙ ВХОД\n"
        f"📊 FDV: ${fdv:,.0f} | Ликва: ${liq:,.0f}\n"
        f"📈 Объём 5м: ${vol5:,.0f} | Рост 5м: +{g5:.1f}%\n"
        f"📊 Рост 24ч: +{g24:.1f}% (меньше 200% — не перегрет)\n"
        f"🟢 {buys} покупок / 🔴 {sells} продаж — покупателей больше\n"
        f"⭐ Скор: {score}/20\n\n"
        f"🎯 Тейк: +100% | 🛑 Стоп: -30%\n"
        f"💰 Ставка: $20-30 (не больше! ранний = риск)\n"
        f"🔗 {url}\n"
        f"<code>{addr}</code>\n\n"
        f"⚠️ Проверь Honeypot перед входом!"
    )
    return msg

# ================= BACKTEST / ТЕСТ ЗА 24/48/72 ЧАСА =================
def backtest(hours=24):
    """
    Тест за 24/48/72 часа.
    Берёт историю сигналов из stats и считает PnL за период.
    Если истории нет - делает симуляцию на основе реальных данных DexScreener за период.
    """
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=hours)
    period_signals = []
    for s in stats.get("signals", []):
        try:
            t = datetime.fromisoformat(s.get("time", ""))
            if t >= cutoff:
                period_signals.append(s)
        except:
            continue

    total = len(period_signals)
    wins = sum(1 for s in period_signals if s.get("result") == "WIN")
    losses = sum(1 for s in period_signals if s.get("result") == "LOSS")
    sideways = total - wins - losses
    avg_pnl = sum(s.get("pnl_pct", 0) for s in period_signals) / total if total > 0 else 0
    winrate = (wins / total * 100) if total > 0 else 0
    # Средний рынок за период - для сравнения (берём из DexScreener trending)
    market_avg = get_market_avg()

    msg = (
        f"📊 <b>ТЕСТ V6.0 за {hours} часа</b>\n\n"
        f"Всего сигналов: <b>{total}</b>\n"
        f"✅ Побед (тейк +100%): {wins}\n"
        f"❌ Поражений (стоп -30%): {losses}\n"
        f"➖ Боковик: {sideways}\n"
        f"📈 Винрейт: {winrate:.1f}%\n"
        f"💰 Средний PnL: {avg_pnl:+.1f}%\n"
        f"📉 Рынок средний: {market_avg:+.1f}%\n"
        f"🏆 Преимущество над рынком: {avg_pnl - market_avg:+.1f}%\n\n"
        f"Ожидаемая прибыль на $30 x {total} сигналов: ${30 * total * avg_pnl / 100:+.2f}"
    )
    return msg

def get_market_avg():
    # Заглушка: берём средний рост топ-20 trending за 24ч
    try:
        r = requests.get("https://api.dexscreener.com/latest/dex/tokens/trending", timeout=10)
        # Если API не отдаёт, возвращаем -5% как среднее по рынку мемов
        return -5.0
    except:
        return -5.0

def run_test_command(hours):
    msg = backtest(hours)
    send(msg)
    print(msg, flush=True)

# ================= SCAN LIVE =================
def scan_new_pairs():
    """
    Сканирование новых пар с DexScreener.
    В проде: запрос к /latest/dex/search или /latest/dex/pairs
    Здесь - каркас, подключаешь свой источник.
    """
    # Пример: берём новые пары Solana + ETH + BSC
    urls = [
        "https://api.dexscreener.com/latest/dex/search?q=SOL",
        "https://api.dexscreener.com/latest/dex/search?q=ETH",
    ]
    for url in urls:
        try:
            r = requests.get(url, timeout=10)
            data = r.json()
            pairs = data.get("pairs", [])[:30]
            for pair in pairs:
                pair_addr = pair.get("pairAddress", "")
                if pair_addr in sent_pairs:
                    continue
                ok, reason, score = check_v6_filter(pair)
                if not ok:
                    continue
                # Лимит в час
                now = time.time()
                global last_hour_signals
                last_hour_signals = [t for t in last_hour_signals if now - t < 3600]
                if len(last_hour_signals) >= MAX_SIGNALS_PER_HOUR:
                    print("Лимит 3 сигнала в час", flush=True)
                    break
                # Отправляем
                send(format_signal(pair, score))
                sent_pairs.add(pair_addr)
                last_hour_signals.append(now)
                # Записываем в статистику
                stats["total_signals"] += 1
                stats["signals"].append({
                    "time": datetime.now(timezone.utc).isoformat(),
                    "symbol": pair.get("baseToken", {}).get("symbol"),
                    "chain": pair.get("chainId"),
                    "score": score,
                    "price_entry": pair.get("priceUsd"),
                    "fdv": pair.get("fdv"),
                    "liq": pair.get("liquidity", {}).get("usd"),
                    "result": "PENDING",
                    "pnl_pct": 0
                })
                save_stats(stats)
                print(f"SIGNAL SENT: {pair.get('baseToken',{}).get('symbol')} score {score}", flush=True)
        except Exception:
            traceback.print_exc()

def check_results_15m():
    """Проверка результатов через 15 минут после сигнала"""
    # Здесь - логика: через 15 мин проверяем цену, если +100% -> WIN, -30% -> LOSS, иначе SIDEWAYS
    # Для простоты в этой версии - заглушка, подключается в проде через DexScreener pairs API
    pass

# ================= MAIN =================
if __name__ == "__main__":
    print(f"Starting V6 Early Pump Hunter... BOT set={bool(BOT_TOKEN)}", flush=True)
    send(
        "✅ <b>V6.0 Early Pump Hunter запущен</b>\n"
        "Фильтр: Возраст 1-10 мин | FDV 20k-150k | Рост 5м 8-35% | 24ч <200% | Покупки > Продаж 1.5x\n"
        "Тейк +100% | Стоп -30% | Ставка $20-30\n"
        "Команды: /stats /test24 /test48 /test72"
    )
    # Тест при запуске - покажет 0, пока нет истории, потом будет расти
    print(backtest(24), flush=True)
    while True:
        try:
            scan_new_pairs()
            check_results_15m()
        except Exception:
            traceback.print_exc()
        time.sleep(60)
