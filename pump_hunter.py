import os
import time
import json
import logging
import threading
import requests
from concurrent.futures import ThreadPoolExecutor, as_completed
from http.server import BaseHTTPRequestHandler, HTTPServer
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple
from collections import deque

# ====================== КОНФИГ ======================
VERSION = "v4.9.2"
SCAN_INTERVAL = 280
MAX_WORKERS = 7
REQUEST_TIMEOUT = 18
MAX_RETRIES = 3

AGE_MAX_MIN = 90
H1_MAX_PCT = 45
H1_MIN_PCT = 0

MAX_TRADES_5M = 200
MIN_AVG_BUY_SPAM = 50
MAX_TRADES_SPAM = 160

EARLY_AGE_MAX = 22
NORMAL_AGE_MAX = 90

ALLOWED_CHAINS = {
    "solana", "base", "bsc", "ethereum", "arbitrum", "polygon",
    "avalanche", "optimism", "fantom", "cronos", "linea",
    "mantle", "scroll", "blast", "zksync"
}

SENT_FILE = "sent_tokens.json"
STATS_FILE = "stats.json"
TRACKED_FILE = "tracked.json"
RECENT_FILE = "recent_signals.json"

# ====================== ЛОГИ ======================
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | %(message)s",
    datefmt="%H:%M:%S"
)
log = logging.getLogger("pump-hunter")

# ====================== СОСТОЯНИЕ ======================
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN") or os.environ.get("TOKEN") or os.environ.get("BOT_TOKEN") or ""
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID") or os.environ.get("CHAT_ID") or os.environ.get("CHATID") or ""

sent_tokens: Dict[str, float] = {}
tracked: Dict[str, dict] = {}
stats = {
    "total": 0,
    "win": 0,
    "loss": 0,
    "draw": 0,
    "total_pnl": 0.0
}
recent_signals = deque(maxlen=40)

MARKET_WINRATE = 7.0
MARKET_PNL = -17.0

_backtest_sent = False
_start_time = time.time()
_last_scan_time = 0.0
_session = requests.Session()
_session.headers.update({"User-Agent": f"pump-hunter/{VERSION}"})

# ====================== УТИЛИТЫ ======================
def load_json(path: str, default):
    try:
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
    except Exception as e:
        log.warning(f"Не удалось загрузить {path}: {e}")
    return default

def save_json(path: str, data):
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception as e:
        log.warning(f"Не удалось сохранить {path}: {e}")

def load_state():
    global sent_tokens, tracked, stats, MARKET_WINRATE, MARKET_PNL, recent_signals
    now = time.time()

    raw_sent = load_json(SENT_FILE, {})
    sent_tokens = {k: v for k, v in raw_sent.items() if now - v < 12 * 3600}

    tracked = load_json(TRACKED_FILE, {})
    tracked = {k: v for k, v in tracked.items() if now - v.get("time", 0) < 7200}

    loaded_stats = load_json(STATS_FILE, {})
    if loaded_stats:
        stats.update({k: v for k, v in loaded_stats.items() if k in stats})
        if "market_winrate" in loaded_stats:
            MARKET_WINRATE = float(loaded_stats["market_winrate"])
        if "market_pnl" in loaded_stats:
            MARKET_PNL = float(loaded_stats["market_pnl"])

    loaded_recent = load_json(RECENT_FILE, [])
    recent_signals = deque(loaded_recent, maxlen=40)

    log.info(f"Состояние: sent={len(sent_tokens)} | tracked={len(tracked)} | stats={stats['total']}")

def save_state():
    save_json(SENT_FILE, sent_tokens)
    save_json(TRACKED_FILE, tracked)
    to_save = stats.copy()
    to_save["market_winrate"] = MARKET_WINRATE
    to_save["market_pnl"] = MARKET_PNL
    save_json(STATS_FILE, to_save)
    save_json(RECENT_FILE, list(recent_signals))

def already_sent(addr: str) -> bool:
    return addr in sent_tokens and (time.time() - sent_tokens[addr] < 12 * 3600)

def mark_sent(addr: str):
    sent_tokens[addr] = time.time()
    now = time.time()
    for k in list(sent_tokens):
        if now - sent_tokens[k] > 24 * 3600:
            del sent_tokens[k]
    save_json(SENT_FILE, sent_tokens)

def safe_float(val, default=0.0) -> float:
    try:
        return float(val or 0)
    except Exception:
        return default

def safe_int(val, default=0) -> int:
    try:
        return int(val or 0)
    except Exception:
        return default

def format_uptime(seconds: float) -> str:
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    return f"{h}ч {m}м"

# ====================== TELEGRAM ======================
def send_telegram(text: str, max_tries: int = 3) -> bool:
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        return False
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True
    }
    for attempt in range(max_tries):
        try:
            r = _session.post(url, json=payload, timeout=15)
            if r.status_code == 200:
                return True
            if r.status_code == 429:
                retry_after = int(r.headers.get("Retry-After", 5))
                time.sleep(retry_after + 1)
                continue
        except Exception as e:
            log.warning(f"Telegram: {e}")
        time.sleep(1.5 * (attempt + 1))
    return False

# ====================== API ======================
def request_with_retry(url: str, timeout: int = REQUEST_TIMEOUT) -> Optional[dict]:
    for attempt in range(MAX_RETRIES):
        try:
            r = _session.get(url, timeout=timeout)
            if r.status_code == 200:
                return r.json()
            if r.status_code == 429:
                time.sleep(2 ** attempt + 1)
                continue
            return None
        except Exception:
            time.sleep(0.7 * (attempt + 1))
    return None

def get_new_tokens_balanced() -> List[dict]:
    data = request_with_retry("https://api.dexscreener.com/token-profiles/latest/v1")
    if not data:
        return []

    by_chain = {c: [] for c in ALLOWED_CHAINS}
    for t in data:
        ch = (t.get("chainId") or "").lower()
        if ch in by_chain:
            by_chain[ch].append(t)

    result = []
    result += by_chain["solana"][:12]
    result += by_chain["base"][:9]
    result += by_chain["bsc"][:9]
    result += by_chain["ethereum"][:5]
    result += by_chain["arbitrum"][:4]
    result += by_chain["polygon"][:4]
    result += by_chain["avalanche"][:4]
    result += by_chain["optimism"][:3]
    result += by_chain["fantom"][:3]
    result += by_chain["cronos"][:3]
    result += by_chain["linea"][:3]
    result += by_chain["mantle"][:2]
    result += by_chain["scroll"][:2]
    result += by_chain["blast"][:2]
    result += by_chain["zksync"][:2]

    log.info(f"DexScreener после фильтра: {len(result)} токенов")
    return result

def get_pair_data(token_address: str) -> Optional[dict]:
    data = request_with_retry(f"https://api.dexscreener.com/latest/dex/tokens/{token_address}")
    if not data:
        return None
    pairs = data.get("pairs") or []
    if not pairs:
        return None
    pairs.sort(key=lambda p: safe_float((p.get("liquidity") or {}).get("usd")), reverse=True)
    return pairs[0]

CHAIN_IDS = {
    "ethereum": "1",
    "bsc": "56",
    "arbitrum": "42161",
    "polygon": "137",
    "base": "8453",
    "optimism": "10",
    "avalanche": "43114",
    "fantom": "250",
    "cronos": "25",
    "linea": "59144",
    "mantle": "5000",
    "scroll": "534352",
    "blast": "81457",
    "zksync": "324",
}

def check_scam(chain: str, addr: str) -> Tuple[bool, List[str], Optional[str]]:
    chain = chain.lower()
    if chain == "solana":
        return False, [], f"https://rugcheck.xyz/tokens/{addr}"

    cid = CHAIN_IDS.get(chain)
    if not cid:
        return False, [], None

    data = request_with_retry(
        f"https://api.gopluslabs.io/api/v1/token_security/{cid}?contract_addresses={addr}",
        timeout=12
    )
    if not data:
        return False, [], None

    res = data.get("result") or {}
    info = res.get(addr.lower()) or res.get(addr) or {}
    if not info:
        return False, [], None

    reasons = []
    dangerous = False
    if info.get("is_honeypot") == "1":
        reasons.append("HONEYPOT — НЕЛЬЗЯ ПРОДАТЬ!")
        dangerous = True
    if info.get("is_mintable") == "1":
        reasons.append("Может допечатать токены")
    if info.get("is_proxy") == "1":
        reasons.append("Proxy-контракт")
    if info.get("can_take_back_ownership") == "1":
        reasons.append("Создатель может вернуть права")
    if info.get("is_open_source") == "0":
        reasons.append("Код закрыт")
    return dangerous, reasons, None

# ====================== ФОРВАРД-ТЕСТ ======================
def run_forward_test():
    global _backtest_sent, MARKET_WINRATE, MARKET_PNL
    if _backtest_sent:
        return
    _backtest_sent = True

    try:
        log.info("=== ФОРВАРД-ТЕСТ старт ===")
        send_telegram(f"ФОРВАРД-ТЕСТ {VERSION}\nБеру 16 свежих токенов.\nЧерез 1 час пришлю результат.")

        tokens = get_new_tokens_balanced()[:16]
        test_track = {}

        def fetch_one(t):
            addr = t.get("tokenAddress")
            if not addr:
                return None
            pair = get_pair_data(addr)
            if not pair:
                return None
            price = safe_float(pair.get("priceUsd"))
            if price <= 0:
                return None
            name = (pair.get("baseToken") or {}).get("symbol", "?")
            return addr, {"name": name, "price": price}

        with ThreadPoolExecutor(max_workers=MAX_WORKERS) as ex:
            for fut in as_completed([ex.submit(fetch_one, t) for t in tokens]):
                res = fut.result()
                if res:
                    test_track[res[0]] = res[1]

        log.info(f"Форвард-тест: запомнил {len(test_track)}, жду 1ч")
        time.sleep(3600)

        wins = total = total_pnl = 0
        for addr, info in test_track.items():
            pair = get_pair_data(addr)
            if not pair:
                continue
            new_price = safe_float(pair.get("priceUsd"))
            old = info["price"]
            if old > 0 and new_price > 0:
                pnl = (new_price - old) / old * 100
                total += 1
                total_pnl += pnl
                if pnl > 10:
                    wins += 1
            time.sleep(0.25)

        if total > 0:
            winrate = wins / total * 100
            avg = total_pnl / total
            MARKET_WINRATE = round(winrate, 1)
            MARKET_PNL = round(avg, 1)
            save_state()
            send_telegram(
                f"ФОРВАРД-ТЕСТ ИТОГ (1ч)\n"
                f"Проверено: {total}\nВыросли >10%: {wins}\n"
                f"Винрейт рынка: {winrate:.0f}%\nСредний PnL: {avg:+.1f}%"
            )
    except Exception as e:
        log.error(f"Форвард-тест: {e}")

# ====================== ТРЕКЕР ======================
def check_tracked():
    if not tracked:
        return
    now = time.time()
    to_delete = []

    for addr, info in list(tracked.items()):
        if now - info["time"] < 3600:
            continue
        pair = get_pair_data(addr)
        if not pair:
            to_delete.append(addr)
            continue
        try:
            new_price = safe_float(pair.get("priceUsd"))
            old_price = info["price"]
            if old_price <= 0 or new_price <= 0:
                to_delete.append(addr)
                continue

            pnl = (new_price - old_price) / old_price * 100
            stats["total"] += 1
            stats["total_pnl"] += pnl

            if pnl > 10:
                stats["win"] += 1
                emoji, verdict = "🟢", "✅ Сработал!"
            elif pnl < -10:
                stats["loss"] += 1
                emoji, verdict = "🔴", "❌ Не сработал"
            else:
                stats["draw"] += 1
                emoji, verdict = "➖", "➖ Боковик"

            tot = stats["total"]
            avg_pnl = stats["total_pnl"] / tot if tot else 0
            winrate = stats["win"] / tot * 100 if tot else 0

            msg = (
                f"📊 <b>ИТОГ СИГНАЛА (1ч)</b>\n\n"
                f"🪙 <b>{info['name']}</b>\n🌐 {info['chain']}\n"
                f"💵 Вход: ${old_price:.8f} → Выход: ${new_price:.8f}\n"
                f"{emoji} Изменение: {pnl:+.1f}%\n{verdict}\n\n"
                f"📈 <b>ОБЩАЯ СТАТА ФИЛЬТРА:</b>\n"
                f"Всего: {stats['total']} | Побед: {stats['win']} | Поражений: {stats['loss']}\n"
                f"Винрейт фильтра: {winrate:.0f}% (рынок: {MARKET_WINRATE:.0f}%)\n"
                f"Средний PnL: {avg_pnl:+.1f}% (рынок: {MARKET_PNL:+.1f}%)"
            )
            send_telegram(msg)
            log.info(f"TRACKED {info['name']} → {pnl:+.1f}%")
        except Exception as e:
            log.warning(f"Tracked {addr}: {e}")
        to_delete.append(addr)

    for addr in to_delete:
        tracked.pop(addr, None)
    if to_delete:
        save_state()

# ====================== АНАЛИЗ ТОКЕНА (v4.9.2 - усиленные киты) ======================
def analyze_token(t: dict) -> Optional[dict]:
    addr = t.get("tokenAddress")
    if not addr or already_sent(addr):
        return None

    pair = get_pair_data(addr)
    if not pair:
        return None

    try:
        bt = pair.get("baseToken") or {}
        qt = pair.get("quoteToken") or {}
        name = f"{bt.get('symbol', '?')} / {qt.get('symbol', '')}"
        chain = (pair.get("chainId") or "?").lower()
        if chain not in ALLOWED_CHAINS:
            return None

        liq = safe_float((pair.get("liquidity") or {}).get("usd"))
        vol_5m = safe_float((pair.get("volume") or {}).get("m5"))
        chg_5m = safe_float((pair.get("priceChange") or {}).get("m5"))
        chg_h1 = safe_float((pair.get("priceChange") or {}).get("h1"))
        chg_24h = safe_float((pair.get("priceChange") or {}).get("h24"))
        price_usd = safe_float(pair.get("priceUsd"))
        fdv = safe_float(pair.get("fdv"))
        url = pair.get("url", "")

        tx5 = (pair.get("txns") or {}).get("m5") or {}
        buys_m5 = safe_int(tx5.get("buys"))
        sells_m5 = safe_int(tx5.get("sells"))
        trades_5m = buys_m5 + sells_m5
        avg_buy = vol_5m / buys_m5 if buys_m5 > 0 else 0

        created = pair.get("pairCreatedAt") or 0
        age_min = (int(time.time() * 1000) - created) // 60000 if created else 9999
        age_str = "?" if age_min > 10000 else (f"{age_min} мин" if age_min < 60 else f"{age_min // 60}ч {age_min % 60}мин")

        # === Жёсткие фильтры ===
        if age_min > AGE_MAX_MIN:
            return None
        if chg_h1 > H1_MAX_PCT or chg_h1 < H1_MIN_PCT:
            return None
        if trades_5m > MAX_TRADES_5M:
            return None
        if avg_buy < MIN_AVG_BUY_SPAM and trades_5m > MAX_TRADES_SPAM:
            return None

        # Пороги по сетям
        if chain == "solana":
            early_liq, early_vol, early_buys = 7000, 1200, 14
            normal_liq, normal_vol, normal_buys = 12000, 2500, 12
        elif chain in ("base", "bsc"):
            early_liq, early_vol, early_buys = 6000, 950, 12
            normal_liq, normal_vol, normal_buys = 10000, 1600, 10
        else:
            early_liq, early_vol, early_buys = 7500, 1000, 11
            normal_liq, normal_vol, normal_buys = 12000, 1800, 10

        # === Скоринг ===
        score = 0

        if liq >= early_liq: score += 2
        if liq >= 25000: score += 1
        if liq >= 60000: score += 1

        if vol_5m >= early_vol: score += 2
        if vol_5m >= 5000: score += 1
        if vol_5m >= 15000: score += 1

        if buys_m5 >= early_buys: score += 2
        if buys_m5 >= 25: score += 1
        if buys_m5 >= 40: score += 1

        # Перевес покупок
        if sells_m5 == 0 and buys_m5 >= 10:
            score += 4
        elif buys_m5 > sells_m5 * 3.0:
            score += 3
        elif buys_m5 > sells_m5 * 2.2:
            score += 2
        elif buys_m5 > sells_m5 * 1.6:
            score += 1
        else:
            score -= 2

        # Рост 5м
        if 7 <= chg_5m <= 38:
            score += 3
        elif 4 <= chg_5m <= 50:
            score += 1

        if chg_h1 > 8: score += 1
        if chg_h1 > 20: score += 1

        # Возраст
        if 4 <= age_min <= 12:
            score += 5
        elif 13 <= age_min <= 25:
            score += 3
        elif 26 <= age_min <= 40:
            score += 1
        else:
            score -= 3

        if 0 < fdv < 700000: score += 1
        if 0 < fdv < 350000: score += 1

        if liq > 0 and vol_5m / liq > 0.40:
            score += 1

        # ===== УСИЛЕННЫЕ КИТЫ =====
        if avg_buy >= 2500:
            score += 5
        elif avg_buy >= 1000:
            score += 3
        elif avg_buy >= 250:
            score += 2
        elif avg_buy >= 120:
            score += 1
        elif avg_buy < 55:
            score -= 2

        score = max(0, min(score, 20))

        # === Теги ===
        is_early_mega = (
            4 <= age_min <= EARLY_AGE_MAX
            and liq >= early_liq
            and vol_5m >= early_vol
            and buys_m5 >= early_buys
            and buys_m5 > sells_m5 * 2.0
            and 7 <= chg_5m <= 38
            and fdv < 1_300_000
            and score >= 13
        )

        is_strong_pump = (
            age_min <= 70
            and liq >= normal_liq
            and vol_5m >= normal_vol
            and buys_m5 >= normal_buys
            and buys_m5 > sells_m5 * 1.7
            and 5 <= chg_5m <= 55
            and chg_h1 > 0
            and fdv < 3_500_000
            and score >= 13
        )

        is_clean_demand = (
            age_min <= 80
            and liq >= 6000
            and vol_5m >= 1800
            and buys_m5 >= 12
            and sells_m5 <= max(2, int(buys_m5 * 0.28))
            and chg_5m >= 4
            and score >= 12
        )

        is_big_buyer = (
            age_min <= 90
            and liq >= 5000
            and vol_5m >= 2000
            and buys_m5 >= 5
            and avg_buy >= 250
            and buys_m5 > sells_m5 * 1.4
            and chg_5m > 0
        )

        is_whale = (
            age_min <= 70
            and liq >= 10000
            and vol_5m >= 3000
            and buys_m5 >= 4
            and avg_buy >= 1000
            and buys_m5 > sells_m5 * 1.5
            and chg_5m > 0
        )

        is_mega_whale = (
            age_min <= 60
            and liq >= 12000
            and vol_5m >= 4000
            and buys_m5 >= 3
            and avg_buy >= 2500
            and buys_m5 > sells_m5 * 1.4
            and chg_5m > 0
        )

        tags = []
        if is_early_mega:
            tags.append("⚡⚡ РАННИЙ МЕГАПАМП")
        if is_strong_pump:
            tags.append("🔥 СИЛЬНЫЙ ПАМП")
        if is_clean_demand:
            tags.append("💎 ЧИСТЫЙ СПРОС")
        if is_mega_whale:
            tags.append("🐋🐋 МЕГА-КИТ ($2500+)")
        elif is_whale:
            tags.append("🐳 КИТ ($1000+)")
        elif is_big_buyer:
            tags.append("🐋 КРУПНЫЙ ПОКУПАТЕЛЬ")

        if not tags:
            return None

        # === Финальное решение ===
        ok = (
            is_early_mega
            or is_clean_demand
            or is_mega_whale
            or is_whale
            or (is_strong_pump and score >= 14 and sells_m5 <= buys_m5 * 0.45)
            or (is_big_buyer and score >= 13)
            or score >= 14
        )

        if not ok:
            return None

        dangerous, scam_reasons, rugcheck = check_scam(chain, addr)
        if dangerous:
            mark_sent(addr)
            return None

        return {
            "addr": addr,
            "name": name,
            "chain": chain,
            "price": price_usd,
            "liq": liq,
            "vol_5m": vol_5m,
            "avg_buy": avg_buy,
            "chg_5m": chg_5m,
            "chg_h1": chg_h1,
            "chg_24h": chg_24h,
            "buys": buys_m5,
            "sells": sells_m5,
            "fdv": fdv,
            "age_str": age_str,
            "score": score,
            "tags": tags,
            "url": url,
            "scam_reasons": scam_reasons,
            "rugcheck": rugcheck,
            "time": time.time()
        }
    except Exception:
        return None

def scan_once():
    global _last_scan_time
    tokens = get_new_tokens_balanced()
    if not tokens:
        return

    log.info(f"Сканируем {len(tokens)} токенов")
    results = []
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as ex:
        futures = [ex.submit(analyze_token, t) for t in tokens]
        for fut in as_completed(futures):
            res = fut.result()
            if res:
                results.append(res)

    results.sort(key=lambda x: x["score"], reverse=True)

    for res in results:
        addr = res["addr"]
        if already_sent(addr):
            continue

        mark_sent(addr)
        tracked[addr] = {
            "name": res["name"],
            "price": res["price"],
            "time": time.time(),
            "chain": res["chain"]
        }

        recent_signals.appendleft({
            "name": res["name"],
            "chain": res["chain"],
            "score": res["score"],
            "price": res["price"],
            "liq": res["liq"],
            "vol_5m": res["vol_5m"],
            "chg_5m": res["chg_5m"],
            "tags": res["tags"],
            "time": res["time"],
            "addr": addr
        })
        save_state()

        tags_text = "\n".join([f"<b>{t}</b>" for t in res["tags"]]) + "\n"

        if res["chain"] == "solana" and res["rugcheck"]:
            scam_text = f"\n🔍 <b>Проверь сам:</b> <a href='{res['rugcheck']}'>RugCheck</a>\n"
        elif res["scam_reasons"]:
            scam_text = "\n⚠️ <b>Риски:</b>\n" + "\n".join(res["scam_reasons"]) + "\n"
        else:
            scam_text = "\n✅ <b>Проверка на скам: чисто</b>\n"

        msg = (
            f"🚀 <b>СИГНАЛ {VERSION}</b>\n"
            f"{tags_text}\n"
            f"🪙 <b>{res['name']}</b>\n"
            f"🌐 Сеть: {res['chain']}\n"
            f"⏰ Возраст: {res['age_str']}\n"
            f"⭐ Скор: {res['score']}/20\n"
            f"💵 Цена: ${res['price']:.8f}\n"
            f"💧 Ликв: ${res['liq']:.0f}\n"
            f"📊 Объём 5м: ${res['vol_5m']:.0f}\n"
            f"💰 Ср.чек: ${res['avg_buy']:.0f}\n"
            f"📈 5м: {res['chg_5m']:.1f}% | 1ч: {res['chg_h1']:.1f}% | 24ч: {res['chg_24h']:.1f}%\n"
            f"🟢 {res['buys']} / 🔴 {res['sells']}\n"
            f"💰 FDV: ${res['fdv']:.0f}"
            f"{scam_text}\n"
            f"🔗 <a href='{res['url']}'>DexScreener</a>\n"
            f"📋 <code>{addr}</code>"
        )
        send_telegram(msg)
        log.info(f"СИГНАЛ {res['name']} [{res['chain']}] score={res['score']}")
        time.sleep(1.2)

    _last_scan_time = time.time()

# ====================== ВЕБ-ПАНЕЛЬ ======================
def build_dashboard_html() -> str:
    now = time.time()
    uptime = format_uptime(now - _start_time)
    last_scan = datetime.fromtimestamp(_last_scan_time, tz=timezone.utc).strftime("%H:%M:%S UTC") if _last_scan_time else "—"
    tot = stats["total"]
    winrate = (stats["win"] / tot * 100) if tot else 0
    avg_pnl = (stats["total_pnl"] / tot) if tot else 0

    tracked_rows = ""
    for addr, info in sorted(tracked.items(), key=lambda x: x[1]["time"], reverse=True):
        age_min = int((now - info["time"]) / 60)
        tracked_rows += f"""
        <tr>
            <td>{info['name']}</td>
            <td>{info['chain']}</td>
            <td>${info['price']:.8f}</td>
            <td>{age_min} мин назад</td>
        </tr>"""

    recent_rows = ""
    for s in list(recent_signals)[:25]:
        tags = ", ".join(s.get("tags", []))
        t_str = datetime.fromtimestamp(s["time"], tz=timezone.utc).strftime("%H:%M")
        recent_rows += f"""
        <tr>
            <td>{t_str}</td>
            <td>{s['name']}</td>
            <td>{s['chain']}</td>
            <td>{s['score']}</td>
            <td>{s['chg_5m']:.1f}%</td>
            <td>${s['liq']:.0f}</td>
            <td style="font-size:0.8em">{tags}</td>
        </tr>"""

    html = f"""<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="40">
<title>Pump Hunter {VERSION}</title>
<style>
  :root {{ --bg:#0f1115; --card:#1a1d24; --accent:#3b82f6; --green:#22c55e; --red:#ef4444; --text:#e2e8f0; --muted:#94a3b8; }}
  * {{ box-sizing:border-box; margin:0; padding:0; }}
  body {{ font-family: system-ui, -apple-system, sans-serif; background:var(--bg); color:var(--text); padding:20px; line-height:1.5; }}
  h1 {{ font-size:1.6rem; margin-bottom:8px; }}
  .subtitle {{ color:var(--muted); margin-bottom:24px; font-size:0.95rem; }}
  .grid {{ display:grid; grid-template-columns:repeat(auto-fit, minmax(180px,1fr)); gap:16px; margin-bottom:28px; }}
  .card {{ background:var(--card); border-radius:12px; padding:18px; border:1px solid #2a2f3a; }}
  .card .label {{ color:var(--muted); font-size:0.8rem; margin-bottom:6px; }}
  .card .value {{ font-size:1.5rem; font-weight:700; }}
  .green {{ color:var(--green); }}
  .red {{ color:var(--red); }}
  table {{ width:100%; border-collapse:collapse; font-size:0.9rem; }}
  th, td {{ padding:10px 12px; text-align:left; border-bottom:1px solid #2a2f3a; }}
  th {{ color:var(--muted); font-weight:600; font-size:0.8rem; }}
  .section {{ margin-bottom:32px; }}
  .section h2 {{ font-size:1.15rem; margin-bottom:12px; }}
  a {{ color:var(--accent); }}
  .footer {{ margin-top:40px; color:var(--muted); font-size:0.8rem; }}
</style>
</head>
<body>
  <h1>🚀 Pump Hunter <span style="font-size:0.9rem;color:var(--muted)">{VERSION}</span></h1>
  <div class="subtitle">Аптайм: {uptime} · Последний скан: {last_scan} · Авто-обновление 40 сек</div>

  <div class="grid">
    <div class="card"><div class="label">Всего сигналов</div><div class="value">{stats['total']}</div></div>
    <div class="card"><div class="label">Винрейт фильтра</div><div class="value {'green' if winrate >= MARKET_WINRATE else 'red'}">{winrate:.1f}%</div></div>
    <div class="card"><div class="label">Средний PnL</div><div class="value {'green' if avg_pnl >= 0 else 'red'}">{avg_pnl:+.1f}%</div></div>
    <div class="card"><div class="label">Победы / Поражения</div><div class="value">{stats['win']} / {stats['loss']}</div></div>
    <div class="card"><div class="label">Рынок (винрейт)</div><div class="value">{MARKET_WINRATE:.1f}%</div></div>
    <div class="card"><div class="label">Рынок (PnL)</div><div class="value">{MARKET_PNL:+.1f}%</div></div>
    <div class="card"><div class="label">Сейчас отслеживается</div><div class="value">{len(tracked)}</div></div>
    <div class="card"><div class="label">Сетей в работе</div><div class="value">{len(ALLOWED_CHAINS)}</div></div>
  </div>

  <div class="section">
    <h2>📡 Сейчас отслеживается</h2>
    <div class="card" style="overflow-x:auto">
      <table>
        <thead><tr><th>Токен</th><th>Сеть</th><th>Цена входа</th><th>Время</th></tr></thead>
        <tbody>
          {tracked_rows if tracked_rows else '<tr><td colspan="4" style="color:var(--muted)">Пусто</td></tr>'}
        </tbody>
      </table>
    </div>
  </div>

  <div class="section">
    <h2>🕒 Последние сигналы</h2>
    <div class="card" style="overflow-x:auto">
      <table>
        <thead><tr><th>Время</th><th>Токен</th><th>Сеть</th><th>Скор</th><th>5м %</th><th>Ликв</th><th>Теги</th></tr></thead>
        <tbody>
          {recent_rows if recent_rows else '<tr><td colspan="7" style="color:var(--muted)">Пока нет сигналов</td></tr>'}
        </tbody>
      </table>
    </div>
  </div>

  <div class="footer">
    Сети: {', '.join(sorted(ALLOWED_CHAINS))}<br>
    JSON API: <a href="/api/stats">/api/stats</a>
  </div>
</body>
</html>"""
    return html

class DashboardHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path in ("/", "/index.html", "/dashboard"):
            html = build_dashboard_html()
            self.send_response(200)
            self.send_header("Content-type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(html.encode("utf-8"))
        elif self.path == "/api/stats":
            data = {
                "version": VERSION,
                "uptime_sec": int(time.time() - _start_time),
                "last_scan": _last_scan_time,
                "stats": stats,
                "market_winrate": MARKET_WINRATE,
                "market_pnl": MARKET_PNL,
                "tracked_count": len(tracked),
                "tracked": list(tracked.values()),
                "recent": list(recent_signals)[:20],
                "chains": sorted(ALLOWED_CHAINS)
            }
            body = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()
            self.wfile.write(b"Not found")

    def log_message(self, format, *args):
        return

def start_web_server():
    port = int(os.environ.get("PORT", 10000))
    try:
        server = HTTPServer(("0.0.0.0", port), DashboardHandler)
        log.info(f"Веб-панель: http://0.0.0.0:{port}/")
        server.serve_forever()
    except Exception as e:
        log.error(f"Веб-сервер ошибка: {e}")

# ====================== MAIN ======================
def main():
    load_state()
    log.info(f"ЗАПУЩЕН! {VERSION}")

    start_msg = (
        f"🤖 <b>ЗАПУЩЕН! {VERSION}</b>\n"
        f"🐋 Киты усилены (Мега-кит $2500+)\n"
        f"🎯 Фильтр под максимальный % плюса\n"
        f"🌐 Сетей: {len(ALLOWED_CHAINS)}\n"
        f"📊 Веб-панель активна"
    )
    send_telegram(start_msg)

    threading.Thread(target=start_web_server, daemon=True).start()
    threading.Thread(target=run_forward_test, daemon=True).start()

    while True:
        try:
            now_str = datetime.now(timezone.utc).strftime("%H:%M:%S")
            log.info(f"=== СКАН {now_str} ===")
            scan_once()
            check_tracked()
            save_state()
        except Exception as e:
            log.error(f"Ошибка скана: {e}")
        time.sleep(SCAN_INTERVAL)

if __name__ == "__main__":
    main()
