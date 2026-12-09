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
VERSION = "v4.7.3"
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
                msg += "Винрейт фильтра: %.0f%% (рынок: 26%%)\n" % winrate
                msg += "Средний PnL фильтра: %+.1f%% (рынок: +20.4%%)" % avg_pnl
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
            if chg_h1 > 80:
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
