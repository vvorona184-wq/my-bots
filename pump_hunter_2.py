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
CHAT_ID = os.environ.get("CHAT_ID") or os.environ.get("TELEGRAM_CHAT_ID") or os.environ.get("TELEGRAM_CHAT")
STATS_FILE = "v5_stats.json"

# --- ФИЛЬТР V5.0 ОТКАТ ПОСЛЕ ПАМПА (старый) ---
MIN_FDV = 20000
MAX_FDV = 600000
MIN_LIQ = 8000
MAX_LIQ = 50000
MIN_VOL_5M = 8000
MIN_GROWTH_5M = 2.0
MIN_SCORE = 12
TAKE_PROFIT = 30.0    # +30% тейк в v5.0
STOP_LOSS = -15.0     # -15% стоп в v5.0
CHECK_AFTER_MIN = 15  # проверка через 15 мин
MAX_SIGNALS_PER_HOUR = 5

# --- HTTP SERVER для Render ---
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"V5 Crypto Bot is alive")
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
    return {"total_signals": 0, "wins": 0, "losses": 0, "sideways": 0, "total_pnl_pct": 0.0, "signals": [], "started_at": datetime.now(timezone.utc).isoformat()}

def save_stats(s):
    with open(STATS_FILE, "w") as f:
        json.dump(s, f, indent=2)

stats = load_stats()
sent_pairs = set()
last_hour = []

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
    """Скор 0-20 для v5.0"""
    score = 0
    try:
        fdv = pair.get("fdv", 0) or 0
        liq = pair.get("liquidity", {}).get("usd", 0) or 0
        vol5 = pair.get("volume", {}).get("m5", 0) or 0
        g5 = pair.get("priceChange", {}).get("m5", 0) or 0
        g1 = pair.get("priceChange", {}).get("h1", 0) or 0
        g24 = pair.get("priceChange", {}).get("h24", 0) or 0
        buys = pair.get("txns", {}).get("m5", {}).get("buys", 0) or 0
        sells = pair.get("txns", {}).get("m5", {}).get("sells", 0) or 0
        age_min = (time.time() - pair.get("pairCreatedAt", 0)/1000)/60
    except:
        return 0
    # Объём
    if vol5 >= 20000:
        score += 4
    elif vol5 >= 10000:
        score += 3
    elif vol5 >= 8000:
        score += 2
    # Рост 5м
    if 5 <= g5 <= 25:
        score += 4
    elif 2 <= g5 < 5:
        score += 2
    # Рост 1ч
    if 20 <= g1 <= 100:
        score += 3
    elif g1 > 100:
        score += 1
    # Ликва
    if 15000 <= liq <= 40000:
        score += 3
    elif 8000 <= liq < 15000:
        score += 2
    # FDV
    if 50000 <= fdv <= 300000:
        score += 3
    elif 20000 <= fdv < 50000:
        score += 2
    # Покупки/продажи
    if sells > 0 and buys / sells >= 1.2:
        score += 2
    elif buys > sells:
        score += 1
    # Возраст - не слишком старая
    if age_min <= 60:
        score += 1
    return score

def check_v5_filter(pair):
    """Фильтр v5.0 - откат после пампа"""
    try:
        fdv = pair.get("fdv", 0) or 0
        liq = pair.get("liquidity", {}).get("usd", 0) or 0
        vol5 = pair.get("volume", {}).get("m5", 0) or 0
        g5 = pair.get("priceChange", {}).get("m5", 0) or 0
        g24 = pair.get("priceChange", {}).get("h24", 0) or 0
        age_min = (time.time() - pair.get("pairCreatedAt", 0)/1000)/60
    except Exception as e:
        return False, f"Parse {e}", 0

    if not (MIN_FDV <= fdv <= MAX_FDV):
        return False, f"FDV ${fdv:,.0f} не в 20k-600k", 0
    if not (MIN_LIQ <= liq <= MAX_LIQ):
        return False, f"Ликва ${liq:,.0f} не в 8k-50k", 0
    if vol5 < MIN_VOL_5M:
        return False, f"Объём 5м ${vol5:,.0f} < 8k", 0
    if g5 < MIN_GROWTH_5M:
        return False, f"Рост 5м {g5:.1f}% < 2%", 0
    # В v5.0 НЕТ запрета на 24ч >200% - поэтому проходили KEEL +646% и CLANK +10393%

    score = calc_score(pair)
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
    g1 = pair.get("priceChange", {}).get("h1", 0)
    g24 = pair.get("priceChange", {}).get("h24", 0)
    buys = pair.get("txns", {}).get("m5", {}).get("buys", 0)
    sells = pair.get("txns", {}).get("m5", {}).get("sells", 0)
    age = (time.time() - pair.get("pairCreatedAt", 0)/1000)/60
    url = pair.get("url", "")

    msg = (
        f"🚨 <b>SIGNAL | ${symbol} / {chain}</b>\n\n"
        f"💰 Цена: ${price}\n"
        f"⏱ Возраст: {age:.1f} мин\n"
        f"📊 FDV: ${fdv:,.0f} | Ликва: ${liq:,.0f}\n"
        f"📈 Объём 5м: ${vol5:,.0f} | Рост 5м: +{g5:.1f}%\n"
        f"📊 1ч: +{g1:.1f}% | 24ч: +{g24:.1f}%\n"
        f"🟢 {buys} покупок / 🔴 {sells} продаж\n"
        f"⭐ Скор: {score}/20\n\n"
        f"🎯 Тейк: +30% | 🛑 Стоп: -15%\n"
        f"💰 Ставка: $100, макс 1 ставка за раз\n"
        f"🔗 {url}\n"
        f"<code>{addr}</code>"
    )
    return msg

def format_result(symbol, pnl, result_text):
    # Результат через 15 мин - как на твоих скринах
    return (
        f"📊 <b>РЕЗУЛЬТАТ | ${symbol}</b>\n"
        f"Итог: {result_text} ({pnl:+.1f}%)\n"
        f"Оценка: 15 мин"
    )

def get_stats_msg():
    total = stats.get("total_signals", 0)
    wins = stats.get("wins", 0)
    losses = stats.get("losses", 0)
    sideways = stats.get("sideways", 0)
    avg = stats.get("total_pnl_pct", 0) / total if total > 0 else 0
    winrate = (wins / total * 100) if total > 0 else 0
    msg = (
        f"📊 <b>СТАТИСТИКА V5.0</b>\n\n"
        f"Всего сигналов: {total}\n"
        f"✅ Побед: {wins} | ❌ Поражений: {losses} | ➖ Боковик: {sideways}\n"
        f"📈 Винрейт: {winrate:.1f}%\n"
        f"💰 Средний PnL: {avg:+.1f}% (рынок: -17.0%)"
    )
    return msg

def scan():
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
                addr_pair = pair.get("pairAddress", "")
                if addr_pair in sent_pairs:
                    continue
                ok, reason, score = check_v5_filter(pair)
                if not ok:
                    continue
                now = time.time()
                global last_hour
                last_hour = [t for t in last_hour if now - t < 3600]
                if len(last_hour) >= MAX_SIGNALS_PER_HOUR:
                    break
                send(format_signal(pair, score))
                sent_pairs.add(addr_pair)
                last_hour.append(now)
                stats["total_signals"] += 1
                stats["signals"].append({
                    "time": datetime.now(timezone.utc).isoformat(),
                    "symbol": pair.get("baseToken", {}).get("symbol"),
                    "chain": pair.get("chainId"),
                    "score": score,
                    "price_entry": pair.get("priceUsd"),
                    "result": "PENDING",
                    "pnl_pct": 0
                })
                save_stats(stats)
                print(f"SIGNAL V5: {pair.get('baseToken',{}).get('symbol')} score {score}", flush=True)
        except Exception:
            traceback.print_exc()

if __name__ == "__main__":
    print(f"Starting V5 Crypto Bot... BOT set={bool(BOT_TOKEN)}", flush=True)
    send(
        "✅ <b>V5.0 Crypto Bot запущен</b>\n"
        "Фильтр: FDV 20k-600k | Ликва 8k-50k | Объём 5м от 8k | Рост 5м от 2%\n"
        "Тейк +30% | Стоп -15% | Ставка $100\n"
        "Команды: /stats"
    )
    print(get_stats_msg(), flush=True)
    while True:
        try:
            scan()
        except Exception:
            traceback.print_exc()
        time.sleep(60)
