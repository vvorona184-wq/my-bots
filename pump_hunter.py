import os
import time
import requests
import logging
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from datetime import datetime, timezone

TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "") or os.environ.get("TOKEN", "") or os.environ.get("BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "") or os.environ.get("CHAT_ID", "") or os.environ.get("CHATID", "")

SCAN_INTERVAL = 300
VERSION = "v4.4-SIGNALS"

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(message)s")
log = logging.getLogger("pump-hunter")

sent_tokens = {}

def already_sent(addr):
    return addr in sent_tokens and time.time() - sent_tokens[addr] < 12 * 3600

def mark_sent(addr):
    sent_tokens[addr] = time.time()
    now = time.time()
    for k in list(sent_tokens.keys()):
        if now - sent_tokens[k] > 24 * 3600:
            del sent_tokens[k]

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
        r = requests.post(url, json={
            "chat_id": TELEGRAM_CHAT_ID,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True
        }, timeout=15)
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
        log.info(f"DexScreener всего: {len(all_tokens)} профилей")

        by_chain = {"solana": [], "base": [], "bsc": [], "ethereum": [], "other": []}
        for t in all_tokens:
            chain = (t.get("chainId") or "").lower()
            if chain in by_chain:
                by_chain[chain].append(t)
            else:
                by_chain["other"].append(t)

        log.info(f"Баланс: sol={len(by_chain['solana'])} base={len(by_chain['base'])} bsc={len(by_chain['bsc'])} eth={len(by_chain['ethereum'])} other={len(by_chain['other'])}")

        result = []
        result += by_chain["solana"][:15]
        result += by_chain["base"][:12]
        result += by_chain["bsc"][:12]
        result += by_chain["ethereum"][:6]
        result += by_chain["other"][:5]
        return result
    except Exception as e:
        log.info(f"DexScreener ошибка: {e}")
        return []

def get_pair_data(token_address):
    url = f"https://api.dexscreener.com/latest/dex/tokens/{token_address}"
    try:
        r = requests.get(url, timeout=20)
        if r.status_code != 200:
            return None
        pairs = r.json().get("pairs", [])
        if not pairs:
            return None
        pairs = sorted(pairs, key=lambda x: float(x.get("liquidity", {}).get("usd") or 0), reverse=True)
        return pairs[0]
    except Exception as e:
        return None

CHAIN_IDS = {"base": "8453", "bsc": "56", "ethereum": "1", "arbitrum": "42161", "polygon": "137"}

def check_scam(chain, addr):
    if chain.lower() == "solana":
        return False, [], f"https://rugcheck.xyz/tokens/{addr}"
    cid = CHAIN_IDS.get(chain.lower())
    if not cid:
        return False, ["не удалось проверить"], None
    try:
        url = f"https://api.gopluslabs.io/api/v1/token_security/{cid}?contract_addresses={addr}"
        r = requests.get(url, timeout=10)
        if r.status_code != 200:
            return False, [], None
        data = r.json().get("result", {}).get(addr.lower()) or r.json().get("result", {}).get(addr) or {}
        if not data:
            return False, [], None
        reasons = []
        dangerous = False
        if data.get("is_honeypot") == "1":
            reasons.append("🍯 HONEYPOT - НЕЛЬЗЯ ПРОДАТЬ!")
            dangerous = True
        if data.get("is_mintable") == "1":
            reasons.append("⚠️ Может допечатать токены")
        if data.get("is_proxy") == "1":
            reasons.append("⚠️ Proxy-контракт")
        if data.get("can_take_back_ownership") == "1":
            reasons.append("⚠️ Создатель может вернуть права")
        if data.get("is_open_source") == "0":
            reasons.append("⚠️ Код закрыт")
        return dangerous, reasons, None
    except Exception:
        return False, [], None

def scan_once():
    tokens = get_new_tokens_balanced()
    if not tokens:
        return
    log.info(f"Сканируем {len(tokens)} токенов (сбалансированно)")

    for t in tokens:
        addr = t.get("tokenAddress", "")
        if not addr or already_sent(addr):
            continue

        pair = get_pair_data(addr)
        if not pair:
            continue

        try:
            name = f"{pair.get('baseToken', {}).get('symbol', '?')} / {pair.get('quoteToken', {}).get('symbol', '')}"
            liq = float(pair.get("liquidity", {}).get("usd") or 0)
            vol_5m = float(pair.get("volume", {}).get("m5") or 0)
            chg_5m = float(pair.get("priceChange", {}).get("m5") or 0)
            chg_h1 = float(pair.get("priceChange", {}).get("h1") or 0)
            chg_24h = float(pair.get("priceChange", {}).get("h24") or 0)
            tx = pair.get("txns", {})
            buys_m5 = int(tx.get("m5", {}).get("buys") or 0)
            sells_m5 = int(tx.get("m5", {}).get("sells") or 0)
            chain = pair.get("chainId", "?")
            url = pair.get("url", "")
            fdv = float(pair.get("fdv") or 0)
            created = pair.get("pairCreatedAt") or 0
            age_min = (int(time.time() * 1000) - created) // 60000 if created else 9999

            if age_min > 10000:
                age_str = "?"
            elif age_min < 60:
                age_str = f"{age_min} мин"
            else:
                age_str = f"{age_min // 60}ч {age_min % 60}мин"

            chain_low = chain.lower()

            # ===== ПОРОГИ =====
            if chain_low == "solana":
                early_min_liq, early_min_vol, early_min_buys = 7000, 1200, 14
                normal_min_liq, normal_min_vol, normal_min_buys = 12000, 2500, 12
            elif chain_low in ("base", "bsc"):
                early_min_liq, early_min_vol, early_min_buys = 6000, 900, 12
                normal_min_liq, normal_min_vol, normal_min_buys = 10000, 1500, 10
            else:
                early_min_liq, early_min_vol, early_min_buys = 8000, 1000, 12
                normal_min_liq, normal_min_vol, normal_min_buys = 12000, 1800, 10

            # Средний размер покупки (примерный)
            avg_buy_size = vol_5m / buys_m5 if buys_m5 > 0 else 0

            # ===== СКОРИНГ =====
            score = 0

            if liq >= early_min_liq: score += 2
            if liq >= 25000: score += 1
            if liq >= 60000: score += 1

            if vol_5m >= early_min_vol: score += 2
            if vol_5m >= 5000: score += 1
            if vol_5m >= 15000: score += 1

            if buys_m5 >= early_min_buys: score += 2
            if buys_m5 >= 25: score += 1
            if buys_m5 >= 40: score += 1

            if sells_m5 == 0 and buys_m5 >= 8:
                score += 3
            elif buys_m5 > sells_m5 * 2.5:
                score += 3
            elif buys_m5 > sells_m5 * 1.8:
                score += 2
            elif buys_m5 > sells_m5 * 1.3:
                score += 1

            if 6 <= chg_5m <= 40: score += 3
            elif 3 <= chg_5m <= 55: score += 1

            if chg_h1 > 8: score += 1
            if chg_h1 > 25: score += 1

            if 4 <= age_min <= 12: score += 4
            elif 13 <= age_min <= 22: score += 3
            elif 23 <= age_min <= 40: score += 1

            if 0 < fdv < 800000: score += 1
            if 0 < fdv < 400000: score += 1

            # ===== СИГНАЛЫ =====
            is_early_mega = (
                4 <= age_min <= 22
                and liq >= early_min_liq
                and vol_5m >= early_min_vol
                and buys_m5 >= early_min_buys
                and buys_m5 > sells_m5 * 1.8
                and 6 <= chg_5m <= 40
                and fdv < 1500000
                and score >= 11
            )

            is_strong_pump = (
                age_min <= 90
                and liq >= normal_min_liq
                and vol_5m >= normal_min_vol
                and buys_m5 >= normal_min_buys
                and buys_m5 > sells_m5 * 1.3
                and 4 <= chg_5m <= 65
                and chg_h1 > 0
                and fdv < 4000000
                and score >= 9
            )

            # Крупный покупатель (средний чек покупки высокий)
            is_big_buyer = (
                age_min <= 120
                and liq >= 5000
                and vol_5m >= 2000
                and buys_m5 >= 6
                and avg_buy_size >= 180          # средний размер покупки от $180
                and buys_m5 > sells_m5
                and chg_5m > 0
            )

            # Чистый спрос (очень мало продаж)
            is_clean_demand = (
                age_min <= 90
                and liq >= 5000
                and vol_5m >= 1500
                and buys_m5 >= 10
                and sells_m5 <= max(2, buys_m5 * 0.25)   # продаж очень мало
                and chg_5m >= 3
            )

            # Основные сигналы, которые отправляем
            tags = []
            if is_early_mega:
                tags.append("⚡⚡ <b>РАННИЙ МЕГАПАМП</b>")
            elif is_strong_pump:
                tags.append("🔥 <b>СИЛЬНЫЙ ПАМП</b>")

            if is_big_buyer:
                tags.append("🐋 <b>КРУПНЫЙ ПОКУПАТЕЛЬ</b>")
            if is_clean_demand:
                tags.append("💎 <b>ЧИСТЫЙ СПРОС</b>")

            # Отправляем только если есть хотя бы один сильный тег
            if not tags:
                continue

            # Чтобы не спамить совсем слабыми связками
            if not (is_early_mega or is_strong_pump or (is_big_buyer and is_clean_demand) or score >= 10):
                continue

            log.info(
                f"CHECK {name} [{chain}] age={age_str} score={score} "
                f"liq=\( {liq:.0f} vol5m= \){vol_5m:.0f} avg_buy=${avg_buy_size:.0f} "
                f"buys={buys_m5}/{sells_m5} tags={tags}"
            )

            dangerous, scam_reasons, rugcheck = check_scam(chain, addr)
            if dangerous:
                log.info(f"SKIP СКАМ {name} - {scam_reasons}")
                mark_sent(addr)
                continue

            mark_sent(addr)

            tags_text = "\n".join(tags) + "\n"

            if chain_low == "solana":
                scam_text = f"\n🔍 <b>Проверь сам:</b> <a href='{rugcheck}'>RugCheck</a>\n"
            elif scam_reasons:
                scam_text = "\n⚠️ <b>Риски:</b>\n" + "\n".join(scam_reasons) + "\n"
            else:
                scam_text = "\n✅ <b>Проверка на скам: чисто</b>\n"

            msg = (
                f"🚀 <b>СИГНАЛ {VERSION}</b>\n"
                f"{tags_text}\n"
                f"🪙 <b>{name}</b>\n"
                f"🌐 Сеть: {chain}\n"
                f"⏰ Возраст: {age_str}\n"
                f"⭐ Скор: {score}/20\n"
                f"💧 Ликвидность: ${liq:,.0f}\n"
                f"📊 Объём 5м: ${vol_5m:,.0f}\n"
                f"💰 Средний размер покупки: ${avg_buy_size:,.0f}\n"
                f"📈 Рост 5м: {chg_5m:.1f}%\n"
                f"📈 Рост 1ч: {chg_h1:.1f}%\n"
                f"📈 Рост 24ч: {chg_24h:.1f}%\n"
                f"🟢 Покупки 5м: {buys_m5} / Продажи: {sells_m5}\n"
                f"💰 FDV: ${fdv:,.0f}"
                f"{scam_text}\n"
                f"🔗 <a href='{url}'>DexScreener</a>\n"
                f"📋 <code>{addr}</code>"
            )
            send_telegram(msg)
            time.sleep(1)

        except Exception as e:
            log.info(f"Ошибка {addr}: {e}")

        time.sleep(0.7)

def main():
    log.info(f"ЗАПУЩЕН! {VERSION}")
    send_telegram(
        f"🤖 <b>ЗАПУЩЕН! {VERSION}</b>\n"
        f"🔥 Режим: РАННИЙ МЕГАПАМП + новые сигналы\n"
        f"🐋 Крупный покупатель\n"
        f"💎 Чистый спрос\n"
        f"⏱ Интервал: {SCAN_INTERVAL // 60} мин\n"
        f"🛡 Антискам: GoPlus + RugCheck"
    )
    while True:
        try:
            log.info(f"=== СКАН {datetime.now(timezone.utc).strftime('%H:%M:%S')} ===")
            scan_once()
        except Exception as e:
            log.info(f"Ошибка скана: {e}")
        time.sleep(SCAN_INTERVAL)

if __name__ == "__main__":
    main()
