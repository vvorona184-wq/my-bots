import os
import time
import json
import requests
import traceback
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer

# === ТОЧНО КАК В V5 - ЧИТАЕМ ОБА ВАРИАНТА ===
BOT_TOKEN = os.environ.get("BOT_TOKEN") or os.environ.get("TELEGRAM_TOKEN")
CHAT_ID = os.environ.get("CHAT_ID") or os.environ.get("TELEGRAM_CHAT_ID") or os.environ.get("TELEGRAM_CHAT")

MIN_FDV = 20000
MAX_FDV = 150000
MIN_LIQ = 12000
MAX_LIQ = 50000
MIN_VOL_5M = 10000
MIN_SCORE = 12

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"V6 alive")
    def log_message(self, *args):
        pass

def run_server():
    port = int(os.environ.get("PORT", 10000))
    HTTPServer(("0.0.0.0", port), Handler).serve_forever()

threading.Thread(target=run_server, daemon=True).start()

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
    try:
        fdv = pair.get("fdv", 0) or 0
        liq = pair.get("liquidity", {}).get("usd", 0) or 0
        vol5 = pair.get("volume", {}).get("m5", 0) or 0
        g5 = pair.get("priceChange", {}).get("m5", 0) or 0
        g1 = pair.get("priceChange", {}).get("h1", 0) or 0
        buys = pair.get("txns", {}).get("m5", {}).get("buys", 0) or 0
        sells = pair.get("txns", {}).get("m5", {}).get("sells", 0) or 0
    except:
        return 0
    score = 0
    if vol5 >= 20000: score += 4
    elif vol5 >= 10000: score += 3
    if 8 <= g5 <= 35: score += 4
    elif 5 <= g5 < 8: score += 2
    if 15 <= g1 <= 80: score += 3
    if 15000 <= liq <= 40000: score += 3
    elif 12000 <= liq < 15000: score += 2
    if 30000 <= fdv <= 120000: score += 3
    if sells > 0 and buys / sells >= 1.3: score += 2
    elif buys > sells: score += 1
    return score

def check_filter(pair):
    try:
        fdv = pair.get("fdv", 0) or 0
        liq = pair.get("liquidity", {}).get("usd", 0) or 0
        vol5 = pair.get("volume", {}).get("m5", 0) or 0
        g5 = pair.get("priceChange", {}).get("m5", 0) or 0
        g24 = pair.get("priceChange", {}).get("h24", 0) or 0
    except:
        return False, 0
    if not (MIN_FDV <= fdv <= MAX_FDV): return False, 0
    if not (MIN_LIQ <= liq <= MAX_LIQ): return False, 0
    if vol5 < MIN_VOL_5M: return False, 0
    if not (8 <= g5 <= 35): return False, 0
    if g24 > 200: return False, 0
    score = calc_score(pair)
    if score < MIN_SCORE: return False, score
    return True, score

def scan():
    sent = set()
    try:
        r = requests.get("https://api.dexscreener.com/latest/dex/search?q=SOL", timeout=10)
        pairs = r.json().get("pairs", [])[:30]
        for pair in pairs:
            if pair.get("pairAddress") in sent: continue
            ok, score = check_filter(pair)
            if not ok: continue
            sym = pair.get("baseToken", {}).get("symbol", "?")
            send(f"🚨 <b>SIGNAL V6 | ${sym}</b>\n⭐ Скор: {score}/20\n💰 Цена: ${pair.get('priceUsd')}\n📊 FDV: ${pair.get('fdv',0):,.0f}\n🔗 {pair.get('url','')}")
            sent.add(pair.get("pairAddress"))
    except Exception:
        traceback.print_exc()

if __name__ == "__main__":
    print(f"Starting V6... BOT={bool(BOT_TOKEN)} CHAT={bool(CHAT_ID)}", flush=True)
    send("✅ <b>V6.0 Early Pump Hunter запущен</b>\nФильтр: FDV 20k-150k | Ликва 12k-50k | Рост 5м 8-35% | 24ч макс +200%")
    while True:
        try:
            scan()
        except Exception:
            traceback.print_exc()
        time.sleep(60)
