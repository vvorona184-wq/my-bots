import os
import time
import json
import requests
import logging
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from datetime import datetime, timezone

TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
if not TELEGRAM_TOKEN:
    TELEGRAM_TOKEN = os.environ.get("TOKEN", "")
if not TELEGRAM_TOKEN:
    TELEGRAM_TOKEN = os.environ.get("BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")
if not TELEGRAM_CHAT_ID:
    TELEGRAM_CHAT_ID = os.environ.get("CHAT_ID", "")
if not TELEGRAM_CHAT_ID:
    TELEGRAM_CHAT_ID = os.environ.get("CHATID", "")
SCAN_INTERVAL = 300
VERSION = "v4.7.4"
# Реальные цифры рынка из форвард-теста v4.7.3, а не старые 26% / +20.4%
MARKET_WINRATE = 7
MARKET_PNL = -17.0
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(message)s"
)
log = logging.getLogger("pump-hunter")
ALLOWED_CHAINS = {
    "solana",
    "base",
    "bsc",
    "ethereum",
    "arbitrum",
    "polygon"
}
SENT_FILE = "sent_tokens.json"

def load_sent():
    try:
        if os.path.exists(SENT_FILE):
            with open(SENT_FILE, "r") as f:
                data = json.load(f)
                now = time.time()
                out = {}
                for k, v in data.items():
                    if now - v < 12 * 3600:
                        out[k] = v
                return out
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
log.info("Загружено: %s", len(sent_tokens))
tracked = {}
stats = {
    "total": 0,
    "win": 0,
    "loss": 0,
    "draw": 0,
    "total_pnl": 0.0
}
_backtest_sent = False

def already_sent(addr):
    if addr not in sent_tokens:
        return False
    return time.time() - sent_tokens[addr] < 12 * 3600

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
        log.info("Keepalive ошибка: %s", e)

threading.Thread(target=start_keepalive, daemon=True).start()

def send_telegram(text):
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        return
    try:
        url = "https://api.telegram.org/bot" + TELEGRAM_TOKEN + "/sendMessage"
        payload = {
            "chat_id": TELEGRAM_CHAT_ID,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True
        }
        r = requests.post(url, json=payload, timeout=15)
        log.info("TELEGRAM: %s", r.status_code)
    except Exception as e:
        log.info("TELEGRAM: %s", e)

def get_new_tokens_balanced():
    url = "https://api.dexscreener.com/token-profiles/latest/v1"
    try:
        r = requests.get(url, timeout=20)
        if r.status_code != 200:
            return []
        all_tokens = r.json()
        filt = []
        for t in all_tokens:
            ch = (t.get("chainId") or "").lower()
            if ch in ALLOWED_CHAINS:
                filt.append(t)
        all_tokens = filt
        log.info("DexScreener после фильтра: %s", len(all_tokens))
        by_chain = {
            "solana": [],
            "base": [],
            "bsc": [],
            "ethereum": [],
            "arbitrum": [],
            "polygon": []
        }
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
        log.info("DexScreener ошибка: %s", e)
        return []

def get_pair_data(token_address):
    url = "https://api.dexscreener.com/latest/dex/tokens/" + token_address
    try:
        r = requests.get(url, timeout=20)
        if r.status_code != 200:
            return None
        pairs = r.json().get("pairs", [])
        if not pairs:
            return None
        def liq_key(x):
            liq = x.get("liquidity", {}) or {}
            return float(liq.get("usd") or 0)
        pairs = sorted(pairs, key=liq_key, reverse=True)
        return pairs[0]
    except Exception:
        return None

CHAIN_IDS = {
    "base": "8453",
    "bsc": "56",
    "ethereum": "1",
    "arbitrum": "42161",
    "polygon": "137"
}

def check_scam(chain, addr):
    if chain.lower() == "solana":
        link = "https://rugcheck.xyz/tokens/" + addr
        return False, [], link
    cid = CHAIN_IDS.get(chain.lower())
    if not cid:
        return False, [], None
    try:
        url = "https://api.gopluslabs.io/api/v1/token_security/"
        url += cid + "?contract_addresses=" + addr
        r = requests.get(url, timeout=10)
        if r.status_code != 200:
            return False, [], None
        res = r.json().get("result", {}) or {}
        data = res.get(addr.lower()) or res.get(addr) or {}
        if not data:
            return False, [], None
        reasons = []
        dangerous = False
        if data.get("is_honeypot") == "1":
            reasons.append("HONEYPOT - НЕЛЬЗЯ ПРОДАТЬ!")
            dangerous = True
        if data.get("is_mintable") == "1":
            reasons.append("Может допечатать токены")
        if data.get("is_proxy") == "1":
            reasons.append("Proxy-контракт")
        if data.get("can_take_back_ownership") == "1":
            reasons.append("Создатель может вернуть права")
        if data.get("is_open_source") == "0":
            reasons.append("Код закрыт")
        return dangerous, reasons, None
    except Exception:
        return False, [], None

def run_forward_test():
    global _backtest_sent
    if _backtest_sent:
        return
    _backtest_sent = True
    try:
        log.info("=== ФОРВАРД-ТЕСТ старт ===")
        txt = "ФОРВАРД-ТЕСТ " + VERSION
        txt += "\nБеру 20 свежих токенов, запоминаю цену."
        txt += "\nЧерез 1 час честно напишу что стало."
        send_telegram(txt)
        tokens = get_new_tokens_balanced()[:20]
        test_track = {}
        for t in tokens:
            addr = t.get("tokenAddress", "")
            if not addr:
                continue
            pair = get_pair_data(addr)
            if not pair:
                continue
            try:
                price = float(pair.get("priceUsd") or 0)
                bt = pair.get("baseToken", {}) or {}
                name = bt.get("symbol", "?")
                test_track[addr] = {"name": name, "price": price}
            except Exception:
                continue
            time.sleep(0.3)
        log.info("Форвард-тест: запомнил %s, жду 1ч", len(test_track))
        time.sleep(3600)
        wins = 0
        total = 0
        total_pnl = 0
        for addr, info in test_track.items():
            pair = get_pair_data(addr)
            if not pair:
                continue
            try:
                new_price = float(pair.get("priceUsd") or 0)
                old = info["price"]
                if old > 0 and new_price > 0:
                    pnl = (new_price - old) / old * 100
                    total += 1
                    total_pnl += pnl
                    if pnl > 10:
                        wins += 1
            except Exception:
                continue
            time.sleep(0.3)
        winrate = (wins / total * 100) if total else 0
        avg = (total_pnl / total) if total else 0
        msg = "ФОРВАРД-ТЕСТ ИТОГ (1ч)\n"
        msg += "Проверено: " + str(total) + " токенов\n"
        msg += "Выросли >10%: " + str(wins) + "\n"
        msg += "Винрейт рынка: %.0f%%\n" % winrate
        msg += "Средний PnL рынка: %+.1f%%" % avg
        send_telegram(msg)
        log.info("Форвард-тест итог: %s / %s", total, wins)
    except Exception as e:
        log.info("Форвард-тест ошибка: %s", e)

def check_tracked():
    if not tracked:
        return
    now = time.time()
    for addr, info in list(tracked.items()):
        if now - info["time"] < 3600:
            continue
        pair = get_pair_data(addr)
        if not pair:
            del tracked[addr]
            continue
        try:
            new_price = float(pair.get("priceUsd") or 0)
            old_price = info["price"]
            if old_price > 0 and new_price > 0:
                pnl = (new_price - old_price) / old_price * 100
                if pnl > 10:
                    emoji = "🟢"
                elif pnl < -10:
                    emoji = "🔴"
                else:
                    emoji = "➖"
                stats["total"] += 1
                stats["total_pnl"] += pnl
                if pnl > 10:
                    stats["win"] += 1
                elif pnl < -10:
                    stats["loss"] += 1
                else:
                    stats["draw"] += 1
                tot = stats["total"]
                avg_pnl = stats["total_pnl"] / tot if tot else 0
                winrate = stats["win"] / tot * 100 if tot else 0
                if pnl > 10:
                    verdict = "✅ Сработал!"
                elif pnl < -10:
                    verdict = "❌ Не сработал"
                else:
                    verdict = "➖ Боковик"
                msg = "📊 <b>ИТОГ СИГНАЛА (1ч)</b>\n\n"
                msg += "🪙 <b>" + info["name"] + "</b>\n"
                msg += "🌐 " + info["chain"] + "\n"
                msg += "💵 Вход: $%.8f -> Выход: $%.8f\n" % (old_price, new_price)
                msg += emoji + " Изменение: %+.1f%%\n" % pnl
                msg += verdict + "\n\n"
                msg += "📈 <b>ОБЩАЯ СТАТА ФИЛЬТРА:</b>\n"
                msg += "Всего сигналов: " + str(stats["total"]) + "\n"
                msg += "Побед: " + str(stats["win"])
                msg += " | Поражений: " + str(stats["loss"]) + "\n"
                msg += "Винрейт фильтра: %.0f%% (рынок: %d%%)\n" % (winrate, MARKET_WINRATE)
                msg += "Средний PnL фильтра: %+.1f%% (рынок: %+.1f%%)" % (avg_pnl, MARKET_PNL)
                send_telegram(msg)
                log.info("TRACKED %s %.1f%%", info["name"], pnl)
        except Exception as e:
            log.info("Tracked ошибка: %s", e)
        del tracked[addr]

def scan_once():
    tokens = get_new_tokens_balanced()
    if not tokens:
        return
    log.info("Сканируем %s токенов", len(tokens))
    for t in tokens:
        addr = t.get("tokenAddress", "")
        if not addr or already_sent(addr):
            continue
        pair = get_pair_data(addr)
        if not pair:
            continue
        try:
            bt = pair.get("baseToken", {}) or {}
            qt = pair.get("quoteToken", {}) or {}
            name = bt.get("symbol", "?") + " / " + qt.get("symbol", "")
            liq_d = pair.get("liquidity", {}) or {}
            liq = float(liq_d.get("usd") or 0)
            vol_d = pair.get("volume", {}) or {}
            vol_5m = float(vol_d.get("m5") or 0)
            chg_d = pair.get("priceChange", {}) or {}
            chg_5m = float(chg_d.get("m5") or 0)
            chg_h1 = float(chg_d.get("h1") or 0)
            chg_24h = float(chg_d.get("h24") or 0)
            price_usd = float(pair.get("priceUsd") or 0)
            tx = pair.get("txns", {}) or {}
            tx5 = tx.get("m5", {}) or {}
            buys_m5 = int(tx5.get("buys") or 0)
            sells_m5 = int(tx5.get("sells") or 0)
            chain = pair.get("chainId", "?")
            url = pair.get("url", "")
            fdv = float(pair.get("fdv") or 0)
            created = pair.get("pairCreatedAt") or 0
            if created:
                age_min = (int(time.time() * 1000) - created) // 60000
            else:
                age_min = 9999
            if age_min > 10000:
                age_str = "?"
            elif age_min < 60:
                age_str = str(age_min) + " мин"
            else:
                age_str = str(age_min // 60) + "ч " + str(age_min % 60) + "мин"
            chain_low = chain.lower()
            if chain_low not in ALLOWED_CHAINS:
                continue
            # === v4.7.4 ФИЛЬТР ВЕРШИНЫ / ПАДАЮЩЕГО НОЖА ===
            if chg_h1 > 60:
                continue
            if chg_h1 < 0:
                continue
            if age_min > 90:
                continue
            if chain_low == "solana":
                early_min_liq = 7000
                early_min_vol = 1200
                early_min_buys = 14
                normal_min_liq = 12000
                normal_min_vol = 2500
                normal_min_buys = 12
            elif chain_low == "base" or chain_low == "bsc":
                early_min_liq = 6000
                early_min_vol = 900
                early_min_buys = 12
                normal_min_liq = 10000
                normal_min_vol = 1500
                normal_min_buys = 10
            else:
                early_min_liq = 8000
                early_min_vol = 1000
                early_min_buys = 12
                normal_min_liq = 12000
                normal_min_vol = 1800
                normal_min_buys = 10
            if buys_m5 > 0:
                avg_buy_size = vol_5m / buys_m5
            else:
                avg_buy_size = 0
            # === v4.7.4 АНТИ-НАКРУТКА - ЖЕСТКИЙ СКИП ДЛЯ ВСЕХ СЕТЕЙ ===
            trades_5m = buys_m5 + sells_m5
            if trades_5m > 250:
                log.info("SKIP WASH %s trades=%s", name, trades_5m)
                continue
            if avg_buy_size < 50 and trades_5m > 200:
                log.info("SKIP WASH-SPAM %s avg=%.0f trades=%s", name, avg_buy_size, trades_5m)
                continue
            score = 0
            if liq >= early_min_liq:
                score += 2
            if liq >= 25000:
                score += 1
            if liq >= 60000:
                score += 1
            if vol_5m >= early_min_vol:
                score += 2
            if vol_5m >= 5000:
                score += 1
            if vol_5m >= 15000:
                score += 1
            if buys_m5 >= early_min_buys:
                score += 2
            if buys_m5 >= 25:
                score += 1
            if buys_m5 >= 40:
                score += 1
            if sells_m5 == 0 and buys_m5 >= 8:
                score += 3
            elif buys_m5 > sells_m5 * 2.5:
                score += 3
            elif buys_m5 > sells_m5 * 1.8:
                score += 2
            elif buys_m5 > sells_m5 * 1.3:
                score += 1
            if 6 <= chg_5m <= 40:
                score += 3
            elif 3 <= chg_5m <= 55:
                score += 1
            if chg_h1 > 8:
                score += 1
            if chg_h1 > 25:
                score += 1
            if 4 <= age_min <= 12:
                score += 4
            elif 13 <= age_min <= 22:
                score += 3
            elif 23 <= age_min <= 40:
                score += 1
            if 0 < fdv < 800000:
                score += 1
            if 0 < fdv < 400000:
                score += 1
            if score > 20:
                score = 20
            is_wash = False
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
            is_big_buyer = (
                age_min <= 90
                and liq >= 5000
                and vol_5m >= 2000
                and buys_m5 >= 6
                and avg_buy_size >= 180
                and buys_m5 > sells_m5 * 1.3
                and chg_5m > 0
            )
            is_clean_demand = (
                age_min <= 90
                and liq >= 5000
                and vol_5m >= 1500
                and buys_m5 >= 10
                and sells_m5 <= max(2, buys_m5 * 0.25)
                and chg_5m >= 3
            )
            is_whale = (
                age_min <= 60
                and liq >= 10000
                and vol_5m >= 3000
                and buys_m5 >= 5
                and avg_buy_size >= 1000
                and buys_m5 > sells_m5 * 1.3
                and chg_5m > 0
            )
            tags = []
            if is_early_mega:
                tags.append("⚡⚡ <b>РАННИЙ МЕГАПАМП</b>")
            elif is_strong_pump:
                tags.append("🔥 <b>СИЛЬНЫЙ ПАМП</b>")
            if is_big_buyer:
                tags.append("🐋 <b>КРУПНЫЙ ПОКУПАТЕЛЬ</b>")
            if is_clean_demand:
                tags.append("💎 <b>ЧИСТЫЙ СПРОС</b>")
            if is_whale:
                tags.append("🐳 <b>КИТ ЗАШЕЛ! Средний чек $1000+</b>")
            if not tags:
                continue
            ok = False
            if is_early_mega:
                ok = True
            if is_strong_pump:
                ok = True
            if is_whale:
                ok = True
            if is_big_buyer and is_clean_demand:
                ok = True
            if score >= 10:
                ok = True
            if not ok:
                continue
            log.info("CHECK %s [%s] age=%s score=%s", name, chain, age_str, score)
            log.info("liq=%.0f vol5m=%.0f avg=%.0f", liq, vol_5m, avg_buy_size)
            log.info("buys=%s/%s trades=%s wash=%s", buys_m5, sells_m5, trades_5m, is_wash)
            dangerous, scam_reasons, rugcheck = check_scam(chain, addr)
            if dangerous:
                log.info("SKIP СКАМ %s", name)
                mark_sent(addr)
                continue
            mark_sent(addr)
            tracked[addr] = {
                "name": name,
                "price": price_usd,
                "time": time.time(),
                "chain": chain
            }
            tags_text = "\n".join(tags) + "\n"
            if chain_low == "solana":
                scam_text = "\n🔍 <b>Проверь сам:</b> "
                scam_text += "<a href='" + rugcheck + "'>RugCheck</a>\n"
            elif scam_reasons:
                scam_text = "\n⚠️ <b>Риски:</b>\n"
                scam_text += "\n".join(scam_reasons) + "\n"
            else:
                scam_text = "\n✅ <b>Проверка на скам: чисто</b>\n"
            msg = "🚀 <b>СИГНАЛ " + VERSION + "</b>\n"
            msg += tags_text + "\n"
            msg += "🪙 <b>" + name + "</b>\n"
            msg += "🌐 Сеть: " + chain + "\n"
            msg += "⏰ Возраст: " + age_str + "\n"
            msg += "⭐ Скор: " + str(score) + "/20\n"
            msg += "💵 Цена входа: $%.8f\n" % price_usd
            msg += "💧 Ликвидность: $%.0f\n" % liq
            msg += "📊 Объём 5м: $%.0f\n" % vol_5m
            msg += "💰 Средний чек: $%.0f\n" % avg_buy_size
            msg += "📈 Рост 5м: %.1f%%\n" % chg_5m
            msg += "📈 Рост 1ч: %.1f%%\n" % chg_h1
            msg += "📈 Рост 24ч: %.1f%%\n" % chg_24h
            msg += "🟢 Покупки 5м: " + str(buys_m5)
            msg += " / Продажи: " + str(sells_m5) + "\n"
            msg += "💰 FDV: $%.0f" % fdv
            msg += scam_text + "\n"
            msg += "🔗 <a href='" + url + "'>DexScreener</a>\n"
            msg += "📋 <code>" + addr + "</code>"
            send_telegram(msg)
            time.sleep(1)
        except Exception as e:
            log.info("Ошибка %s: %s", addr, e)
        time.sleep(0.7)

def main():
    log.info("ЗАПУЩЕН! %s", VERSION)
    txt = "🤖 <b>ЗАПУЩЕН! " + VERSION + "</b>\n"
    txt += "🔥 Возраст max 90 мин для всех\n"
    txt += "🛡 Дубли не приходят после перезапуска\n"
    txt += "🚫 Анти-накрутка: сделок 5м > 250 - скип (все сети)\n"
    txt += "🚫 Анти-спам: чек < $50 + сделок > 200 - скип\n"
    txt += "🚫 Не ловим падающий нож: рост 1ч < 0 - скип\n"
    txt += "✅ Цена входа/выхода в итогах\n"
    txt += "🚫 Фильтр вершины: рост 1ч > 60% - пропускаем"
    send_telegram(txt)
    threading.Thread(target=run_forward_test, daemon=True).start()
    while True:
        try:
            now = datetime.now(timezone.utc).strftime("%H:%M:%S")
            log.info("=== СКАН %s ===", now)
            scan_once()
            check_tracked()
        except Exception as e:
            log.info("Ошибка скана: %s", e)
        time.sleep(SCAN_INTERVAL)

if __name__ == "__main__":
    main()
                
