import requests, time, json, datetime, os, threading
from http.server import BaseHTTPRequestHandler, HTTPServer

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"Bot is alive")
    def do_HEAD(self):
        self.send_response(200)
        self.end_headers()
    def log_message(self, *args):
        pass

def run_dummy():
    port = int(os.environ.get("PORT", 10000))
    HTTPServer(("0.0.0.0", port), Handler).serve_forever()

threading.Thread(target=run_dummy, daemon=True).start()

TOKEN = os.environ.get("TOKEN")
CHAT_ID = int(os.environ.get("CHAT_ID", "7271403141"))

NETWORKS = {
    "solana": "solana", "bsc": "bsc", "eth": "eth", "base": "base",
    "arbitrum": "arbitrum", "polygon": "polygon", "avalanche": "avax",
    "optimism": "optimism", "fantom": "fantom",
}
GOPLUS_CHAIN = {
    "solana": "101", "bsc": "56", "eth": "1", "base": "8453",
    "arbitrum": "42161", "polygon": "137", "avalanche": "43114",
    "optimism": "10", "fantom": "250"
}

SEEN = set()
PENDING_CHECKS = []
STATS = {"total": 0, "win": 0, "total_pump": 0.0, "best": 0, "best_symbol": ""}

def send(text):
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    try:
        requests.post(url, data={"chat_id": CHAT_ID, "text": text}, timeout=15)
        return True
    except Exception as e:
        print(f"Ошибка отправки: {e}")
        return False

def get_whales(network, pool_addr):
    try:
        url = f"https://api.geckoterminal.com/api/v2/networks/{NETWORKS[network]}/pools/{pool_addr}/trades?trade_volume_in_usd_greater_than=1000"
        headers = {"Accept": "application/json"}
        r = requests.get(url, headers=headers, timeout=12)
        if r.status_code != 200:
            return [], 0, 0
        trades = r.json().get('data', [])
        whales = []
        total_buy_vol = 0
        for t in trades[:50]:
            attrs = t.get('attributes', {})
            vol = float(attrs.get('volume_in_usd', 0) or 0)
            kind = attrs.get('kind', '')
            if kind == 'buy':
                total_buy_vol += vol
                if vol >= 10000:
                    whales.append({"vol": vol})
        whales = sorted(whales, key=lambda x: x['vol'], reverse=True)[:3]
        max_whale = whales[0]['vol'] if whales else 0
        return whales, max_whale, total_buy_vol
    except Exception as e:
        print(f"Ошибка китов {network}: {e}")
        return [], 0, 0

def get_social_score(symbol, token_addr, network):
    try:
        score = 0
        reasons = []
        try:
            r = requests.get("https://api.dexscreener.com/token-boosts/latest/v1", timeout=10).json()
            boosted = [b for b in r if b.get('tokenAddress','').lower() == token_addr.lower()]
            if boosted:
                score += 2
                reasons.append("📣 Есть буст на DexScreener - команда продвигает")
        except: pass
        try:
            r = requests.get("https://api.dexscreener.com/latest/dex/trending", timeout=10).json()
            for p in r[:100]:
                if p.get('baseToken', {}).get('address','').lower() == token_addr.lower():
                    score += 3
                    reasons.append("🔥 В ТРЕНДАХ DexScreener!")
                    break
        except: pass
        return score, reasons
    except:
        return 0, []

def check_rug(network, token_addr):
    try:
        chain_id = GOPLUS_CHAIN.get(network)
        if not chain_id or network == "solana":
            return "—", 0
        url = f"https://api.gopluslabs.io/api/v1/token_security/{chain_id}?contract_addresses={token_addr}"
        r = requests.get(url, timeout=10).json()
        data = r.get('result', {}).get(token_addr.lower(), {})
        if not data:
            return "—", 0
        if data.get('is_honeypot') == '1':
            return "🔴 ХАНИПОТ! НЕ ВХОДИТЬ", 100
        risk = 0; reasons = []
        if data.get('is_mintable') == '1': risk += 2; reasons.append("Mintable")
        if data.get('can_take_back_ownership') == '1': risk += 2; reasons.append("Owner can rug")
        if float(data.get('buy_tax', 0) or 0) > 5 or float(data.get('sell_tax', 0) or 0) > 5:
            risk += 2; reasons.append(f"Tax {data.get('buy_tax')}/{data.get('sell_tax')}%")
        if risk >= 4: return f"🔴 ВЫСОКИЙ РИСК: {', '.join(reasons)}", risk
        elif risk >= 2: return f"🟡 СРЕДНИЙ РИСК: {', '.join(reasons)}", risk
        else: return f"🟢 НИЗКИЙ РИСК", risk
    except:
        return "—", 0

def scan_network(network):
    try:
        url = f"https://api.geckoterminal.com/api/v2/networks/{NETWORKS[network]}/new_pools?page=1"
        r = requests.get(url, headers={"Accept": "application/json"}, timeout=15)
        if r.status_code != 200: return []
        return r.json().get('data', [])
    except Exception as e:
        print(f"Ошибка скана {network}: {e}")
        return []

def get_pair_info(network, pool_addr):
    try:
        r = requests.get(f"https://api.dexscreener.com/latest/dex/pairs/{network}/{pool_addr}", timeout=10).json()
        pairs = r.get('pairs', [])
        return pairs[0] if pairs else None
    except: return None

def analyze_pool(network, pool):
    try:
        attrs = pool.get('attributes', {})
        pool_addr = pool.get('id', '').split('_')[-1]
        name = attrs.get('name', 'Unknown')
        pair = get_pair_info(network, pool_addr)
        if not pair:
            attr = pool.get('attributes', {})
            pair = {
            'priceUsd': attr.get('base_token_price_usd', '0'),
            'liquidity': {'usd': float(attr.get('reserve_in_usd', 0) or 0)},
            'volume': {'m5': 0},
            'priceChange': {'m5': 0, 'h1': 0, 'h6': 0, 'h24': 0},
            'baseToken': {'symbol': attr.get('name', '?')},
            'txns': {'m5': {'buys': 0, 'sells': 0}}
            }
        price = float(pair.get('priceUsd', 0) or 0)
        liq = float(pair.get('liquidity', {}).get('usd', 0) or 0)
        vol_5m = float(pair.get('volume', {}).get('m5', 0) or 0)
        vol_1h = float(pair.get('volume', {}).get('h1', 0) or 0)
        change_5m = float(pair.get('priceChange', {}).get('m5', 0) or 0)
        change_1h = float(pair.get('priceChange', {}).get('h1', 0) or 0)
        txns_5m = pair.get('txns', {}).get('m5', {})
        buys_5m = txns_5m.get('buys', 0); sells_5m = txns_5m.get('sells', 0)
        token_addr = pair.get('baseToken', {}).get('address', '')
        symbol = pair.get('baseToken', {}).get('symbol', '???')
        dex = pair.get('dexId', '')
        whales, max_whale, total_buy_vol = get_whales(network, pool_addr)
        social_score, social_reasons = get_social_score(symbol, token_addr, network)
        score = 0; reasons = []
        if vol_5m > 50000: score += 4; reasons.append(f"💥 Объём 5м ${vol_5m:,.0f}")
        elif vol_5m > 20000: score += 3; reasons.append(f"🔥 Объём 5м ${vol_5m:,.0f}")
        elif vol_5m > 10000: score += 2; reasons.append(f"📈 Объём 5м ${vol_5m:,.0f}")
        if 5 < change_5m < 50: score += 3; reasons.append(f"🚀 +{change_5m:.1f}% за 5м")
        elif 2 < change_5m <= 5: score += 2; reasons.append(f"📈 +{change_5m:.1f}% за 5м")
        elif change_5m >= 100: score -= 2; reasons.append(f"⚠️ Уже +{change_5m:.0f}% - поздно!")
        if buys_5m > 0 and sells_5m > 0:
            ratio = buys_5m / max(1, sells_5m)
            if ratio > 3: score += 3; reasons.append(f"🐳 Покупок {buys_5m} vs Продаж {sells_5m} (x{ratio:.1f})")
            elif ratio > 1.8: score += 2; reasons.append(f"🐳 Покупок {buys_5m} vs Продаж {sells_5m}")
        if max_whale >= 50000:
            score += 4; reasons.append(f"🐋🐋 МЕГА-КИТ купил на ${max_whale:,.0f}!")
        elif max_whale >= 20000:
            score += 3; reasons.append(f"🐋 Кит купил на ${max_whale:,.0f}")
        elif max_whale >= 10000:
            score += 2; reasons.append(f"🐳 Кит купил на ${max_whale:,.0f}")
        if whales:
            reasons.append(f"🐳 Всего китов 5м: {len(whales)}")
        score += social_score
        reasons.extend(social_reasons)
        if liq > 200000: score += 2; reasons.append(f"💧 Ликвидность ${liq:,.0f}")
        elif liq > 80000: score += 1; reasons.append(f"💧 Ликвидность ${liq:,.0f}")
        return {
            "symbol": symbol, "name": name, "network": network, "dex": dex,
            "price": price, "liq": liq, "vol_5m": vol_5m, "vol_1h": vol_1h,
            "change_5m": change_5m, "change_1h": change_1h,
            "buys": buys_5m, "sells": sells_5m, "max_whale": max_whale, "whales": whales,
            "token_addr": token_addr, "pool_addr": pool_addr,
            "score": score, "reasons": reasons,
            "dexscreener_url": f"https://dexscreener.com/{network}/{pool_addr}"
        }
    except Exception as e:
        print(f"Ошибка анализа {network}: {e}")
        return None

def check_pending():
    global STATS
    now = time.time()
    to_remove = []
    for item in PENDING_CHECKS:
        if now - item['time'] >= 1800:
            try:
                pair = get_pair_info(item['network'], item['pool_addr'])
                if not pair:
                    to_remove.append(item); continue
                new_price = float(pair.get('priceUsd', 0) or 0)
                old_price = item['price']
                change = (new_price - old_price) / old_price * 100 if old_price else 0
                STATS['total'] += 1
                STATS['total_pump'] += change
                is_win = change > 10
                if is_win: STATS['win'] += 1
                if change > STATS['best']:
                    STATS['best'] = change; STATS['best_symbol'] = item['symbol']
                winrate = (STATS['win'] / STATS['total'] * 100) if STATS['total'] > 0 else 0
                avg_pump = STATS['total_pump'] / STATS['total'] if STATS['total'] > 0 else 0
                emoji = "✅" if is_win else "❌"
                msg = (
                    f"📊 ПРОВЕРКА ЧЕРЕЗ 30 МИН: {item['symbol']}\n"
                    f"{emoji} Было: ${old_price} → Стало: ${new_price}\n"
                    f"📈 Изменение: {change:+.1f}%\n"
                    f"⭐ Скоринг был: {item['score']}/16\n\n"
                    f"📊 ОБЩАЯ СТАТИСТИКА БОТА:\n"
                    f"Всего сигналов: {STATS['total']}\n"
                    f"Винрейт (>+10%): {winrate:.0f}% ({STATS['win']}/{STATS['total']})\n"
                    f"Средний памп: {avg_pump:+.1f}%\n"
                    f"Лучший: {STATS['best_symbol']} +{STATS['best']:.1f}%\n"
                    f"🔗 {item['dexscreener_url']}"
                )
                print(msg)
                send(msg)
                to_remove.append(item)
            except Exception as e:
                print(f"Ошибка проверки: {e}")
                to_remove.append(item)
    for item in to_remove:
        if item in PENDING_CHECKS:
            PENDING_CHECKS.remove(item)

send("🤖 Pump Hunter v2.2 STRICT ЗАПУЩЕН!")

while True:
    try:
        check_pending()
        print("--- Скан всех сетей ---")
        for network in NETWORKS:
            pools = scan_network(network)
            print(f"{network}: {len(pools)} новых пулов")
            for pool in pools[:15]:
                try:
                    pool_id = pool.get('id', '')
                    if pool_id in SEEN: continue
                    result = analyze_pool(network, pool)
                    print(f"DEBUG {result['token']} | score={result['score']} liq={int(result['liq'])} vol5m={int(result['vol_5m'])} buys={result['buys']} sells={result['sells']} chg5m={result['change_5m']:.1f}% whale={int(result['max_whale'])}", flush=True)
                    if not result: continue
                    # === ЖЕСТКИЙ ФИЛЬТР - ТОЛЬКО РЕАЛЬНЫЙ ПАМП ===
                    is_real_pump = (
                        result['score'] >= 9
                        and result['liq'] >= 20000
                        and result['vol_5m'] >= 10000
                        and result['buys'] >= max(1, result['sells'] * 1.5)
                        and 3 <= result['change_5m'] <= 80
                        and result['max_whale'] >= 5000
                    )
                    if is_real_pump:
                        SEEN.add(pool_id)
                        rug_text, rug_score = check_rug(network, result['token_addr'])
                        if rug_score >= 100:
                            print(f"⛔ Пропуск {result['symbol']} - ХАНИПОТ")
                            continue
                        emoji_network = {"solana": "🟣 SOL", "bsc": "🟡 BSC", "eth": "🔵 ETH", "base": "🔵 BASE", "arbitrum": "🔵 ARB", "polygon": "🟣 MATIC", "avalanche": "🔴 AVAX", "optimism": "🔴 OP", "fantom": "🔵 FTM"}.get(network, network.upper())
                        whale_text = ""
                        if result['whales']:
                            whale_text = "\n🐋 Топ киты:\n" + "\n".join([f"  - ${w['vol']:,.0f}" for w in result['whales']])
                        msg = (
                            f"🚀🚀 ВОЗМОЖНЫЙ ПАМП! {result['symbol']}\n"
                            f"🌐 {emoji_network} | DEX: {result['dex'].upper()}\n"
                            f"💰 Цена: ${result['price']}\n"
                            f"⭐ Скоринг: {result['score']}/16\n\n"
                            f"📊 Причины:\n" + "\n".join(result['reasons']) + whale_text + "\n\n"
                            f"📈 +5м: {result['change_5m']:+.1f}% | +1ч: {result['change_1h']:+.1f}%\n"
                            f"💧 Ликвидность: ${result['liq']:,.0f}\n"
                            f"💥 Объём 5м: ${result['vol_5m']:,.0f} | 1ч: ${result['vol_1h']:,.0f}\n"
                            f"🛒 Покупки 5м: {result['buys']} | Продажи: {result['sells']}\n\n"
                            f"🛡️ {rug_text}\n\n"
                            f"⚠️ Шиткоин! Только сумма, которую не жалко потерять!\n"
                            f"🎯 Стоп: -25% | Тейк: +50% / +100%\n"
                            f"⏰ Проверю через 30 минут\n\n"
                            f"🔗 График: {result['dexscreener_url']}\n"
                            f"📋 Контракт: `{result['token_addr']}`"
                        )
                        print(msg)
                        send(msg)
                        PENDING_CHECKS.append({
                            "symbol": result['symbol'], "network": network,
                            "pool_addr": result['pool_addr'], "price": result['price'],
                            "score": result['score'], "time": time.time(),
                            "dexscreener_url": result['dexscreener_url']
                        })
                    else:
                        SEEN.add(pool_id)
                except Exception as e:
                    print(f"Ошибка пула {network}: {e}")
                    continue
    except Exception as e:
        print(f"Ошибка цикла: {e}")
    print("Жду 60 сек...")
    time.sleep(60)
