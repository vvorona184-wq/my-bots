import os
import time
import requests
import logging
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from datetime import datetime, timezone

# ===== НАСТРОЙКИ =====
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "") or os.environ.get("TOKEN", "") or os.environ.get("BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "") or os.environ.get("CHAT_ID", "") or os.environ.get("CHATID", "")

SCAN_INTERVAL = 600  # 10 минут
VERSION = "v3.3-DEXSCREENER"

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(message)s")
log = logging.getLogger("pump-hunter")

# ===== ФЕЙКОВЫЙ ВЕБ-СЕРВЕР ДЛЯ RENDER =====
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
        log.info(f"Keepalive сервер на порту {port}")
        server.serve_forever()
    except Exception as e:
        log.info(f"Keepalive ошибка: {e}")

threading.Thread(target=start_keepalive, daemon=True).start()

def send_telegram(text):
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        log.info(f"TELEGRAM: нет токена")
        return
    try:
        url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
        r = requests.post(url, json={
            "chat_id": TELEGRAM_CHAT_ID,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True
        }, timeout=15)
        log.info(f"TELEGRAM: отправка -> {r.status_code}")
    except Exception as e:
        log.info(f"TELEGRAM: ошибка {e}")

def get_new_tokens():
    # DexScreener - последние токены с профилем (новые)
    url = "https://api.dexscreener.com/token-profiles/latest/v1"
    try:
        r = requests.get(url, timeout=20)
        if r.status_code != 200:
            log.info(f"DexScreener profiles: HTTP {r.status_code}")
            return []
        return r.json()[:20]
    except Exception as e:
        log.info(f"DexScreener ошибка: {e}")
        return []

def get_pair_data(token_address):
    # Берем данные по паре для токена
    url = f"https://api.dexscreener.com/latest/dex/tokens/{token_address}"
    try:
        r = requests.get(url, timeout=20)
        if r.status_code != 200:
            return None
        pairs = r.json().get("pairs", [])
        if not pairs:
            return None
        # Берем пару с самой большой ликвидностью
        pairs = sorted(pairs, key=lambda x: float(x.get("liquidity", {}).get("usd") or 0), reverse=True)
        return pairs[0]
    except Exception as e:
        return None

def scan_once():
    tokens = get_new_tokens()
    if not tokens:
        log.info("Нет новых токенов от DexScreener")
        return
    log.info(f"DexScreener: {len(tokens)} новых токенов")
    for t in tokens:
        addr = t.get("tokenAddress", "")
        if not addr:
            continue
        pair = get_pair_data(addr)
        if not pair:
            continue
        try:
            name = f"{pair.get('baseToken', {}).get('symbol','?')} / {pair.get('quoteToken', {}).get('symbol','')}"
            liq = float(pair.get("liquidity", {}).get("usd") or 0)
            vol_h1 = float(pair.get("volume", {}).get("h1") or 0)
            vol_5m = float(pair.get("volume", {}).get("m5") or vol_h1 / 12.0)
            chg_5m = float(pair.get("priceChange", {}).get("m5") or 0)
            chg_h1 = float(pair.get("priceChange", {}).get("h1") or 0)
            tx = pair.get("txns", {})
            buys_m5 = int(tx.get("m5", {}).get("buys") or 0)
            sells_m5 = int(tx.get("m5", {}).get("sells") or 0)
            chain = pair.get("chainId", "solana")
            pair_addr = pair.get("pairAddress", "")
            url = pair.get("url", "")

            score = 0
            if liq >= 5000: score += 2
            if liq >= 20000: score += 1
            if vol_5m >= 500: score += 2
            if vol_5m >= 5000: score += 1
            if buys_m5 >= 3: score += 2
            if buys_m5 > sells_m5: score += 1
            if 1 <= chg_5m <= 80: score += 2
            if chg_h1 > 0: score += 1

            is_pump = score >= 5 and liq >= 5000 and vol_5m >= 500 and buys_m5 >= 3

            log.info(f"CHECK {name} score={score}/12 liq=${liq:.0f} vol5m=${vol_5m:.0f} chg5m={chg_5m:.1f}% buys={buys_m5}/{sells_m5} pump={is_pump}")

            if is_pump:
                msg = (
                    f"🚀 <b>ТЕСТОВЫЙ СИГНАЛ {VERSION}</b>\n\n"
                    f"🪙 <b>{name}</b>\n"
                    f"🌐 Сеть: {chain}\n"
                    f"⭐ Скор: {score}/12\n"
                    f"💧 Ликвидность: ${liq:,.0f}\n"
                    f"📊 Объем 5м: ${vol_5m:,.0f}\n"
                    f"📈 Рост 5м: {chg_5m:.1f}%\n"
                    f"📈 Рост 1ч: {chg_h1:.1f}%\n"
                    f"🟢 Покупки 5м: {buys_m5} / Продажи: {sells_m5}\n\n"
                    f"🔗 <a href='{url}'>Открыть на DexScreener</a>"
                )
                send_telegram(msg)
                log.info(f"SENT {name}")
                time.sleep(1)
        except Exception as e:
            log.info(f"Ошибка разбора {addr}: {e}")
        time.sleep(1)  # пауза чтобы не словить 429

def main():
    log.info(f"ЗАПУЩЕН! {VERSION}")
    log.info(f"TOKEN: {'есть' if TELEGRAM_TOKEN else 'НЕТ'} | CHAT_ID: {'есть' if TELEGRAM_CHAT_ID else 'НЕТ'}")
    send_telegram(f"🤖 <b>ЗАПУЩЕН! {VERSION}</b>\n🌐 Источник: DexScreener\n⏱ Интервал: {SCAN_INTERVAL//60} мин\n🧪 Режим: ТЕСТОВЫЙ ФИЛЬТР")
    while True:
        try:
            now = datetime.now(timezone.utc).strftime("%H:%M:%S")
            log.info(f"=== СКАН {now} ===")
            scan_once()
        except Exception as e:
            log.info(f"Ошибка скана: {e}")
        log.info(f"Сон {SCAN_INTERVAL//60} мин...")
        time.sleep(SCAN_INTERVAL)

if __name__ == "__main__":
    main()
