import os
import time
import json
import asyncio
import logging
import threading
import requests
import websockets
import struct
from http.server import BaseHTTPRequestHandler, HTTPServer
from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional

# ─── Solana / SPL ───────────────────────────────────────────────────────────
try:
    from solana.rpc.async_api import AsyncClient
    from solana.rpc.commitment import Confirmed
    from solders.pubkey import Pubkey
    SOLANA_LIBS = True
except Exception:
    SOLANA_LIBS = False

# ─── Переменные окружения ───────────────────────────────────────────────────
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "") or os.environ.get("TOKEN", "") or os.environ.get("BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "") or os.environ.get("CHAT_ID", "") or os.environ.get("CHATID", "")

SOLANA_RPC_URL = os.environ.get("SOLANA_RPC_URL", "")
SOLANA_WSS_URL = os.environ.get("SOLANA_WSS_URL", "")
ENABLE_PUMPFUN_WS = os.environ.get("ENABLE_PUMPFUN_WS", "true").lower() == "true" and bool(SOLANA_WSS_URL) and SOLANA_LIBS
ENABLE_DEX_BOOSTS_WS = os.environ.get("ENABLE_DEX_BOOSTS_WS", "true").lower() == "true"

ELFA_API_KEY = os.environ.get("ELFA_API_KEY", "")
CRYPTOPANIC_TOKEN = os.environ.get("CRYPTOPANIC_TOKEN", "")
ENABLE_ELFA_SOCIAL = os.environ.get("ENABLE_ELFA_SOCIAL", "true").lower() == "true" and bool(ELFA_API_KEY)
ENABLE_CRYPTOPANIC_NEWS = os.environ.get("ENABLE_CRYPTOPANIC_NEWS", "true").lower() == "true" and bool(CRYPTOPANIC_TOKEN)

SCAN_INTERVAL = 300
VERSION = "v4.8.0-MEGA"

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(message)s")
log = logging.getLogger("pump-hunter")

ALLOWED_CHAINS = {"solana", "base", "bsc", "ethereum", "arbitrum", "polygon"}
CHAIN_IDS = {"base": "8453", "bsc": "56", "ethereum": "1", "arbitrum": "42161", "polygon": "137"}

# ─── Персистентность ────────────────────────────────────────────────────────
DEDUP_WINDOW = 12 * 3600
SENT_FILE = "sent_tokens.json"
TRACKED_FILE = "tracked.json"
STATS_FILE = "stats.json"
BACKTEST_FILE = "backtest_done.json"

def load_sent():
    try:
        if os.path.exists(SENT_FILE):
            with open(SENT_FILE, "r") as f:
                data = json.load(f)
                now = time.time()
                return {k: v for k, v in data.items() if now - v < DEDUP_WINDOW}
    except Exception:
        pass
    return {}

def save_sent():
    try:
        with open(SENT_FILE, "w") as f:
            json.dump(sent_tokens, f)
    except Exception as e:
        log.info("save_sent ошибка: %s", e)

sent_tokens = load_sent()
log.info("Загружено отправленных токенов: %s", len(sent_tokens))

def load_tracked():
    try:
        if os.path.exists(TRACKED_FILE):
            with open(TRACKED_FILE, "r") as f:
                data = json.load(f)
                now = time.time()
                return {k: v for k, v in data.items() if now - v.get("time", 0) < 3 * 3600}
    except Exception:
        pass
    return {}

tracked_lock = threading.Lock()

def save_tracked():
    try:
        with tracked_lock:
            snapshot = dict(tracked)
        with open(TRACKED_FILE, "w") as f:
            json.dump(snapshot, f)
    except Exception as e:
        log.info("save_tracked ошибка: %s", e)

tracked = load_tracked()
log.info("Загружено отслеживаемых токенов: %s", len(tracked))

def load_stats():
    try:
        if os.path.exists(STATS_FILE):
            with open(STATS_FILE, "r") as f:
                return json.load(f)
    except Exception:
        pass
    return {"total": 0, "win": 0, "loss": 0, "draw": 0, "total_pnl": 0.0}

def save_stats():
    try:
        with open(STATS_FILE, "w") as f:
            json.dump(stats, f)
    except Exception as e:
        log.info("save_stats ошибка: %s", e)

stats = load_stats()

def already_sent(addr):
    return addr in sent_tokens and time.time() - sent_tokens[addr] < DEDUP_WINDOW

def mark_sent(addr):
    sent_tokens[addr] = time.time()
    now = time.time()
    for k in list(sent_tokens.keys()):
        if now - sent_tokens[k] > DEDUP_WINDOW:
            del sent_tokens[k]
    save_sent()

# ─── Очередь быстрого реагирования (WebSocket) ─────────────────────────────
fast_queue = []
fast_queue_lock = threading.Lock()

def push_fast(addr, chain):
    if not addr:
        return
    with fast_queue_lock:
        if addr.lower() in {x["addr"].lower() for x in fast_queue}:
            return
        fast_queue.append({"addr": addr, "chain": chain.lower(), "ts": time.time()})
        if len(fast_queue) > 500:
            fast_queue.pop(0)

# ─── HTTP Session и Keepalive ───────────────────────────────────────────────
session = requests.Session()
session.headers.update({"User-Agent": "pump-hunter/4.8.0"})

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

# ─── Telegram ───────────────────────────────────────────────────────────────
def send_telegram(text):
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        return False
    if len(text) > 4000:
        text = text[:3990] + "…"
    try:
        url = "https://api.telegram.org/bot{}/sendMessage".format(TELEGRAM_TOKEN)
        r = session.post(url, json={
            "chat_id": TELEGRAM_CHAT_ID, "text": text,
            "parse_mode": "HTML", "disable_web_page_preview": True
        }, timeout=15)
        if r.status_code != 200:
            log.info("TELEGRAM FAIL: %s %s", r.status_code, r.text[:200])
            return False
        return True
    except Exception as e:
        log.info("TELEGRAM EXCEPTION: %s", e)
        return False

# ─── DexScreener ────────────────────────────────────────────────────────────
def get_new_tokens_balanced():
    url = "https://api.dexscreener.com/token-profiles/latest/v1"
    try:
        r = session.get(url, timeout=20)
        if r.status_code != 200:
            return []
        all_tokens = r.json()
        all_tokens = [t for t in all_tokens if (t.get("chainId") or "").lower() in ALLOWED_CHAINS]
        by_chain = {c: [] for c in ALLOWED_CHAINS}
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
    url = "https://api.dexscreener.com/latest/dex/tokens/{}".format(token_address)
    try:
        r = session.get(url, timeout=20)
        if r.status_code != 200:
            return None
        pairs = r.json().get("pairs", [])
        if not pairs:
            return None
        pairs = sorted(pairs, key=lambda x: float(x.get("liquidity", {}).get("usd") or 0), reverse=True)
        return pairs[0]
    except Exception:
        return None

# ─── Velocity bonding curve (Solana) ───────────────────────────────────────
PUMPFUN_PROGRAM_ID = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"
GRADUATION_SOL = 85.0

async def _get_bonding_curve_state(mint: str) -> Optional[dict]:
    if not SOLANA_RPC_URL or not SOLANA_LIBS:
        return None
    try:
        async with AsyncClient(SOLANA_RPC_URL, commitment=Confirmed) as client:
            mint_pubkey = Pubkey.from_string(mint)
            pda, _ = Pubkey.find_program_address(
                [b"bonding-curve", bytes(mint_pubkey)],
                Pubkey.from_string(PUMPFUN_PROGRAM_ID)
            )
            resp = await client.get_account_info(pda)
            if not resp.value or not resp.value.data:
                return None
            data = resp.value.data
            if len(data) < 48:
                return None
            offset = 8
            virtual_token_reserves = struct.unpack_from("<Q", data, offset)[0]
            virtual_sol_reserves = struct.unpack_from("<Q", data, offset + 8)[0]
            real_token_reserves = struct.unpack_from("<Q", data, offset + 16)[0]
            real_sol_reserves = struct.unpack_from("<Q", data, offset + 24)[0]
            complete = data[offset + 40] == 1 if len(data) > offset + 40 else False
            if complete:
                return {"progress": 1.0, "real_sol": real_sol_reserves / 1e9, "complete": True, "velocity": None}
            real_sol = real_sol_reserves / 1e9
            progress = min(real_sol / GRADUATION_SOL, 1.0)
            return {
                "progress": progress,
                "real_sol": real_sol,
                "complete": False,
                "virtual_sol": virtual_sol_reserves / 1e9,
                "virtual_token": virtual_token_reserves / 1e6,
            }
    except Exception as e:
        log.info("Bonding curve ошибка %s: %s", mint, e)
        return None

curve_cache = {}
curve_cache_lock = threading.Lock()

def get_velocity(mint: str) -> Optional[dict]:
    loop = asyncio.new_event_loop()
    try:
        asyncio.set_event_loop(loop)
        state = loop.run_until_complete(_get_bonding_curve_state(mint))
    finally:
        loop.close()
    if not state or state.get("complete"):
        return None
    now = time.time()
    with curve_cache_lock:
        prev = curve_cache.get(mint)
        curve_cache[mint] = (state["progress"], now)
        if len(curve_cache) > 2000:
            for k in list(curve_cache.keys())[:500]:
                curve_cache.pop(k, None)
    if not prev:
        return {"velocity_pct_per_min": None, "eta_min": None, "progress": state["progress"]}
    prev_progress, prev_ts = prev
    dt_min = (now - prev_ts) / 60.0
    if dt_min <= 0:
        return {"velocity_pct_per_min": None, "eta_min": None, "progress": state["progress"]}
    velocity = (state["progress"] - prev_progress) / dt_min * 100
    remaining = 1.0 - state["progress"]
    eta = (remaining / (velocity / 100)) if velocity > 0.01 else None
    return {
        "velocity_pct_per_min": round(velocity, 2),
        "eta_min": round(eta, 1) if eta else None,
        "progress": round(state["progress"], 4),
        "real_sol": round(state["real_sol"], 2),
    }

# ─── RugCheck (Solana) ──────────────────────────────────────────────────────
def check_rugcheck(mint: str) -> tuple:
    try:
        url = "https://api.rugcheck.xyz/v1/tokens/{}/report/summary".format(mint)
        r = session.get(url, timeout=10)
        if r.status_code != 200:
            return False, []
        data = r.json()
        score = data.get("score_normalised") or data.get("score") or 0
        risks = data.get("risks") or []
        reasons = []
        blocked = False
        if score >= 70:
            reasons.append("🚨 RugCheck score {}/100".format(score))
            blocked = True
        elif score >= 40:
            reasons.append("⚠️ RugCheck score {}/100".format(score))
        for risk in risks[:5]:
            name = (risk.get("name") or "").lower()
            if any(x in name for x in ["mint authority", "freeze authority", "honeypot", "rug"]):
                reasons.append("⚠️ {}".format(risk.get('name')))
                if "honeypot" in name or "rug" in name:
                    blocked = True
        return blocked, reasons
    except Exception:
        return False, []

# ─── GoPlus (EVM) ───────────────────────────────────────────────────────────
def check_scam_batch(chain, addresses, batch_size=10):
    results = {}
    if not addresses:
        return results
    chain_low = chain.lower()
    if chain_low == "solana":
        for addr in addresses:
            results[addr.lower()] = (False, [], None)
        return results
    cid = CHAIN_IDS.get(chain_low)
    if not cid:
        for addr in addresses:
            results[addr.lower()] = (False, [], None)
        return results
    for i in range(0, len(addresses), batch_size):
        batch = addresses[i:i + batch_size]
        try:
            joined = ",".join(batch)
            url = "https://api.gopluslabs.io/api/v1/token_security/{}?contract_addresses={}".format(cid, joined)
            r = session.get(url, timeout=15)
            if r.status_code != 200:
                for addr in batch:
                    results[addr.lower()] = (False, [], None)
                continue
            result_data = r.json().get("result", {})
            for addr in batch:
                data = result_data.get(addr.lower()) or result_data.get(addr) or {}
                if not data:
                    results[addr.lower()] = (False, [], None)
                    continue
                reasons = []
                dangerous = False
                if data.get("is_honeypot") == "1":
                    reasons.append("🍯 HONEYPOT")
                    dangerous = True
                if data.get("is_mintable") == "1":
                    reasons.append("⚠️ Mintable")
                if data.get("is_proxy") == "1":
                    reasons.append("⚠️ Proxy-контракт")
                if data.get("can_take_back_ownership") == "1":
                    reasons.append("⚠️ Возврат ownership")
                if data.get("is_open_source") == "0":
                    reasons.append("⚠️ Код закрыт")
                lp_holders = data.get("lp_holders") or []
                if isinstance(lp_holders, list) and lp_holders:
                    locked = any(h.get("is_locked") == "1" for h in lp_holders if isinstance(h, dict))
                    if not locked:
                        reasons.append("💧 LP не заблокирован")
                results[addr.lower()] = (dangerous, reasons, None)
        except Exception as e:
            log.info("GoPlus batch ошибка: %s", e)
            for addr in batch:
                results[addr.lower()] = (False, [], None)
        time.sleep(0.2)
    return results

# ─── Социальный/новостной слой ──────────────────────────────────────────────
social_cache = {}
social_cache_lock = threading.Lock()
SOCIAL_CACHE_TTL = 900

def get_social_links(pair: dict) -> dict:
    result = {"twitter": None, "telegram": None, "website": None}
    info = pair.get("info") or {}
    socials = info.get("socials") or []
    for s in socials:
        if not isinstance(s, dict):
            continue
        platform = (s.get("platform") or "").lower()
        url = s.get("url") or s.get("handle") or ""
        if not url:
            continue
        if "twitter" in platform or "x.com" in url:
            result["twitter"] = url
        elif "telegram" in platform or "t.me" in url:
            result["telegram"] = url
        elif "website" in platform or "web" in platform:
            result["website"] = url
    websites = info.get("websites") or []
    if not result["website"] and websites:
        result["website"] = websites[0].get("url") if isinstance(websites[0], dict) else None
    return result

def get_elfa_mentions(symbol: str) -> Optional[dict]:
    if not ENABLE_ELFA_SOCIAL:
        return None
    key = symbol.upper()
    now = time.time()
    with social_cache_lock:
        cached = social_cache.get(key)
        if cached and now - cached["ts"] < SOCIAL_CACHE_TTL:
            return cached.get("elfa")
    try:
        url = "https://api.elfa.ai/v2/mentions"
        headers = {"Authorization": "Bearer {}".format(ELFA_API_KEY)}
        params = {"keywords": symbol, "timeWindow": "1h", "limit": 50}
        r = session.get(url, headers=headers, params=params, timeout=10)
        if r.status_code != 200:
            result = None
        else:
            data = r.json()
            mentions = data.get("total") or len(data.get("mentions", []))
            velocity = data.get("velocity_pct")
            result = {"mentions": int(mentions), "velocity_pct": velocity}
    except Exception:
        result = None
    with social_cache_lock:
        entry = social_cache.setdefault(key, {"ts": now})
        entry["elfa"] = result
        entry["ts"] = now
    return result

def get_cryptopanic_news(symbol: str) -> Optional[dict]:
    if not ENABLE_CRYPTOPANIC_NEWS:
        return None
    key = symbol.upper()
    now = time.time()
    with social_cache_lock:
        cached = social_cache.get(key)
        if cached and now - cached["ts"] < SOCIAL_CACHE_TTL:
            return cached.get("news")
    try:
        url = "https://cryptopanic.com/api/v1/posts/"
        params = {"auth_token": CRYPTOPANIC_TOKEN, "currencies": symbol, "filter": "hot", "public": "true"}
        r = session.get(url, params=params, timeout=10)
        if r.status_code != 200:
            result = None
        else:
            data = r.json()
            posts = data.get("results") or []
            positive = sum(1 for p in posts if p.get("votes", {}).get("positive", 0) > p.get("votes", {}).get("negative", 0))
            negative = sum(1 for p in posts if p.get("votes", {}).get("negative", 0) > p.get("votes", {}).get("positive", 0))
            result = {"count": len(posts), "positive": positive, "negative": negative}
    except Exception:
        result = None
    with social_cache_lock:
        entry = social_cache.setdefault(key, {"ts": now})
        entry["news"] = result
        entry["ts"] = now
    return result

# ─── WebSockets ─────────────────────────────────────────────────────────────
async def dex_boosts_ws():
    if not ENABLE_DEX_BOOSTS_WS:
        return
    while True:
        try:
            async with websockets.connect("wss://api.dexscreener.com", ping_interval=30) as ws:
                log.info("DEX boosts WebSocket подключён")
                await ws.send(json.dumps({"method": "subscribe", "params": ["/token-boosts/latest/v1"]}))
                while True:
                    msg = await asyncio.wait_for(ws.recv(), timeout=60)
                    payload = json.loads(msg)
                    data = payload.get("data") or payload.get("payload") or []
                    if isinstance(data, dict):
                        data = [data]
                    for item in data:
                        if isinstance(item, dict):
                            addr = item.get("tokenAddress")
                            chain = (item.get("chainId") or "").lower()
                            if addr and chain in ALLOWED_CHAINS:
                                push_fast(addr, chain)
        except Exception as e:
            log.info("DEX boosts WS ошибка: %s", e)
            await asyncio.sleep(30)

def run_dex_boosts_ws():
    asyncio.run(dex_boosts_ws())

async def pumpfun_ws():
    if not ENABLE_PUMPFUN_WS:
        return
    while True:
        try:
            async with websockets.connect(SOLANA_WSS_URL, ping_interval=30) as ws:
                log.info("pump.fun WebSocket подключён")
                sub = {"jsonrpc": "2.0", "id": 1, "method": "logsSubscribe", "params": [{"mentions": [PUMPFUN_PROGRAM_ID]}, {"commitment": "confirmed"}]}
                await ws.send(json.dumps(sub))
                while True:
                    msg = await asyncio.wait_for(ws.recv(), timeout=60)
                    data = json.loads(msg)
                    logs = data.get("params", {}).get("result", {}).get("value", {}).get("logs", [])
                    for line in logs:
                        if "Instruction: Create" in line:
                            log.info("pump.fun: новый токен (Create) — ждём DexScreener")
                            break
        
