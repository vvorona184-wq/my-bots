# -*- coding: utf-8 -*-
"""
Pump Hunter Bot №2 - КОНСЕРВАТИВНЫЙ - v4.9.2-CONS
"""
import os
import time
import requests
from datetime import datetime

VERSION = "v4.9.2-CONS"
TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")
SCAN_INTERVAL = int(os.getenv("SCAN_INTERVAL", "280"))
MIN_LIQUIDITY = 25000
MIN_VOLUME_5M = 5000
MIN_AGE_MIN = 5
MAX_AGE_MIN = 90
DEXSCREENER_URL = "https://api.dexscreener.com/latest/dex/search?q=solana"
stats = {"sent": set()}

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
        liq = float(pair.get("liquidity", {}).get("usd", 0) or 0)
        vol_5m = float(pair.get("volume", {}).get("m5", 0) or 0)
        txns = pair.get("txns", {})
        buys_5m = int(txns.get("m5", {}).get("buys", 0) or 0)
        sells_5m = int(txns.get("m5", {}).get("sells", 0) or 0)
        created = pair.get("pairCreatedAt", 0)
        age_min = (time.time() * 1000 - created) / 60000 if created else 999
        return {"address": base.get("address", ""), "symbol": base.get("symbol", "?"), "name": base.get("name", "?"), "price": float(pair.get("priceUsd", 0) or 0), "chg_5m": chg_5m, "chg_1h": chg_1h, "chg_6h": chg_6h, "liq": liq, "vol_5m": vol_5m, "buys": buys_5m, "sells": sells_5m, "age_min": age_min, "dex": pair.get("dexId", ""), "url": pair.get("url", "")}
    except Exception:
        return None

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
    if score < 17: return None
    t["score"] = min(score, 20); t["reason"] = reason
    return t

def format_signal(t):
    return (f"🛡️ <b>{t['symbol']} | {t['reason']}</b>\nСкор: {t['score']}/20\nВозраст: {t['age_min']:.0f} мин | DEX: {t['dex']}\nЦена: ${t['price']:.8f}\nЛикв: ${t['liq']:,.0f} | Объем 5м: ${t['vol_5m']:,.0f}\n5м: {t['chg_5m']:+.1f}% | 1ч: {t['chg_1h']:+.1f}% | 6ч: {t['chg_6h']:+.1f}%\nПокупки: {t['buys']} | Продажи: {t['sells']}\nАдрес: <code>{t['address']}</code>\n<a href=\"{t['url']}\">DexScreener</a>\n<i>{VERSION} - Бот №2 Консервативный</i>")

def main_loop():
    log(f"Bot {VERSION} started")
    send_tg(f"✅ Бот №2 {VERSION} запущен\nКонсервативный: ликва от $25к, скор от 17")
    while True:
        try:
            log(f"Сканируем 60 токенов [CONS]")
            pairs = fetch_tokens(); found = 0
            for p in pairs:
                t = parse_token(p)
                if not t: continue
                if t["address"] in stats["sent"]: continue
                res = evaluate(t)
                if res:
                    stats["sent"].add(t["address"])
                    send_tg(format_signal(res))
                    log(f"SIGNAL CONS {res['symbol']} score {res['score']} 5m {res['chg_5m']:.1f}% 1h {res['chg_1h']:.1f}%")
                    found += 1; time.sleep(2)
            log(f"Скан готов [CONS], сигналов: {found}")
        except Exception as e:
            log(f"Loop error: {e}")
        time.sleep(SCAN_INTERVAL)

if __name__ == "__main__":
    main_loop()
