import os
import time
import json
import requests
import traceback
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer

# ================= CONFIG V6.0 =================
# Читаем ОБА варианта - как в v5, это и был баг старого v6
BOT_TOKEN = os.environ.get("BOT_TOKEN") or os.environ.get("TELEGRAM_TOKEN")
CHAT_ID = os.environ.get("CHAT_ID") or os.environ.get("TELEGRAM_CHAT_ID") or os.environ.get("TELEGRAM_CHAT")
STATS_FILE = "v6_stats.json"

# --- ФИЛЬТР V6.0 РАННИЙ ПАМП ---
MIN_FDV = 20000
MAX_FDV = 150000
MIN_LIQ = 12000
MAX_LIQ = 50000
MIN_VOL_5M = 10000
MIN_GROWTH_5M = 8.0
MAX_GROWTH_5M = 35.0
MAX_GROWTH_24H = 200.0
MIN_SCORE = 12
TAKE_PROFIT = 100.0   # +100% тейк в v6.0
STOP_LOSS = -30.0     # -30% стоп в v6.0
CHECK_AFTER_MIN = 15
MAX_SIGNALS_PER_HOUR = 5
STAKE = 25  # $20-30 ставка в v6.0

# --- HTTP SERVER для Render ---
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"V6 Crypto Bot is alive")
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
    return {"total_signals": 0, "wins": 0, "losses": 0, "sideways": 0,
            "total_pnl_pct": 0.0, "signals": [],
            "started_at": datetime.now(timezone.utc).isoformat()}

def save_stats(s):
    try:
        with open(STATS_FILE, "w") as f:
            json.dump(s, f, indent=2)
    except Exception as e:
        print("Save stats error:", e, flush=True)

stats = load_stats()
sent_pairs = set()
pending = []  # сигналы ждущие проверку через 15 мин
last_hour = []

def send(msg):
    if not BOT_TOKEN or not CHAT_ID:
        print(f"NO TOKEN/CHAT: BOT={bool(BOT_TOKEN)} CHAT={bool(CHAT_ID)}", flush=True)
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
    """Скор 0-20 для v6.0 - ранний памп"""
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
        created = pair.get("pairCreatedAt", 0) or 0
        age_min = (time.time() - created/1000)/60 if created else 999
    except:
        return 0
    # Объём 5м - главный признак раннего пампа
    if vol5 >= 30000:
        score += 4
    elif vol5 >= 15000:
        score += 3
    elif vol5 >= 10000:
        score += 2
    # Рост 5м 8-35% - идеальная зона входа
    if 12 <= g5 <= 25:
        score += 4
    elif 8 <= g5 < 12:
        score += 3
    elif 25 < g5 <= 35:
        score += 2
    # Рост 1ч - подтверждение тренда
    if 15 <= g1 <= 80:
        score += 3
    elif 80 < g1 <= 150:
        score += 1
    # Ликва
    if 15000 <= liq <= 40000:
        score += 3
    elif 12000 <= liq < 15000:
        score += 2
    # FDV - ранний, ещё не раздутый
    if 30000 <= fdv <= 120000:
        score += 3
    elif 20000 <= fdv < 30000:
        score += 2
    # Покупки давят
    if sells > 0 and buys / sells >= 1.5:
        score += 2
    elif buys > sells:
        score += 1
    # Возраст - чем моложе, тем раньше вход
    if age_min <= 30:
        score += 1
    return score

def check_v6_filter(pair):
    """Фильтр v6.0 - ранний вход до пампа"""
    try:
        fdv = pair.get("fdv", 0) or 0
        liq = pair.get("liquidity", {}).get("usd", 0) or 0
        vol5 = pair.get("volume", {}).get("m5", 0) or 0
        g5 = pair.get("priceChange", {}).get("m5", 0) or 0
        g24 = pair.get("priceChange", {}).get("h24", 0) or 0
    except Exception as e:
        return False, f"Parse {e}", 0

    if not (MIN_FDV <= fdv <= MAX_FDV):
        return False, f"FDV ${fdv:,.0f} не в 20k-150k", 0
    if not (MIN_LIQ <= liq <= MAX_LIQ):
        return False, f"Ликва ${liq:,.0f} не в 12k-50k", 0
    if vol5 < MIN_VOL_5M:
        return False, f"Объём 5м ${vol5:,.0f} < 10k", 0
    if not (MIN_GROWTH_5M <= g5 <= MAX_GROWTH_5M):
        return False, f"Рост 5м {g5:.1f}% не в 8-35%", 0
    if g24 > MAX_GROWTH_24H:
        return False, f"Рост 24ч {g24:.1f}% > 200% - уже поздно", 0

    score = calc_score(pair)
    if score < MIN_SCORE:
        return False, f"Скор {score}/20 < {MIN_SCORE}", score
    return True, f"OK Скор {score}/20", score

def format_signal(pair, score):
    base = pair.get("baseToken", {}) or {}
    symbol = base.get("symbol", "?")
    addr = base.get("address", "?")
    chain = (pair.get("chainId", "?") or "?").upper()
    price = pair.get("priceUsd", "?")
    fdv = pair.get("fdv", 0) or 0
    liq = pair.get("liquidity", {}).get("usd", 0) or 0
    vol5 = pair.get("volume", {}).get("m5", 0) or 0
    g5 = pair.get("priceChange", {}).get("m5", 0) or 0
    g1 = pair.get("priceChange", {}).get("h1", 0) or 0
    g24 = pair.get("priceChange", {}).get("h24", 0) or 0
    buys = pair.get("txns", {}).get("m5", {}).get("buys", 0) or 0
    sells = pair.get("txns", {}).get("m5", {}).get("sells", 0) or 0
    created = pair.get("pairCreatedAt", 0) or 0
    age = (time.time() - created/1000)/60 if created else 0
    url = pair.get("url", "")

    msg = (
        f"🚨 <b>SIGNAL V6 | ${symbol} / {chain}</b>\n\n"
        f"💰 Цена: ${price}\n"
        f"⏱ Возраст: {age:.1f} мин\n"
        f"📊 FDV: ${fdv:,.0f} | Ликва: ${liq:,.0f}\n"
        f"📈 Объём 5м: ${vol5:,.0f} | Рост 5м: +{g5:.1f}%\n"
        f"📊 1ч: +{g1:.1f}% | 24ч: +{g24:.1f}%\n"
        f"🟢 {buys} покупок / 🔴 {sells} продаж\n"
        f"⭐ Скор: {score}/20\n\n"
        f"🎯 Тейк: +100% | 🛑 Стоп: -30%\n"
        f"💰 Ставка: ${STAKE}, макс 1 ставка за раз\n"
        f"🔗 {url}\n"
        f"<code>{addr}</code>"
    )
    return msg

def format_result(symbol, pnl, result_text):
    return (
        f"📊 <b>РЕЗУЛЬТАТ V6 | ${symbol}</b>\n"
        f"Итог: {result_text} ({pnl:+.1f}%)\n"
        f"Оценка: {CHECK_AFTER_MIN} мин"
    )

def get_stats_msg():
    total = stats.get("total_signals", 0)
    wins = stats.get("wins", 0)
    losses = stats.get("losses", 0)
    sideways = stats.get("sideways", 0)
    avg = stats.get("total_pnl_pct", 0) / total if total > 0 else 0
    winrate = (wins / total * 100) if total > 0 else 0
    msg = (
        f"📊 <b>СТАТИСТИКА V6.0</b>\n\n"
        f"Всего сигналов: {total}\n"
        f"✅ Побед: {wins} | ❌ Поражений: {losses} | ➖ Боковик: {sideways}\n"
        f"📈 Винрейт: {winrate:.1f}%\n"
        f"💰 Средний PnL: {avg:+.1f}%"
    )
    return msg

def check_pending():
    """Проверка результатов через 15 мин - как в v5"""
    global pending
    if not pending:
        return
    now = time.time()
    still = []
    for item in pending:
        if now - item["time"] < CHECK_AFTER_MIN * 60:
            still.append(item)
            continue
        try:
            r = requests.get(f"https://api.dexscreener.com/latest/dex/pairs/{item['pairAddress']}", timeout=10)
            pairs = r.json().get("pairs", [])
            if not pairs:
                still.append(item)
                continue
            price_now = float(pairs[0].get("priceUsd", 0) or 0)
            price_entry = float(item["price_entry"] or 0)
            if price_entry == 0:
                continue
            pnl = (price_now - price_entry) / price_entry * 100
            if pnl >= TAKE_PROFIT:
                res, win = "✅ ТЕЙК", "wins"
            elif pnl <= STOP_LOSS:
                res, win = "❌ СТОП", "losses"
            else:
                res, win = "➖ БОКОВИК", "sideways"
            stats[win] += 1
            stats["total_pnl_pct"] += pnl
            # обновляем запись в статистике
            for s in stats["signals"]:
                if s.get("pairAddress") == item["pairAddress"] and s.get("result") == "PENDING":
                    s["result"] = res
                    s["pnl_pct"] = round(pnl, 1)
            save_stats(stats)
            send(format_result(item["symbol"], pnl, res))
        except Exception:
            traceback.print_exc()
            still.append(item)
    pending = still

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
                ok, reason, score = check_v6_filter(pair)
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
                sym = pair.get("baseToken", {}).get("symbol", "?")
                stats["signals"].append({
                    "time": datetime.now(timezone.utc).isoformat(),
                    "symbol": sym,
                    "chain": pair.get("chainId"),
                    "score": score,
                    "price_entry": pair.get("priceUsd"),
                    "pairAddress": addr_pair,
                    "result": "PENDING",
                    "pnl_pct": 0
                })
                pending.append({
                    "time": now,
                    "pairAddress": addr_pair,
                    "symbol": sym,
                    "price_entry": pair.get("priceUsd"),
                })
                save_stats(stats)
                print(f"SIGNAL V6: {sym} score {score}", flush=True)
        except Exception:
            traceback.print_exc()

if __name__ == "__main__":
    print(f"Starting V6... BOT={bool(BOT_TOKEN)} CHAT={bool(CHAT_ID)}", flush=True)
    send(
        "✅ <b>V6.0 Early Pump Hunter запущен</b>\n"
        "Фильтр: FDV 20k-150k | Ликва 12k-50k | Объём 5м от 10k | Рост 5м 8-35% | 24ч макс +200%\n"
        "Тейк +100% | Стоп -30% | Ставка $25\n"
        "Команды: /stats"
    )
    print(get_stats_msg(), flush=True)
    while True:
        try:
            scan()
            check_pending()
        except Exception:
            traceback.print_exc()
        time.sleep(60)
