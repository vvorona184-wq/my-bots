import os
import time
import json
import requests
import logging
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from datetime import datetime, timezone

TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "") or os.environ.get("TOKEN", "") or os.environ.get("BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "") or os.environ.get("CHAT_ID", "") or os.environ.get("CHATID", "")
SCAN_INTERVAL = 300
VERSION = "v4.7.3"
logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(message)s")
log = logging.getLogger("pump-hunter")
ALLOWED_CHAINS = {"solana", "base", "bsc", "ethereum", "arbitrum", "polygon"}
SENT_FILE = "sent_tokens.json"

def load_sent():
    try:
        if os.path.exists(SENT_FILE):
            with open(SENT_FILE, "r") as f:
                data = json.load(f)
                now = time.time()
                return {k: v for k, v in data.items() if now - v < 12 * 3600}
    except Exception:
        pass
    return {}

def save_sent():
    try:
        with open(SENT_FILE, "w") as f:
            json.dump(sent_tokens, f)
    except Exception:
        pass

sent_tokens = load_sent()
log.info(f"Загружено отправленных токенов из файла: {len(sent_tokens)}")
tracked = {}
stats = {"total": 0, "win": 0, "loss": 0, "draw": 0, "total_pnl": 0.0}
_backtest_sent = False

def already_sent(addr):
    return addr in sent_tokens and time.time() - sent_tokens[addr] < 12 * 3600

def mark_sent(addr):
    sent_tokens[addr] = time.time()
    now = time.time()
    for k in list(sent_tokens.keys()):
        if now - sent_tokens[k] > 24 * 3600:
            del sent_tokens[k]
    save_sent()

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-type", "text/plain")
        self.end_headers()
        self.wfile.write(b"Bot is alive")
    def log_message(self, format, *args):
        return

def start_keepalive():
    port = int(os.environ.get("PORT", 10000))
    try:
        server = HTTPServer(("0.0.0.0", port), Handler)
        server.serve_forever()
    except Exception as e:
        log.info(f"Keepalive ошибка: {e}")

threading.Thread(target=start_keepalive, daemon=True).start()

def send_telegram(text):
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        return
    try:
        url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
        r = requests.post(url, json={"chat_id": TELEGRAM_CHAT_ID, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True}, timeout=15)
        log.info(f"TELEGRAM: {r.status_code}")
    except Exception as e:
        log.info(f"TELEGRAM: {e}")

def get_new_tokens_balanced():
    url = "https://api.dexscreener.com/token-profiles/latest/v1"
    try:
        r = requests.get(url, timeout=20)
        if r.status_code != 200:
            return []
        all_tokens = r.json()
        all_tokens = [t for t in all_tokens if (t.get("chainId") or "").lower() in ALLOWED_CHAINS]
        log.info(f"DexScreener после фильтра сетей: {len(all_tokens)}")
        by_chain = {"solana": [], "base": [], "bsc": [], "ethereum": [], "arbitrum": [], "polygon": []}
        for t in all_tokens:
            chain = (t.get("chainId") or "").lower()
            if chain in by_chain:
                by_chain[chain].append(t)
        result = []
        result += by_chain["solana"][:15]
        result += by_chain["base"][:12]
        result += by_chain["bsc"][:12]
        result += by_chain["ethereum"][:6]
        result += by_chain["arbitrum"][:5]
        result += by_chain["polygon"][:5]
        return result
    except Exception as e:
        log.info(f"DexScreener ошибка: {e}")
        return []

def get_pair_data(token_address):
    url = f"https://api.dexscreener.com/latest
