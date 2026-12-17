import os
import time
import json
import requests
import traceback
import threading
from collections import deque, defaultdict
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

# ====================== НАСТРОЙКИ ======================
BOT_TOKEN = os.environ.get("BOT_TOKEN") or os.environ.get("TELEGRAM_TOKEN")
CHAT_ID = os.environ.get("CHAT_ID") or os.environ.get("TELEGRAM_CHAT_ID") or os.environ.get("TELEGRAM_CHAT")

CHAINS = [c.strip().lower() for c in os.environ.get("CHAINS", "base,solana,bsc").split(",") if c.strip()]

# === Глобальные фильтры (Base, BSC и др.) ===
STAKE = float(os.environ.get("STAKE", 100))
MIN_LIQ = float(os.environ.get("MIN_LIQ", 10000))
MAX_LIQ = float(os.environ.get("MAX_LIQ", 48000))
MAX_FDV = float(os.environ.get("MAX_FDV", 550000))
MAX_AGE_MIN = float(os.environ.get("MAX_AGE_MIN", 4.5))
MIN_VOL_5M = float(os.environ.get("MIN_VOL_5M", 2500))
MIN_CHANGE_5M = float(os.environ.get("MIN_CHANGE_5M", 8))
CHECK_INTERVAL = int(os.environ.get("CHECK_INTERVAL", 22))
TAKE_PROFIT_MULT = float(os.environ.get("TAKE_PROFIT_MULT", 2.0))
STOP_LOSS_MULT = float(os.environ.get("STOP_LOSS_MULT", 0.7))

# === ЖЁСТКИЕ фильтры для Solana (v7) ===
SOLANA_MIN_LIQ = float(os.environ.get("SOLANA_MIN_LIQ", 14000))
SOLANA_MAX_LIQ = float(os.environ.get("SOLANA_MAX_LIQ", 42000))
SOLANA_MAX_FDV = float(os.environ.get("SOLANA_MAX_FDV", 450000))
SOLANA_MAX_AGE_MIN = float(os.environ.get("SOLANA_MAX_AGE_MIN", 3.0))
SOLANA_MIN_VOL_5M = float(os.environ.get("SOLANA_MIN_VOL_5M", 7000))
SOLANA_MIN_CHANGE_5M = float(os.environ.get("SOLANA_MIN_CHANGE_5M", 13))

ENABLE_SECURITY_CHECK = os.environ.get("ENABLE_SECURITY_CHECK", "true").lower() in ("1", "true", "yes")
MAX_BUY_TAX = float(os.environ.get("MAX_BUY_TAX", 8))
MAX_SELL_TAX = float(os.environ.get("MAX_SELL_TAX", 8))

LIQ_SPIKE_PCT = float(os.environ.get("LIQ_SPIKE_PCT", 35))
LIQ_SPIKE_MIN_USD = float(os.environ.get("LIQ_SPIKE_MIN_USD", 6000))

WATCH_WALLETS = [w.strip() for w in os.environ.get("WATCH_WALLETS", "").split(",") if w.strip()]

RESULT_CHECK_MINUTES = [int(x) for x in os.environ.get("RESULT_CHECK_MINUTES", "10,30,60").split(",")]
HISTORY_FILE = Path("signals_history.json")

# =======================================================

seen = deque(maxlen=2000)
liquidity_history = defaultdict(list)
active_signals = {}
daily_stats = {
    "date": None,
    "total": 0,
    "tp": 0,
    "sl": 0,
    "neutral": 0,
    "last_stats_sent": None
}

GOPLUS_CHAIN_MAP = {
    "ethereum": "1", "eth": "1", "bsc": "56", "base": "8453",
    "arbitrum": "42161", "polygon": "137", "avalanche": "43114", "avax": "43114",
}

# --- HTTP SERVER ---
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"Meme Sniper is alive")
    def log_message(self, *args):
        pass

def run_server():
    port = int(os.environ.get("PORT", 10000))
    HTTPServer(("0.0.0.0", port), Handler).serve_forever()

threading.Thread(target=run_server, daemon=True).start()
# -------------------

def load_history():
    global active_signals, daily_stats
    if HISTORY_FILE.exists():
        try:
            with open(HISTORY_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                active_signals = data.get("active", {})
                daily_stats = data.get("daily_stats", daily_stats)
                print(f"[History] Loaded {len(active_signals)} active signals")
        except Exception as e:
            print("[History] Load error:", e)

def save_history():
    try:
        with open(HISTORY_FILE, "w", encoding="utf-8") as f:
            json.dump({
                "active": active_signals,
                "daily_stats": daily_stats
            }, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print("[History] Save error:", e)

def send(msg: str):
    if not BOT_TOKEN or not CHAT_ID:
        print("[ERROR] No token/chat_id!")
        return
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
            json={"chat_id": CHAT_ID, "text": msg, "parse_mode": "HTML", "disable_web_page_preview": True},
            timeout=12
        )
        if r.status_code != 200:
            print(f"[Telegram] Error {r.status_code}: {r.text[:300]}")
    except Exception as e:
        print("[Telegram] Send error:", e)

def get_filters(chain: str) -> dict:
    if chain == "solana":
        return {
            "min_liq": SOLANA_MIN_LIQ,
            "max_liq": SOLANA_MAX_LIQ,
            "max_fdv": SOLANA_MAX_FDV,
            "max_age": SOLANA_MAX_AGE_MIN,
            "min_vol": SOLANA_MIN_VOL_5M,
            "min_change": SOLANA_MIN_CHANGE_5M,
        }
    return {
        "min_liq": MIN_LIQ,
        "max_liq": MAX_LIQ,
        "max_fdv": MAX_FDV,
        "max_age": MAX_AGE_MIN,
        "min_vol": MIN_VOL_5M,
        "min_change": MIN_CHANGE_5M,
    }

def check_security(token_address: str, chain: str) -> tuple[bool, str]:
    if not ENABLE_SECURITY_CHECK:
        return True, "security disabled"
    try:
        chain = chain.lower()
        if chain == "solana":
            url = f"https://api.gopluslabs.io/api/v1/solana/token_security?contract_addresses={token_address}"
            r = requests.get(url, timeout=10)
            if r.status_code != 200:
                return True, "goplus unavailable"
            data = r.json().get("result", {}).get(token_address, {})
            if not data:
                return True, "no data"
            if data.get("is_honeypot") == "1":
                return False, "HONEYPOT"
            return True, "OK (Solana)"

        goplus_id = GOPLUS_CHAIN_MAP.get(chain)
        if not goplus_id:
            return True, f"no mapping for {chain}"

        url = f"https://api.gopluslabs.io/api/v1/token_security/{goplus_id}?contract_addresses={token_address}"
        r = requests.get(url, timeout=10)
        if r.status_code != 200:
            return True, "goplus unavailable"
        data = r.json().get("result", {}).get(token_address.lower(), {})
        if not data:
            return True, "no data"
        if data.get("is_honeypot") == "1":
            return False, "HONEYPOT"
        buy_tax = float(data.get("buy_tax") or 0) * 100
        sell_tax = float(data.get("sell_tax") or 0) * 100
        if buy_tax > MAX_BUY_TAX:
            return False, f"buy tax {buy_tax:.1f}%"
        if sell_tax > MAX_SELL_TAX:
            return False, f"sell tax {sell_tax:.1f}%"
        return True, f"OK (buy {buy_tax:.1f}% / sell {sell_tax:.1f}%)"
    except Exception as e:
        print(f"[Security] Error:", e)
        return True, "security check failed"

def detect_liquidity_spike(token_addr: str, current_liq: float) -> tuple[bool, str]:
    history = liquidity_history[token_addr]
    now = time.time()
    history.append((now, current_liq))
    history[:] = [(ts, liq) for ts, liq in history if now - ts < 12 * 60]
    if len(history) < 2:
        return False, ""
    oldest_liq = history[0][1]
    if oldest_liq <= 0:
        return False, ""
    growth_usd = current_liq - oldest_liq
    growth_pct = (growth_usd / oldest_liq) * 100
    if growth_pct >= LIQ_SPIKE_PCT and growth_usd >= LIQ_SPIKE_MIN_USD:
        return True, f"+{growth_pct:.0f}% (${growth_usd:,.0f})"
    return False, ""

def get_current_price(token_addr: str, chain: str) -> float | None:
    try:
        r = requests.get(f"https://api.dexscreener.com/latest/dex/tokens/{token_addr}", timeout=10)
        if r.status_code != 200:
            return None
        pairs = r.json().get("pairs") or []
        pairs = [p for p in pairs if (p.get("chainId") or "").lower() == chain.lower()]
        if not pairs:
            return None
        pairs.sort(key=lambda x: x.get("liquidity", {}).get("usd", 0) or 0, reverse=True)
        return float(pairs[0].get("priceUsd") or 0)
    except:
        return None

def update_daily_stats(result_type: str):
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if daily_stats.get("date") != today:
        daily_stats["date"] = today
        daily_stats["total"] = 0
        daily_stats["tp"] = 0
        daily_stats["sl"] = 0
        daily_stats["neutral"] = 0

    daily_stats["total"] += 1
    if result_type in daily_stats:
        daily_stats[result_type] += 1
    save_history()

def send_daily_stats_if_needed():
    now = datetime.now(timezone.utc)
    today = now.strftime("%Y-%m-%d")

    if now.hour == 0 and now.minute < 12:
        if daily_stats.get("last_stats_sent") != today and daily_stats.get("total", 0) > 0:
            total = daily_stats["total"]
            tp = daily_stats["tp"]
            sl = daily_stats["sl"]
            neutral = daily_stats["neutral"]
            winrate = (tp / total * 100) if total > 0 else 0

            msg = (
                f"📈 <b>Статистика за {daily_stats.get('date', today)}</b>\n\n"
                f"Всего сигналов: <b>{total}</b>\n"
                f"✅ Тейки: <b>{tp}</b>\n"
                f"🛑 Стопы: <b>{sl}</b>\n"
                f"⚪ Нейтральные: <b>{neutral}</b>\n\n"
                f"Винрейт: <b>{winrate:.1f}%</b>"
            )
            send(msg)
            daily_stats["last_stats_sent"] = today
            save_history()

def check_signal_results():
    now = time.time()
    to_remove = []

    for addr, signal in list(active_signals.items()):
        if signal.get("closed"):
            to_remove.append(addr)
            continue

        entry_price = signal["entry_price"]
        entry_time = signal["entry_time"]
        symbol = signal["symbol"]
        chain = signal["chain"]
        name = signal.get("name", symbol)
        checked = signal.get("checked_minutes", [])

        age_min = (now - entry_time) / 60

        for check_min in RESULT_CHECK_MINUTES:
            if check_min in checked:
                continue
            if age_min < check_min:
                continue

            current_price = get_current_price(addr, chain)
            if current_price is None or current_price <= 0:
                continue

            change_pct = ((current_price - entry_price) / entry_price) * 100
            signal["checked_minutes"].append(check_min)

            if current_price >= entry_price * TAKE_PROFIT_MULT:
                status = f"✅ <b>ТЕЙК ДОСТИГНУТ</b> (+{change_pct:.1f}%)"
                result_type = "tp"
                signal["closed"] = True
            elif current_price <= entry_price * STOP_LOSS_MULT:
                status = f"🛑 <b>СТОП</b> ({change_pct:.1f}%)"
                result_type = "sl"
                signal["closed"] = True
            elif change_pct >= 25:
                status = f"🟢 +{change_pct:.1f}%"
                result_type = "neutral"
            elif change_pct <= -18:
                status = f"🔴 {change_pct:.1f}%"
                result_type = "neutral"
            else:
                status = f"⚪ {change_pct:+.1f}%"
                result_type = "neutral"

            msg = (
                f"📊 <b>Результат через {check_min} мин</b>\n\n"
                f"<b>{name} (${symbol})</b>\n"
                f"Сеть: {chain.upper()}\n"
                f"Вход: ${entry_price:.8f}\n"
                f"Сейчас: ${current_price:.8f}\n\n"
                f"{status}"
            )
            send(msg)
            print(f"[RESULT] {symbol} | {check_min}min | {change_pct:+.1f}%")

            if signal.get("closed"):
                update_daily_stats(result_type)
                break

        if signal.get("closed") and age_min > max(RESULT_CHECK_MINUTES) + 15:
            to_remove.append(addr)
        elif age_min > max(RESULT_CHECK_MINUTES) + 35:
            if not signal.get("closed"):
                update_daily_stats("neutral")
                signal["closed"] = True
            to_remove.append(addr)

    for addr in to_remove:
        active_signals.pop(addr, None)

    if to_remove:
        save_history()

def check_new_tokens():
    try:
        r = requests.get("https://api.dexscreener.com/token-profiles/latest/v1", timeout=15)
        if r.status_code != 200:
            print(f"[Dex] error {r.status_code}")
            return

        tokens = r.json()[:55]

        for t in tokens:
            addr = t.get("tokenAddress")
            chain = (t.get("chainId") or "").lower()

            if not addr or chain not in CHAINS or addr in seen:
                continue

            pr = requests.get(f"https://api.dexscreener.com/latest/dex/tokens/{addr}", timeout=12)
            if pr.status_code != 200:
                continue

            pairs = pr.json().get("pairs") or []
            pairs = [p for p in pairs if (p.get("chainId") or "").lower() == chain]
            if not pairs:
                continue

            pairs.sort(key=lambda x: x.get("liquidity", {}).get("usd", 0) or 0, reverse=True)
            p = pairs[0]

            liq = p.get("liquidity", {}).get("usd", 0) or 0
            fdv = p.get("fdv") or 0
            price = float(p.get("priceUsd") or 0)
            symbol = p.get("baseToken", {}).get("symbol", "?")
            name = p.get("baseToken", {}).get("name", "?")
            url = p.get("url", "")
            vol5 = p.get("volume", {}).get("m5", 0) or 0
            change5 = p.get("priceChange", {}).get("m5", 0) or 0
            created = p.get("pairCreatedAt") or 0

            age_min = (time.time() * 1000 - created) / 60000 if created else 999

            f = get_filters(chain)

            if age_min > f["max_age"]: continue
            if not (f["min_liq"] <= liq <= f["max_liq"]): continue
            if fdv <= 0 or fdv > f["max_fdv"]: continue
            if vol5 < f["min_vol"]: continue
            if change5 < f["min_change"]: continue

            # Дополнительный фильтр: слишком маленький объём относительно ликвы — часто слабо
            if vol5 < liq * 0.35 and chain == "solana":
                continue

            is_spike, spike_info = detect_liquidity_spike(addr, liq)

            is_safe, reason = check_security(addr, chain)
            if not is_safe:
                print(f"[SKIP] {chain.upper()} | {symbol} — {reason}")
                seen.append(addr)
                continue

            seen.append(addr)

            active_signals[addr] = {
                "symbol": symbol,
                "name": name,
                "chain": chain,
                "entry_price": price,
                "entry_time": time.time(),
                "checked_minutes": [],
                "closed": False
            }
            save_history()

            take = price * TAKE_PROFIT_MULT
            stop = price * STOP_LOSS_MULT

            chain_name = chain.upper()
            if chain == "ethereum": chain_name = "ETH"
            elif chain == "avalanche": chain_name = "AVAX"

            header = f"🚨 <b>NEW PAIR | {chain_name} | {age_min:.1f} мин</b>"
            if is_spike:
                header = f"🔥 <b>LIQUIDITY SPIKE | {chain_name} | {age_min:.1f} мин</b>"

            spike_line = f"💧 <b>Liquidity Spike: {spike_info}</b>\n" if is_spike else ""
            wallets_line = f"👁 Кошельков: <b>{len(WATCH_WALLETS)}</b>\n" if WATCH_WALLETS else ""

            msg = (
                f"{header}\n\n"
                f"<b>{name} (${symbol})</b>\n"
                f"Адрес: <code>{addr}</code>\n\n"
                f"Цена: ${price:.8f}\n"
                f"FDV: ${fdv:,.0f}\n"
                f"Ликва: ${liq:,.0f}\n"
                f"Объём 5м: ${vol5:,.0f} | Рост 5м: <b>{change5:+.1f}%</b>\n"
                f"Security: {reason}\n"
                f"{spike_line}{wallets_line}\n"
                f"🎯 <b>Тейк +{int((TAKE_PROFIT_MULT-1)*100)}%:</b> ${take:.8f}\n"
                f"🛑 <b>Стоп {int((STOP_LOSS_MULT-1)*100)}%:</b> ${stop:.8f}\n"
                f"💰 <b>Ставка: ${STAKE:.0f}</b>\n\n"
                f"⚠️ Только 1 сделка за раз. 2 стопа подряд → стоп на день.\n"
                f"🔗 {url}"
            )
            send(msg)
            print(f"[SIGNAL] {chain_name} | {symbol} | liq={liq:.0f} | vol={vol5:.0f} | {reason}")

    except Exception:
        traceback.print_exc()

if __name__ == "__main__":
    load_history()

    print("Starting Meme Sniper v7 (Aggressive Solana filters)...")
    print(f"Chains: {', '.join(CHAINS)}")
    print(f"SOLANA → liq {SOLANA_MIN_LIQ}-{SOLANA_MAX_LIQ} | vol ≥ {SOLANA_MIN_VOL_5M} | change ≥ +{SOLANA_MIN_CHANGE_5M}% | age ≤ {SOLANA_MAX_AGE_MIN}m")

    send(
        f"✅ <b>Meme Sniper v7 запущен</b>\n"
        f"Сети: <b>{', '.join(c.upper() for c in CHAINS)}</b>\n\n"
        f"<b>Solana (жёсткий режим):</b>\n"
        f"• Ликва: {SOLANA_MIN_LIQ/1000:.0f}k–{SOLANA_MAX_LIQ/1000:.0f}k\n"
        f"• Объём 5м ≥ {SOLANA_MIN_VOL_5M/1000:.1f}k\n"
        f"• Рост 5м ≥ +{SOLANA_MIN_CHANGE_5M}%\n"
        f"• Возраст ≤ {SOLANA_MAX_AGE_MIN} мин\n\n"
        f"Дневная статистика + умное закрытие сигналов"
    )

    while True:
        check_new_tokens()
        check_signal_results()
        send_daily_stats_if_needed()
        time.sleep(CHECK_INTERVAL)
