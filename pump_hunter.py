import os
import time
import requests
import logging
import threading
import concurrent.futures
from http.server import BaseHTTPRequestHandler, HTTPServer
from datetime import datetime, timezone

# ==========================================
# НАСТРОЙКИ БОТА (ТУРБО-РЕЖИМ)
# ==========================================
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "") or os.environ.get("TOKEN", "") or os.environ.get("BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "") or os.environ.get("CHAT_ID", "") or os.environ.get("CHATID", "")

# Интервал снижен до 60 секунд для максимальной скорости!
SCAN_INTERVAL = 60 
VERSION = "v7.0-TURBO"

# Настройки риск-менеджмента холдеров
MAX_TOP10_PERCENT = 60      
MAX_INSIDER_PERCENT = 15    

# Настройки мониторинга китов
WHALE_MIN_USD = 50000       
WHALE_TIME_WINDOW = 900     
# ==========================================

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(message)s")
log = logging.getLogger("pump-hunter")

sent_tokens = {}
tracked_tokens = {}
lock = threading.Lock() # Защита от одновременного доступа потоков к словарям

def already_sent(addr):
    with lock:
        return addr in sent_tokens and time.time() - sent_tokens[addr] < 12 * 3600

def mark_sent(addr):
    with lock:
        sent_tokens[addr] = time.time()
        now = time.time()
        for k in list(sent_tokens.keys()):
            if now - sent_tokens[k] > 24 * 3600:
                del sent_tokens[k]

def format_price(p):
    if p == 0: return "0.00"
    if p < 0.0001: return f"{p:.8f}"
    if p < 0.01: return f"{p:.6f}"
    return f"{p:.4f}"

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
        requests.post(url, json={"chat_id": TELEGRAM_CHAT_ID, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True}, timeout=15)
    except Exception as e:
        log.info(f"TELEGRAM: {e}")

def get_new_tokens_balanced(session):
    url = "https://api.dexscreener.com/token-profiles/latest/v1"
    try:
        r = session.get(url, timeout=15)
        if r.status_code != 200: return []
        all_tokens = r.json()
        by_chain = {"solana": [], "base": [], "bsc": [], "ethereum": [], "other": []}
        for t in all_tokens:
            chain = (t.get("chainId") or "").lower()
            if chain in by_chain: by_chain[chain].append(t)
            else: by_chain["other"].append(t)
        return by_chain["solana"][:20] + by_chain["base"][:15] + by_chain["bsc"][:15] + by_chain["ethereum"][:10] + by_chain["other"][:5]
    except Exception: return []

def get_pair_data(token_address, session):
    url = f"https://api.dexscreener.com/latest/dex/tokens/{token_address}"
    try:
        r = session.get(url, timeout=15)
        if r.status_code != 200: return None
        pairs = r.json().get("pairs", [])
        if not pairs: return None
        return sorted(pairs, key=lambda x: float(x.get("liquidity", {}).get("usd") or 0), reverse=True)[0]
    except Exception: return None

CHAIN_IDS = {"base": "8453", "bsc": "56", "ethereum": "1", "arbitrum": "42161", "polygon": "137"}

def check_scam(chain, addr, session):
    if chain.lower() == "solana": return False, [], f"https://rugcheck.xyz/tokens/{addr}"
    cid = CHAIN_IDS.get(chain.lower())
    if not cid: return False, ["не удалось проверить"], None
    try:
        url = f"https://api.gopluslabs.io/api/v1/token_security/{cid}?contract_addresses={addr}"
        r = session.get(url, timeout=10)
        if r.status_code != 200: return False, [], None
        data = r.json().get("result", {}).get(addr.lower()) or r.json().get("result", {}).get(addr) or {}
        reasons, dangerous = [], False
        if data.get("is_honeypot") == "1": reasons.append("🍯 HONEYPOT - НЕЛЬЗЯ ПРОДАТЬ!"); dangerous = True
        if data.get("is_mintable") == "1": reasons.append("⚠️ Может допечатать токены")
        if data.get("is_proxy") == "1": reasons.append("⚠️ Proxy-контракт")
        if data.get("can_take_back_ownership") == "1": reasons.append("⚠️ Создатель может вернуть права")
        if data.get("is_open_source") == "0": reasons.append("⚠️ Код закрыт")
        return dangerous, reasons, None
    except Exception: return False, [], None

def analyze_holders(chain, addr, session):
    chain_low = chain.lower()
    if chain_low == "solana":
        try:
            r = session.get(f"https://api.rugcheck.xyz/v1/tokens/{addr}/report", timeout=12)
            if r.status_code != 200: return False, "", "RugCheck недоступен"
            data = r.json()
            top_holders = data.get("topHolders", [])
            top10_pct = sum(float(h.get("pct", 0) or h.get("percentage", 0)) for h in top_holders[:10]) if top_holders else 0.0
            insider_pct = float(data.get("insiderPct", 0) or 0)
            summary = f"Топ-10: {top10_pct:.1f}% | Инсайдеры: {insider_pct:.1f}%"
            risk, warn_text = False, ""
            if top10_pct > MAX_TOP10_PERCENT: risk = True; warn_text = f"⚠️ Высокая концентрация топ-10 ({top10_pct:.1f}%)"
            if insider_pct > MAX_INSIDER_PERCENT: risk = True; warn_text = f"🕵️ Инсайдеры держат {insider_pct:.1f}%"
            return risk, warn_text, summary
        except Exception: return False, "", "Ошибка анализа"
    cid = CHAIN_IDS.get(chain_low)
    if cid:
        try:
            r = session.get(f"https://api.gopluslabs.io/api/v1/token_security/{cid}?contract_addresses={addr}", timeout=10)
            if r.status_code != 200: return False, "", "GoPlus недоступен"
            data = r.json().get("result", {}).get(addr.lower()) or r.json().get("result", {}).get(addr) or {}
            holders = data.get("holders", [])
            top10_pct = sum(float(h.get("percent", 0)) * 100 for h in holders[:10]) if holders else 0.0
            return top10_pct > MAX_TOP10_PERCENT, f"⚠️ Высокая концентрация топ-10 ({top10_pct:.1f}%)" if top10_pct > MAX_TOP10_PERCENT else "", f"Топ-10: {top10_pct:.1f}%"
        except Exception: return False, "", "Ошибка анализа"
    return False, "", "Не поддерживается"

def translate_text(text, session):
    if not text: return ""
    try:
        r = session.get("https://translate.googleapis.com/translate_a/single", params={"client": "gtx", "sl": "en", "tl": "ru", "dt": "t", "q": text}, timeout=5)
        if r.status_code == 200: return "".join([part[0] for part in r.json()[0] if part[0]])
    except Exception: pass
    return text

RSS_FEEDS = {
    "CoinDesk": "https://www.coindesk.com/arc/outboundfeeds/rss/",
    "Cointelegraph": "https://cointelegraph.com/rss",
    "Decrypt": "https://decrypt.co/feed",
    "The Block": "https://www.theblock.co/rss.xml"
}

def get_news(symbol, session):
    symbol = symbol.split("/")[0].strip().upper()
    if len(symbol) < 2: return ""
    found_news = []
    try:
        r = session.get("https://cryptocurrency.cv/api/news", params={"limit": 30}, timeout=6)
        if r.status_code == 200:
            for art in r.json().get("articles", []):
                if symbol in art.get("title", "").upper():
                    found_news.append({"title": art.get("title", ""), "url": art.get("url", ""), "source": art.get("source", "CryptoNews")})
    except Exception: pass

    for source_name, feed_url in RSS_FEEDS.items():
        try:
            rss_api = f"https://api.rss2json.com/v1/api.json?rss_url={requests.utils.quote(feed_url)}&count=15"
            r = session.get(rss_api, timeout=6)
            if r.status_code == 200:
                for item in r.json().get("items", []):
                    if symbol in item.get("title", "").upper():
                        found_news.append({"title": item.get("title", ""), "url": item.get("link", ""), "source": source_name})
        except Exception: pass

    seen_urls, unique_news = set(), []
    for n in found_news:
        if n["url"] and n["url"] not in seen_urls:
            seen_urls.add(n["url"]); unique_news.append(n)

    if not unique_news: return ""
    news_text = "\n📰 <b>Новостной фон:</b>\n"
    for n in unique_news[:2]:
        title_ru = translate_text(n["title"], session)
        if len(title_ru) > 80: title_ru = title_ru[:77] + "..."
        news_text += f"• <a href='{n['url']}'>{title_ru}</a> [{n['source']}]\n"
    return news_text

def get_whale_activity(symbol, session):
    try:
        r = session.get("https://clankapp.com/api/whales/recent", timeout=8)
        if r.status_code != 200: return ""
        symbol = symbol.split("/")[0].strip().upper()
        relevant, now = [], time.time()
        for tx in r.json():
            if str(tx.get("symbol", "")).upper() == symbol and float(tx.get("amount_usd", 0) or tx.get("value", 0)) >= WHALE_MIN_USD and (now - float(tx.get("timestamp", 0))) <= WHALE_TIME_WINDOW:
                relevant.append(tx)
        if not relevant: return ""
        relevant.sort(key=lambda x: float(x.get("amount_usd", 0) or x.get("value", 0)), reverse=True)
        text = f"\n🐋 <b>Крупные транзакции:</b>\n"
        for tx in relevant[:2]:
            direction = "📥 <b>Ввод на биржу</b>" if tx.get("to_owner") else "📤 <b>Вывод с биржи</b>"
            text += f"• {direction}: ${float(tx.get('amount_usd', 0) or tx.get('value', 0)):,.0f}\n"
        return text
    except Exception: return ""

def track_pnl():
    now = time.time()
    # Для PNL используем общую сессию
    with requests.Session() as session:
        for addr, data in sorted(tracked_tokens.items(), key=lambda x: x[1].get("last_check", 0))[:15]:
            age_sec = now - data["time"]
            if age_sec > 24 * 3600: del tracked_tokens[addr]; continue
            if now - data.get("last_check", 0) < 300: continue
            pair = get_pair_data(addr, session); data["last_check"] = now
            if not pair: continue
            current_price = float(pair.get("priceUsd") or 0)
            entry_price = data["entry_price"]
            if entry_price <= 0: continue
            if current_price == 0: current_price = 0.00000001
            pnl = ((current_price - entry_price) / entry_price) * 100
            send_update, reason = False, ""
            if pnl >= 50 and not data.get("tp1"): data["tp1"] = True; send_update = True; reason = "🎯 <b>TP1 ДОСТИГНУТ (+50%)</b>"
            elif pnl <= -30 and not data.get("sl"): data["sl"] = True; send_update = True; reason = "🩸 <b>STOP LOSS СРАБОТАЛ (-30%)</b>"
            elif age_sec > 3600 and not data.get("h1_update"): data["h1_update"] = True; send_update = True; reason = "⏱ <b>ОТЧЕТ (1 час)</b>"
            elif age_sec > 900 and not data.get("m15_update"): data["m15_update"] = True; send_update = True; reason = "⏱ <b>ОТЧЕТ (15 мин)</b>"
            if send_update:
                send_telegram(f"{reason}\n🪙 <b>{data['name']}</b>\n💰 Вход: ${format_price(entry_price)}\n💵 Сейчас: ${format_price(current_price)}\n{'🟢' if pnl > 0 else '🔴'} <b>PNL: {pnl:+.1f}%</b>\n🔗 <a href='{data['url']}'>DexScreener</a>")
                time.sleep(1)

# --- ФУНКЦИЯ АНАЛИЗА ОДНОГО ТОКЕНА (РАБОТАЕТ В ПОТОКЕ) ---
def analyze_single_token(addr, chain, session):
    if already_sent(addr): return
    
    pair = get_pair_data(addr, session)
    if not pair: return

    try:
        name = f"{pair.get('baseToken', {}).get('symbol', '?')} / {pair.get('quoteToken', {}).get('symbol', '')}"
        liq = float(pair.get("liquidity", {}).get("usd") or 0)
        vol_5m = float(pair.get("volume", {}).get("m5") or 0)
        chg_5m = float(pair.get("priceChange", {}).get("m5") or 0)
        chg_h1 = float(pair.get("priceChange", {}).get("h1") or 0)
        price_usd = float(pair.get("priceUsd") or 0)
        tx = pair.get("txns", {})
        buys_m5, sells_m5 = int(tx.get("m5", {}).get("buys") or 0), int(tx.get("m5", {}).get("sells") or 0)
        url, fdv = pair.get("url", ""), float(pair.get("fdv") or 0)
        created = pair.get("pairCreatedAt") or 0
        age_min = (int(time.time() * 1000) - created) // 60000 if created else 9999
        age_str = f"{age_min} мин" if age_min < 60 else f"{age_min // 60}ч {age_min % 60}мин" if age_min < 10000 else "?"
        chain_low = chain.lower()
        
        early_min_liq, early_min_vol, early_min_buys = (3000, 500, 8) if chain_low == "solana" else ((2500, 400, 6) if chain_low in ("base", "bsc") else (4000, 500, 8))
        
        score = 0
        if liq >= early_min_liq: score += 2
        if liq >= 25000: score += 1
        if vol_5m >= early_min_vol: score += 2
        if vol_5m >= 5000: score += 1
        if buys_m5 >= early_min_buys: score += 2
        if buys_m5 >= 25: score += 1
        if sells_m5 == 0 and buys_m5 >= 5: score += 5
        elif buys_m5 > sells_m5 * 3.0: score += 4
        elif buys_m5 > sells_m5 * 2.0: score += 3
        elif buys_m5 > sells_m5 * 1.3: score += 1
        if 4 <= chg_5m <= 25: score += 3
        elif 25 < chg_5m <= 50: score += 1
        if chg_h1 > 8: score += 1
        if 2 <= age_min <= 8: score += 5
        elif 9 <= age_min <= 15: score += 4
        elif 16 <= age_min <= 25: score += 2
        if 0 < fdv < 500000: score += 2

        is_early_mega = (2 <= age_min <= 15 and liq >= early_min_liq and vol_5m >= early_min_vol and buys_m5 >= early_min_buys and buys_m5 > sells_m5 * 2.0 and 3 <= chg_5m <= 30 and fdv < 1000000 and score >= 10)
        is_strong_pump = (age_min <= 120 and liq >= 12000 and vol_5m >= 2500 and buys_m5 >= 12 and buys_m5 > sells_m5 * 1.5 and 4 <= chg_5m <= 65 and chg_h1 > 0 and score >= 12)
        is_big_buyer = (age_min <= 120 and liq >= 5000 and vol_5m >= 2500 and buys_m5 >= 8 and (vol_5m / buys_m5 if buys_m5 > 0 else 0) >= 250 and buys_m5 > sells_m5 * 1.5 and chg_5m >= 5 and score >= 8)

        tags = []
        if is_early_mega: tags.append("⚡⚡ <b>СНАЙПЕР: РАННИЙ МЕГАПАМП</b>")
        elif is_strong_pump: tags.append("🔥 <b>СИЛЬНЫЙ ПАМП</b>")
        if is_big_buyer: tags.append("🐋 <b>КРУПНЫЙ ПОКУПАТЕЛЬ</b>")
        if not tags or not (is_early_mega or is_strong_pump or is_big_buyer or score >= 14): return

        # Блокировка, чтобы избежать дублей при параллельной работе
        with lock:
            if already_sent(addr): return
            mark_sent(addr)

        dangerous, scam_reasons, rugcheck = check_scam(chain, addr, session)
        if dangerous: return

        holder_risk, holder_warn, holder_summary = analyze_holders(chain, addr, session)
        symbol_for_check = name.split("/")[0].strip()
        news_text = get_news(symbol_for_check, session)
        whale_text = get_whale_activity(symbol_for_check, session)
        
        with lock:
            tracked_tokens[addr] = {"entry_price": price_usd, "name": name, "url": url, "time": time.time(), "last_check": 0}

        scam_text = f"\n🔍 <b>RugCheck:</b> <a href='{rugcheck}'>Открыть отчет</a>\n" if chain_low == "solana" else (f"\n⚠️ <b>Риски:</b>\n" + "\n".join(scam_reasons) + "\n" if scam_reasons else "\n✅ <b>Контракт чист</b>\n")
        holder_text = f"👥 <b>Холдеры:</b> {holder_summary}\n{holder_warn}\n" if holder_summary not in ["Не поддерживается", "Ошибка анализа"] else ""

        msg = (
            f"🚀 <b>СИГНАЛ {VERSION}</b>\n{chr(10).join(tags)}\n\n"
            f"🪙 <b>{name}</b>\n🌐 Сеть: {chain}\n⏰ Возраст: {age_str}\n⭐ Скор: {score}/20\n"
            f"💰 <b>Цена входа: ${format_price(price_usd)}</b>\n💧 Ликвидность: ${liq:,.0f}\n"
            f"📊 Объём 5м: ${vol_5m:,.0f}\n📈 Рост 5м: {chg_5m:.1f}%\n"
            f"🟢 Покупки: {buys_m5} / Продажи: {sells_m5}\n💰 FDV: ${fdv:,.0f}\n"
            f"{holder_text}{whale_text}{news_text}{scam_text}\n"
            f"🔗 <a href='{url}'>DexScreener</a>\n📋 <code>{addr}</code>"
        )
        send_telegram(msg)

    except Exception as e:
        log.info(f"Ошибка анализа {addr}: {e}")

def scan_once():
    # Используем сессию для ускорения HTTP-запросов
    with requests.Session() as session:
        tokens = get_new_tokens_balanced(session)
        if not tokens: return
        log.info(f"⚡ ТУРБО-СКАН: {len(tokens)} токенов (параллельно)")
        
        # Многопоточность: 10 потоков одновременно
        with concurrent.futures.ThreadPoolExecutor(max_workers=10) as executor:
            futures = []
            for t in tokens:
                addr = t.get("tokenAddress", "")
                chain = t.get("chainId", "?")
                if addr:
                    futures.append(executor.submit(analyze_single_token, addr, chain, session))
            
            # Ждем завершения всех потоков
            concurrent.futures.wait(futures)

def main():
    log.info(f"ЗАПУЩЕН! {VERSION} (ТУРБО-РЕЖИМ)")
    send_telegram(f"🤖 <b>ЗАПУЩЕН! {VERSION}</b>\n🚀 Скорость: 60 сек (многопоточность)\n⚡ Режим: СНАЙПЕР + PNL + ХОЛДЕРЫ + НОВОСТИ + КИТЫ\n⏱ Интервал: {SCAN_INTERVAL} сек")
    while True:
        try: 
            scan_once()
            track_pnl()
        except Exception as e: log.info(f"Ошибка скана: {e}")
        time.sleep(SCAN_INTERVAL)

if __name__ == "__main__":
    main()
