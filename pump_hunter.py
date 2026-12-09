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

NETWORKS = ["solana"]
SCAN_INTERVAL = 600  # 10 минут
VERSION = "v3.2-KEEPALIVE"

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(message)s")
log = logging.getLogger("pump-hunter")

# ===== ФЕЙКОВЫЙ ВЕБ-СЕРВЕР ДЛЯ RENDER =====
# Render Web Service требует открытый порт, иначе убивает через 15 мин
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

# Запускаем сервер в фоне, чтобы не мешал боту
threading.Thread(target=start_keepalive, daemon=True).start()

def send_telegram(text):
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        log.info(f"TELEGRAM: нет токена / chat_id | TOKEN={'есть' if TELEGRAM_TOKEN else 'НЕТ'} CHAT_ID={'есть' if TELEGRAM_CHAT_ID else 'НЕТ'}")
        return
    try:
        url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
        r = requests.post(url, json={
            "chat_id": TELEGRAM_CHAT_ID,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True
        }, timeout=15)
        log.info(f"TELEGRAM: отправка -> {r.status_code} {r.text[:200]}")
    except Exception as e:
        log.info(f"TELEGRAM: ошибка {e}")

def get_new_pools(network):
    url = f"https://api.geckoterminal.com/api/v2/networks/{network}/new_pools?page=1"
    headers = {"Accept": "application/json", "User-Agent": "Mozilla/5.0"}
    try:
        r = requests.get(url, headers=headers, timeout=20)
        if r.status_code != 200:
            log.info(f"{network}: HTTP {r.status_code} — пропускаю")
            return []
        data = r.json().get("data", [])
        return data
    except Exception as e:
        log.info(f"{network}: ошибка запроса {e}")
        return []

def analyze_pool(pool):
    try:
        a = pool.get("attributes", {})
        name = a.get("name", "?")
        addr = a.get("address", "")
        liq = float(a.get("reserve_in_usd") or 0)
        vol_h1 = float(a.get("volume_usd", {}).get("h1") or 0)
        vol_5m = vol_h1 / 12.0
        chg = a.get("price_change_percentage", {})
        change_5m = float(chg.get("m5") or 0)
        change_h1 = float(chg.get("h1") or 0)
        tx = a.get("transactions", {})
        buys_m5 = int(tx.get("m5", {}).get("buys") or 0)
        sells_m5 = int(tx.get("m5", {}).get("sells") or 0)
        buys_h1 = int(tx.get("h1", {}).get("buys") or 0)

        score = 0
        if liq >= 5000: score += 2
        if liq >= 20000: score += 1
        if vol_5m >= 500: score += 2
        if vol_5m >= 5000: score += 1
        if buys_m5 >= 3: score += 2
        if buys_m5 > sells_m5: score += 1
        if 1 <= change_5m <= 80: score += 2
        if change_h1 > 0: score += 1

        return {
            "name": name, "addr": addr, "liq": liq,
            "vol_5m": vol_5m, "change_5m": change_5m, "change_h1": change_h1,
            "buys": buys_m5, "sells": sells_m5, "buys_h1": buys_h1,
            "score": score
        }
    except Exception as e:
        return None

def scan_once():
    total = 0
    for network in NETWORKS:
        pools = get_new_pools(network)
        if not pools:
            continue
        processed = 0
        for pool in pools[:20]:
            res = analyze_pool(pool)
            if not res:
                continue
            processed += 1
            # ===== ТЕСТОВЫЙ ФИЛЬТР (слабый) =====
            is_pump = (
                res["score"] >= 5
                and res["liq"] >= 5000
                and res["vol_5m"] >= 500
                and res["buys"] >= 3
            )
            log.info(f"CHECK {res['name']} score={res['score']}/12 liq=${res['liq']:.0f} vol5m=${res['vol_5m']:.0f} chg5m={res['change_5m']:.1f}% buys={res['buys']}/{res['sells']} pump={is_pump}")

            if is_pump:
                link = f"https://www.geckoterminal.com/{network}/pools/{res['addr']}"
                msg = (
                    f"🚀 <b>ТЕСТОВЫЙ СИГНАЛ {VERSION}</b>\n\n"
                    f"🪙 <b>{res['name']}</b>\n"
                    f"🌐 Сеть: {network}\n"
                    f"⭐ Скор: {res['score']}/12\n"
                    f"💧 Ликвидность: ${res['liq']:,.0f}\n"
                    f"📊 Объем 5м: ${res['vol_5m']:,.0f}\n"
                    f"📈 Рост 5м: {res['change_5m']:.1f}%\n"
                    f"📈 Рост 1ч: {res['change_h1']:.1f}%\n"
                    f"🟢 Покупки 5м: {res['buys']} / Продажи: {res['sells']}\n\n"
                    f"🔗 <a href='{link}'>Открыть на GeckoTerminal</a>"
                )
                send_telegram(msg)
                log.info(f"SENT {res['name']}")
                time.sleep(2)
        log.info(f"{network}: {processed} новых пулов обработано")
        total += processed
    return total

def main():
    log.info(f"ЗАПУЩЕН! {VERSION} - Networks: {NETWORKS}")
    log.info(f"TOKEN: {'есть' if TELEGRAM_TOKEN else 'НЕТ'} | CHAT_ID: {'есть' if TELEGRAM_CHAT_ID else 'НЕТ'}")
    send_telegram(f"🤖 <b>ЗАПУЩЕН! {VERSION}</b>\n🌐 Сети: {', '.join(NETWORKS)}\n⏱ Интервал: {SCAN_INTERVAL//60} мин\n🧪 Режим: ТЕСТОВЫЙ ФИЛЬТР + KEEPALIVE")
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
