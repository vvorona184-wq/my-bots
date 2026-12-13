# -*- coding: utf-8 -*-
"""
Pump Hunter Bot №2 - КОНСЕРВАТИВНЫЙ - v4.9.3-CONS
+ Киты + Вход/Выход + Keep-Alive для Render Free
"""
import os
import time
import requests
import threading
from http.server import HTTPServer, BaseHTTPRequestHandler
from datetime import datetime

VERSION = "v4.9.3-CONS"
TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")
SCAN_INTERVAL = int(os.getenv("SCAN_INTERVAL", "280"))
MIN_LIQUIDITY = 25000
MIN_VOLUME_5M = 5000
MIN_AGE_MIN = 5
MAX_AGE_MIN = 90
DEXSCREENER_URL = "https://api.dexscreener.com/latest/dex/search?q=solana"
stats = {"sent": set(), "scans": 0}

# --- Keep-Alive для Render Free Web Service ---
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"Bot2 alive")
    def log_message(self, *a):
        pass

def keep_alive():
    port = int(os.getenv("PORT", "10000"))
    try:
        HTTPServer(("0.0.0.0", port), Handler).serve_forever()
    except Exception as e:
        print(f"Keep-alive error: {e}", flush=True)

threading.Thread(target=keep_alive, daemon=True).start()

def log(msg):
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)

def send_tg(text):
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        log("TG не настроен")
        return
    try:
        url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
        requests.post(url, json={"chat_id": TELEGRAM_CHAT_ID, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True}, timeout=10)
    except Exception as e:
        log(f"TG error: {e}")

def fetch_tokens():
    try:
        r = requests.get(DEXSCREENER_URL, timeout=15)
        pairs = r.json().get("pairs", [])
        log(f"DexScreener после фильтра: {len(pairs)} токенов")
        return pairs
    except Exception as e:
        log(f"DexScreener error: {e}")
        return []

def parse_token(pair):
    try:
        base = pair.get("baseToken", {})
        chg_5m = float(pair.get("priceChange", {}).get("m5", 0) or 0)
        chg_1h = float(pair.get("priceChange", {}).get("h1", 0) or 0)
        chg_6h = float(pair.get("priceChange", {}).get("h6", 0) or 0)
        chg_24h = float(pair.get("priceChange", {}).get("h24", 0) or 0)
        liq = float(pair.get("liquidity", {}).get("usd", 0) or 0)
        vol_5m = float(pair.get("volume", {}).get("m5", 0) or 0)
        vol_1h = float(pair.get("volume", {}).get("h1", 0) or 0)
        vol_24h = float(pair.get("volume", {}).get("h24", 0) or 0)
        mcap = float(pair.get("fdv", 0) or pair.get("marketCap", 0) or 0)
        txns = pair.get("txns", {})
        buys_5m = int(txns.get("m5", {}).get("buys", 0) or 0)
        sells_5m = int(txns.get("m5", {}).get("sells", 0) or 0)
        buys_1h = int(txns.get("h1", {}).get("buys", 0) or 0)
        sells_1h = int(txns.get("h1", {}).get("sells", 0) or 0)
        created = pair.get("pairCreatedAt", 0)
        age_min = (time.time() * 1000 - created) / 60000 if created else 999
        return {"address": base.get("address", ""), "symbol": base.get("symbol", "?"), "name": base.get("name", "?"), "price": float(pair.get("priceUsd", 0) or 0), "chg_5m": chg_5m, "chg_1h": chg_1h, "chg_6h": chg_6h, "chg_24h": chg_24h, "liq": liq, "vol_5m": vol_5m, "vol_1h": vol_1h, "vol_24h": vol_24h, "mcap": mcap, "buys": buys_5m, "sells": sells_5m, "buys_1h": buys_1h, "sells_1h": sells_1h, "age_min": age_min, "dex": pair.get("dexId", ""), "url": pair.get("url", "")}
    except Exception:
        return None

def whale_analysis(t):
    # Средний чек покупки за 5м
    avg_buy = t["vol_5m"] / max(t["buys"], 1) if t["buys"] > 0 else 0
    # Доминирование покупок
    buy_ratio = t["buys"] / max(t["sells"], 1) if t["sells"] > 0 else t["buys"]
    # Приток ликвидности - оценка по объему vs ликве
    liq_inflow_pct = (t["vol_5m"] / max(t["liq"], 1)) * 100
    # Всплеск объема 1ч vs средний
    whale = False
    whale_text = ""
    whale_score = 0
    if avg_buy > 800 and buy_ratio >= 2.5:
        whale = True
        whale_score += 2
        whale_text = "🐋 КИТЫ ЗАШЛИ"
    elif avg_buy > 500 and buy_ratio >= 3:
        whale = True
        whale_score += 1
        whale_text = "🐋 Крупные покупки"
    if liq_inflow_pct > 20:
        whale_score += 1
    return {"avg_buy": avg_buy, "buy_ratio": buy_ratio, "liq_inflow_pct": liq_inflow_pct, "whale": whale, "whale_text": whale_text, "whale_score": whale_score}

def evaluate(t):
    if t["liq"] < MIN_LIQUIDITY: return None
    if t["vol_5m"] < MIN_VOLUME_5M: return None
    if t["age_min"] < MIN_AGE_MIN or t["age_min"] > MAX_AGE_MIN: return None
    chg_5m = t["chg_5m"]; chg_1h = t["chg_1h"]; buys = t["buys"]; sells = t["sells"]
    if chg_1h > 30: return None
    if sells > 20 and buys < sells * 2.0: return None
    if sells > 40 and buys < sells * 2.5: return None
    score = 0; reason = ""
    if 4 <= chg_5m <= 35 and 10 <= chg_1h <= 60:
        score = 16; reason = "СИЛЬНЫЙ ПАМП [CONS]"
    elif 15 <= chg_5m <= 35 and 5 <= chg_1h <= 30:
        score = 15; reason = "БЫСТРЫЙ ПАМП [CONS]"
    else: return None
    if t["liq"] > 40000: score += 1
    if t["vol_5m"] > 10000: score += 1
    if buys > sells * 3: score += 1
    # Киты добавляют скор
    w = whale_analysis(t)
    score += w["whale_score"]
    t.update(w)
    if score < 17: return None
    # Вход / Выход
    entry = t["price"]
    t["entry"] = entry
    t["tp1"] = entry * 1.15
    t["tp2"] = entry * 1.30
    t["tp3"] = entry * 1.50
    t["sl"] = entry * 0.92
    t["score"] = min(score, 20); t["reason"] = reason
    return t

def format_signal(t):
    whale_line = f"\n{t['whale_text']} | Ср.чек: ${t['avg_buy']:,.0f} | Покупки/Продажи: {t['buy_ratio']:.1f}x" if t.get("whale") else f"\nСр.чек: ${t['avg_buy']:,.0f} | Покупки/Продажи: {t['buy_ratio']:.1f}x"
    return (
        f"🛡️ <b>{t['symbol']} | {t['reason']}</b>{whale_line}\n"
        f"Скор: {t['score']}/20\n"
        f"Возраст: {t['age_min']:.0f} мин | DEX: {t['dex']} | MCap: ${t['mcap']:,.0f}\n"
        f"💧 Ликва: ${t['liq']:,.0f} | Приток 5м: {t['liq_inflow_pct']:.1f}% от ликвы\n"
        f"📊 Объем 5м: ${t['vol_5m']:,.0f} | 1ч: ${t['vol_1h']:,.0f} | 24ч: ${t['vol_24h']:,.0f}\n"
        f"5м: {t['chg_5m']:+.1f}% | 1ч: {t['chg_1h']:+.1f}% | 6ч: {t['chg_6h']:+.1f}% | 24ч: {t['chg_24h']:+.1f}%\n"
        f"Покупки 5м: {t['buys']} | Продажи 5м: {t['sells']} | Покупки 1ч: {t['buys_1h']}\n"
        f"\n🎯 <b>ВХОД / ВЫХОД:</b>\n"
        f"Вход: ${t['entry']:.8f}\n"
        f"TP1 (+15%): ${t['tp1']:.8f}\n"
        f"TP2 (+30%): ${t['tp2']:.8f}\n"
        f"TP3 (+50%): ${t['tp3']:.8f}\n"
        f"SL (-8%): ${t['sl']:.8f}\n"
        f"\nАдрес: <code>{t['address']}</code>\n"
        f"<a href=\"{t['url']}\">DexScreener</a>\n"
        f"<i>{VERSION} - Бот №2 Консервативный + Киты</i>"
    )

def main_loop():
    log(f"Bot {VERSION} started")
    send_tg(f"✅ Бот №2 {VERSION} запущен\nКонсервативный + Киты + Вход/Выход\nЛиква от $25к, скор от 17")
    while True:
        try:
            stats["scans"] += 1
            log(f"🔍 Скан #{stats['scans']} - Сканируем 60 токенов [CONS+WHALE]")
            pairs = fetch_tokens(); found = 0
            for p in pairs:
                t = parse_token(p)
                if not t: continue
                if t["address"] in stats["sent"]: continue
                res = evaluate(t)
                if res:
                    stats["sent"].add(t["address"])
                    send_tg(format_signal(res))
                    log(f"SIGNAL CONS {res['symbol']} score {res['score']} whale={res.get('whale')} avg_buy ${res.get('avg_buy',0):.0f} entry ${res['entry']:.8f}")
                    found += 1; time.sleep(2)
            log(f"✅ Скан #{stats['scans']} готов, сигналов: {found} | Всего отправлено: {len(stats['sent'])}")
        except Exception as e:
            log(f"Loop error: {e}")
        time.sleep(SCAN_INTERVAL)

if __name__ == "__main__":
    main_loop()
