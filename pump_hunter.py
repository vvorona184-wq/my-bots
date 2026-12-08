import os, time, requests, traceback, threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer

# --- Веб-сервер для бесплатного Web Service на Render ---
class H(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(b"OK - Pump Hunter alive")
    def log_message(self, *a): pass

def run_web():
    try:
        port = int(os.environ.get("PORT", 10000))
        HTTPServer(("0.0.0.0", port), H).serve_forever()
    except Exception as e:
        print(f"WEB ERR: {e}", flush=True)

threading.Thread(target=run_web, daemon=True).start()
# --- конец веб-сервера ---

TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")

# Только 2 сети - чтобы не было 429
NETWORKS = ["solana", "base"]
SCAN_INTERVAL = 180  # сек, было 60 - было слишком часто, ловили 429

def send(msg):
    try:
        requests.post(f"https://api.telegram.org/bot{TOKEN}/sendMessage",
            json={"chat_id": CHAT_ID, "text": msg, "parse_mode": "HTML", "disable_web_page_preview": True}, timeout=15)
        return True
    except Exception as e:
        print(f"SEND ERR: {e}", flush=True)
        return False

def get_new_pools(network):
    url = f"https://api.geckoterminal.com/api/v2/networks/{network}/new_pools?page=1"
    try:
        r = requests.get(url, timeout=20, headers={"accept": "application/json"})
        if r.status_code == 429:
            print(f"{network} HTTP 429 - ждем, слишком много запросов", flush=True)
            return []
        if r.status_code != 200:
            print(f"{network} HTTP {r.status_code}", flush=True)
            return []
        return r.json().get("data", [])
    except Exception as e:
        print(f"{network} ERR: {e}", flush=True)
        return []

def get_txns(network, pool_addr):
    url = f"https://api.geckoterminal.com/api/v2/networks/{network}/pools/{pool_addr}/transactions?limit=100"
    try:
        r = requests.get(url, timeout=20, headers={"accept": "application/json"})
        if r.status_code != 200:
            return []
        return r.json().get("data", [])
    except:
        return []

def analyze_pool(pool, network):
    a = pool.get("attributes", {})
    try:
        name = a.get("name", "?")
        addr = a.get("address", "")
        base_token = a.get("base_token_price_usd", 0) or 0
        liq = float(a.get("reserve_in_usd") or 0)
        vol_h24 = float((a.get("volume_usd") or {}).get("h24", 0) or 0)
        chg_h24 = float((a.get("price_change_percentage") or {}).get("h24", 0) or 0)
        chg_5m = float((a.get("price_change_percentage") or {}).get("m5", 0) or 0)
        chg_1h = float((a.get("price_change_percentage") or {}).get("h1", 0) or 0)
        created = a.get("pool_created_at", "")
        token_addr = ""
        symbol = "?"
        if a.get("base_token"):
            pass
        # Транзакции для buys/sells/whale/vol5m
        txns = get_txns(network, addr)
        buys = sells = 0
        vol_5m = 0
        max_whale = 0
        now_ts = time.time()
        for t in txns:
            ta = t.get("attributes", {})
            try:
                # Gecko отдает время в ISO, парсим грубо - берем все 100 последних как 5-15 мин
                amt_usd = float(ta.get("amount_usd") or 0)
                side = ta.get("transaction_type", "")
                if side == "buy":
                    buys += 1
                elif side == "sell":
                    sells += 1
                vol_5m += amt_usd
                if amt_usd > max_whale:
                    max_whale = amt_usd
            except:
                pass

        # СКОР
        score = 0
        if liq >= 20000: score += 2
        if liq >= 50000: score += 1
        if vol_5m >= 10000: score += 2
        if vol_5m >= 30000: score += 1
        if buys >= 5: score += 1
        if buys >= 10: score += 1
        if buys > sells * 1.5: score += 2
        if 3 <= chg_5m <= 80: score += 2
        if max_whale >= 5000: score += 1
        if chg_1h > 0: score += 1

        return {
            "name": name, "addr": addr, "liq": liq, "vol_5m": vol_5m,
            "vol_h24": vol_h24, "change_5m": chg_5m, "change_1h": chg_1h,
            "change_24h": chg_h24, "buys": buys, "sells": sells,
            "max_whale": max_whale, "score": score,
            "url": f"https://www.geckoterminal.com/{network}/pools/{addr}",
            "dex": a.get("dex", "?"), "created": created,
        }
    except Exception as e:
        print(f"ANALYZE ERR: {e}", flush=True)
        return None

def format_msg(r, network):
    emoji = "🟢" if r["change_5m"] > 0 else "🔴"
    return (
        f"🚀 <b>НОВЫЙ ПАМП {r['name']}</b>\n"
        f"Сеть: <b>{network.upper()}</b> | DEX: {r['dex']}\n"
        f"Score: <b>{r['score']}/12</b> {emoji}\n"
        f"Ликва: <b>${int(r['liq']):,}</b>\n"
        f"Vol 5m: <b>${int(r['vol_5m']):,}</b>\n"
        f"Изменение 5m: <b>{r['change_5m']:.1f}%</b> | 1h: {r['change_1h']:.1f}%\n"
        f"Buys: <b>{r['buys']}</b> | Sells: {r['sells']}\n"
        f"Макс. кит: <b>${int(r['max_whale']):,}</b>\n"
        f"<a href='{r['url']}'>🔍 GeckoTerminal</a>"
    )

def main():
    send("🤖 <b>Pump Hunter v3.0 FINAL ЗАПУЩЕН!</b>\nСети: SOLANA + BASE | Скан каждые 3 мин | Фильтр: ослабленный")
    print("Pump Hunter v3.0 FINAL STARTED", flush=True)
    seen = set()
    # чистим seen каждые 2 часа, чтобы не рос бесконечно
    last_clean = time.time()

    while True:
        try:
            print(f"--- Скан всех сетей {datetime.now().strftime('%H:%M:%S')} ---", flush=True)
            if time.time() - last_clean > 7200:
                seen.clear()
                last_clean = time.time()
                print("Seen очищен", flush=True)

            for network in NETWORKS:
                try:
                    pools = get_new_pools(network)
                    print(f"{network}: {len(pools)} пулов", flush=True)
                    # Пауза между сетями - анти-429
                    time.sleep(2)
                    new_count = 0
                    for pool in pools:
                        addr = pool.get("attributes", {}).get("address", "")
                        if not addr or addr in seen:
                            continue
                        seen.add(addr)
                        new_count += 1
                        result = analyze_pool(pool, network)
                        if not result:
                            continue
                        print(f"CHECK {result['name']} | score={result['score']} liq={int(result['liq'])} vol5m={int(result['vol_5m'])} buys={result['buys']} sells={result['sells']} chg5m={result['change_5m']:.1f} whale={int(result['max_whale'])}", flush=True)
                        # ОСЛАБЛЕННЫЙ ФИЛЬТР - должен давать 2-5 сигналов в день
                        is_real_pump = (
                            result['score'] >= 9
                            and result['liq'] >= 20000
                            and result['vol_5m'] >= 10000
                            and result['buys'] >= max(1, result['sells'] * 1.5)
                            and 3 <= result['change_5m'] <= 80
                            and result['max_whale'] >= 5000
                        )
                        if is_real_pump:
                            send(format_msg(result, network))
                            print(f"SENT {result['name']}", flush=True)
                            time.sleep(1)
                        # Пауза между пулами - анти-429 для транзакций
                        time.sleep(1)
                    print(f"{network}: {new_count} новых пулов обработано", flush=True)
                except Exception as e:
                    print(f"ERR {network}: {e}", flush=True)
                    traceback.print_exc()
            print(f"Жду {SCAN_INTERVAL} сек...", flush=True)
            time.sleep(SCAN_INTERVAL)
        except Exception as e:
            print(f"MAIN ERR: {e}", flush=True)
            traceback.print_exc()
            time.sleep(10)

if __name__ == "__main__":
    main()
