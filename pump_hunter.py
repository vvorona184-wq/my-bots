import os, time, requests, traceback, threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer

# --- Фейковый веб-сервер, чтобы Render не убивал бесплатный Web Service ---
class H(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(b"OK - bot is alive")
    def log_message(self, *a): pass

def run_web():
    port = int(os.environ.get("PORT", 10000))
    HTTPServer(("0.0.0.0", port), H).serve_forever()

threading.Thread(target=run_web, daemon=True).start()
# --- конец веб-сервера ---

TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")

def send(msg):
    try:
        requests.post(f"https://api.telegram.org/bot{TOKEN}/sendMessage",
            json={"chat_id": CHAT_ID, "text": msg, "parse_mode": "HTML", "disable_web_page_preview": True}, timeout=15)
    except Exception as e:
        print(f"SEND ERR: {e}", flush=True)

def get_pools(network):
    url = f"https://api.geckoterminal.com/api/v2/networks/{network}/new_pools?page=1"
    r = requests.get(url, timeout=20, headers={"accept": "application/json"})
    if r.status_code != 200:
        print(f"{network} HTTP {r.status_code}", flush=True)
        return []
    data = r.json().get("data", [])
    out = []
    for p in data:
        a = p.get("attributes", {})
        try:
            out.append({
                "name": a.get("name","?"),
                "addr": a.get("address",""),
                "liq": float(a.get("reserve_in_usd") or 0),
                "vol": float((a.get("volume_usd") or {}).get("h24", 0) or 0),
                "chg": float((a.get("price_change_percentage") or {}).get("h24", 0) or 0),
                "url": f"https://www.geckoterminal.com/{network}/pools/{a.get('address','')}"
            })
        except: pass
    return out

def main():
    send("🤖 <b>Pump Hunter v2.4 TEST ЗАПУЩЕН!</b>")
    print("STARTED", flush=True)
    time.sleep(10)
    send("✅ <b>ТЕСТ СВЯЗИ</b>\nЕсли ты видишь это - Телеграм работает. Сейчас начнется скан.")
    seen = set()
    while True:
        try:
            print(f"--- Скан {datetime.now().strftime('%H:%M:%S')} ---", flush=True)
            for net in ["solana", "base", "bsc", "ethereum", "arbitrum"]:
                try:
                    pools = get_pools(net)
                    print(f"{net}: {len(pools)} пулов", flush=True)
                    for pool in pools:
                        if pool["addr"] in seen: continue
                        seen.add(pool["addr"])
                        if pool["liq"] > 5000:
                            send(f"🚀 <b>ТЕСТ-СИГНАЛ {pool['name']}</b>\nСеть: {net}\nЛиква: ${int(pool['liq'])}\nVol 24h: ${int(pool['vol'])}\nИзм 24h: {pool['chg']:.1f}%\n<a href='{pool['url']}'>GeckoTerminal</a>")
                            print(f"SENT {pool['name']}", flush=True)
                            time.sleep(1)
                except Exception as e:
                    print(f"ERR {net}: {e}", flush=True)
                    traceback.print_exc()
            print("Жду 60 сек...", flush=True)
            time.sleep(60)
        except Exception as e:
            print(f"MAIN ERR: {e}", flush=True)
            traceback.print_exc()
            time.sleep(10)

if __name__ == "__main__":
    main()
